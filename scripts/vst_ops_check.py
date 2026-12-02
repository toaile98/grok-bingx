"""Sprint 10 check on VST: safe startup, kill switch, restart recovery, supervisor tick.

THIS PLACES REAL ORDERS ON VST (virtual money): one tiny BTC-USDT long (about 0.0002 BTC), a
stop cancelled on purpose and restored, then the position closed. Without
``--i-approve-vst-demo-orders`` it only runs the read-only part (startup checks on the flat account)
and prints the plan.

Live steps:
 1. startup on the real account: One-way mode, contract rules, empty-book reconcile, fresh bars;
 2. bot A enters long (one market order, exchange stop placed);
 3. the exchange stop is cancelled behind the app's back, then the kill switch is triggered: the
    workflow must put the stop back, block entries and keep the position (HOLD_AND_PROTECT);
 4. a second "process" is started from the database only (rebuilt books, persisted risk state and
    stop id): startup must be READY with the kill switch still on, and the workflow must run again;
 5. the operator resumes; entries are allowed again; one supervisor tick reconciles and is healthy;
 6. bot A exits; the exchange is flat; the clean-up in ``finally`` closes anything left.

``--telegram-test`` additionally sends ONE test message through the Telegram sink (needs
TELEGRAM_BOT_TOKEN and TELEGRAM_CHAT_ID in .env; they are never printed). Kill-switch alerts of this
script go to memory only, not to Telegram.

Usage (WSL venv, repo root):
    python scripts/vst_ops_check.py
    python scripts/vst_ops_check.py --i-approve-vst-demo-orders [--telegram-test] \
        --out docs/evidence/ops.json
"""

from __future__ import annotations

import argparse
import json
import sys
import tempfile
import time
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from decimal import Decimal
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(ROOT / "scripts"))

import httpx  # noqa: E402
import verify_vst_orders as vv  # noqa: E402
import vst_e2e_demo as e2e  # noqa: E402

from hedge_fund.backtesting.models import InstrumentRules  # noqa: E402
from hedge_fund.config.loader import load_config, load_env_settings  # noqa: E402
from hedge_fund.config.models import RiskParams  # noqa: E402
from hedge_fund.database.connection import (  # noqa: E402
    create_db_engine,
    create_session_factory,
)
from hedge_fund.database.models import Base  # noqa: E402
from hedge_fund.exchange.bingx_readonly_account import BingXVSTReadOnlyAccount  # noqa: E402
from hedge_fund.exchange.bingx_rest import BingXAPIError, BingXVSTClient  # noqa: E402
from hedge_fund.exchange.bingx_vst_trading import BingXVSTTradingApi  # noqa: E402
from hedge_fund.execution.bingx_gateway import BingXVSTGateway  # noqa: E402
from hedge_fund.execution.durability import attach_risk_persistence  # noqa: E402
from hedge_fund.execution.kill_switch import KillSwitchController  # noqa: E402
from hedge_fund.execution.order_manager import (  # noqa: E402
    BotRequest,
    OrderManager,
    rebuild_ledger,
)
from hedge_fund.execution.startup import (  # noqa: E402
    Check,
    StartupReport,
    StartupSequence,
    StartupState,
)
from hedge_fund.execution.store import OrderStore, PersistentStopIds  # noqa: E402
from hedge_fund.execution.supervisor import Supervisor  # noqa: E402
from hedge_fund.market_data.freshness import check_freshness  # noqa: E402
from hedge_fund.monitoring.alerts import (  # noqa: E402
    Alert,
    AlertDispatcher,
    MemoryAlertSink,
    TelegramAlertSink,
)
from hedge_fund.monitoring.health import HealthMonitor  # noqa: E402
from hedge_fund.portfolio.ledger import PortfolioLedger  # noqa: E402
from hedge_fund.risk.engine import EntryProposal, ExitProposal, RiskEngine  # noqa: E402
from hedge_fund.risk.state import RiskState  # noqa: E402

SYMBOL = e2e.SYMBOL
BOT = e2e.BOT_A
OTHER = e2e.BOT_B
INITIAL = e2e.INITIAL


@dataclass
class Probes:
    """Everything that talks to the exchange for reading, so the flow can run against a fake."""

    one_way: Callable[[], bool]
    exchange_rules: Callable[[], Mapping[str, InstrumentRules]]
    last_price: Callable[[], Decimal]
    last_bar_open_ms: Callable[[], int | None]


@dataclass
class Process:
    manager: OrderManager
    risk: RiskEngine
    store: OrderStore
    startup: StartupSequence
    kill_switch: KillSwitchController
    supervisor: Supervisor
    sink: MemoryAlertSink
    marks: dict[str, Decimal]


def build_process(
    api: BingXVSTTradingApi,
    probes: Probes,
    rules: InstrumentRules,
    store: OrderStore,
    params: RiskParams,
    *,
    rebuild: bool,
) -> Process:
    ledger = rebuild_ledger(store, INITIAL) if rebuild else PortfolioLedger(INITIAL)
    state = RiskState(params)
    attach_risk_persistence(state, store, e2e.now_ms)
    risk = RiskEngine(params, ledger, state, slippage_rate=e2e.SLIPPAGE)
    gateway = BingXVSTGateway(api, stop_ids=PersistentStopIds(store, e2e.now_ms))
    manager = OrderManager(
        ledger=ledger,
        risk_state=state,
        gateway=gateway,
        store=store,
        rules={SYMBOL: rules},
        slippage_rate=e2e.SLIPPAGE,
        clock_ms=e2e.now_ms,
    )
    sink = MemoryAlertSink()
    alerts = AlertDispatcher([sink], e2e.now_ms, repeat_after_s=600)
    marks: dict[str, Decimal] = {}

    def refresh_marks() -> Mapping[str, Decimal]:
        marks[SYMBOL] = probes.last_price()
        return marks

    def data_checks() -> list[Check]:
        fresh = check_freshness(probes.last_bar_open_ms(), "1h", e2e.now_ms())
        return [Check(f"{SYMBOL} 1h bars", fresh.ok, fresh.reason)]

    kill = KillSwitchController(manager, alerts, e2e.now_ms, refresh_marks)
    monitor = HealthMonitor(manager, alerts, e2e.now_ms, refresh_marks, data_checks=data_checks)
    supervisor = Supervisor(manager, kill, monitor, alerts, e2e.now_ms, refresh_marks)
    startup = StartupSequence(
        manager,
        position_mode_is_one_way=probes.one_way,
        exchange_rules=probes.exchange_rules,
        data_checks=data_checks,
        alerts=alerts,
        clock_ms=e2e.now_ms,
    )
    return Process(manager, risk, store, startup, kill, supervisor, sink, marks)


class Flow:
    def __init__(
        self,
        api: BingXVSTTradingApi,
        probes: Probes,
        rules: InstrumentRules,
        params: RiskParams,
        store: OrderStore,
    ) -> None:
        self.api = api
        self.probes = probes
        self.rules = rules
        self.params = params
        self.store = store
        self.checks: list[tuple[str, bool, str]] = []
        self.notes: list[dict[str, Any]] = []

    def check(self, name: str, passed: bool, detail: str = "") -> None:
        self.checks.append((name, passed, detail))
        print(f"  {'PASS' if passed else 'FAIL'}  {name}{': ' + detail if detail else ''}")

    def note(self, name: str, **data: Any) -> None:
        self.notes.append({"step": name, "at_ms": e2e.now_ms(), **data})
        print(f"[{name}] {json.dumps(data, default=str)[:600]}")

    def exchange(self) -> dict[str, Any]:
        net = e2e.net_of(self.api.positions(SYMBOL))
        orders = self.api.open_orders(SYMBOL)
        stops = [o for o in orders if o.get("type") == "STOP_MARKET"]
        return {
            "net": net,
            "stops": [
                {
                    "id": str(o.get("orderID") or o.get("orderId")),
                    "price": o.get("stopPrice"),
                    "qty": o.get("origQty"),
                }
                for o in stops
            ],
        }

    def process(self, *, rebuild: bool) -> Process:
        return build_process(
            self.api, self.probes, self.rules, self.store, self.params, rebuild=rebuild
        )

    # ------------------------------------------------------------------------------ steps
    def startup_checks(self, proc: Process) -> StartupReport:
        report = proc.startup.run()
        self.note(
            "startup",
            state=report.state.value,
            checks={c.name: c.ok for c in report.checks},
            failed=[f"{c.name}: {c.detail}" for c in report.failed],
            notes=report.notes,
        )
        return report

    def entry_request(self, proc: Process, bot: str) -> BotRequest:
        last = self.probes.last_price()
        stop = e2e.round_price(last * (1 - e2e.STOP_DISTANCE))
        decision = proc.risk.evaluate_entry(
            EntryProposal(bot, SYMBOL, "LONG", last, stop, e2e.now_ms()), self.rules, {SYMBOL: last}
        )
        if not decision.approved:
            raise e2e.Abort(f"Risk Engine refused {bot}: {decision.reasons}")
        if decision.quantity > e2e.MAX_QUANTITY_PER_BOT:
            raise e2e.Abort(f"{bot} would trade {decision.quantity}, above the script cap")
        return BotRequest(bot, SYMBOL, decision.quantity, "ENTRY", decision, stop)

    def run(self) -> tuple[bool, Process | None]:
        """The whole live flow. Returns (completed, last process) so the caller can clean up."""
        first = self.process(rebuild=False)
        print("\n== 1. startup on the real account")
        report = self.startup_checks(first)
        self.check(
            "startup is READY on a flat account",
            report.state == StartupState.READY,
            "; ".join(f"{c.name}: {c.detail}" for c in report.failed),
        )
        self.check("entries are possible after startup", report.entries_possible)
        if report.state != StartupState.READY:
            raise e2e.Abort("startup did not pass")

        print("\n== 2. bot A enters long")
        last = self.probes.last_price()
        result = first.manager.submit_batch(
            SYMBOL, [self.entry_request(first, BOT)], {SYMBOL: last}
        )
        self.note("entry", state=result.state.value, order=result.client_order_id)
        if result.state.value != "FILLED":
            raise e2e.Abort(f"entry ended {result.state.value} {list(result.reasons)}")
        view = self._settle(first.manager.ledger.net_quantity(SYMBOL))
        self.note("after_entry", exchange=view)
        self.check(
            "one exchange stop covers the position",
            len(view["stops"]) == 1 and Decimal(str(view["stops"][0]["qty"])) == view["net"],
        )

        print("\n== 3. the stop disappears, then the kill switch is triggered")
        for stop in view["stops"]:
            self.api.cancel_order(SYMBOL, order_id=stop["id"])
        gone = self.exchange()
        self.note("stop_cancelled_behind_the_apps_back", exchange=gone)
        self.check("the stop is really gone before the workflow", not gone["stops"])
        report_ks = first.kill_switch.trigger("sprint 10 ops check (test)")
        self.note("kill_switch_report", summary=report_ks.summary(), clean=report_ks.clean)
        after = self.exchange()
        self.check("workflow report is clean", report_ks.clean, report_ks.summary())
        self.check(
            "the workflow put the stop back, covering the whole position",
            len(after["stops"]) == 1 and Decimal(str(after["stops"][0]["qty"])) == after["net"],
        )
        self.check("the position was kept (HOLD_AND_PROTECT)", after["net"] > 0)
        refused = not first.risk.evaluate_entry(
            EntryProposal(
                OTHER, SYMBOL, "LONG", last, e2e.round_price(last * Decimal("0.97")), e2e.now_ms()
            ),
            self.rules,
            {SYMBOL: last},
        ).approved
        self.check("a new entry is refused while the switch is on", refused)
        self.check(
            "a CRITICAL alert was raised", any(a.severity == "CRITICAL" for a in first.sink.alerts)
        )
        self.check(
            "the stop id is stored in the database",
            self.store.get_state("stop_id:" + SYMBOL) is not None,
        )

        print("\n== 4. restart: a new process from the database only")
        second = self.process(rebuild=True)
        self.check(
            "books rebuilt from the database match the exchange",
            second.manager.ledger.net_quantity(SYMBOL) == after["net"],
        )
        self.check(
            "the kill switch survived the restart", second.manager.risk_state.kill_switch_active
        )
        report2 = self.startup_checks(second)
        self.check(
            "startup is READY but with restrictions",
            report2.state == StartupState.READY and not report2.entries_possible,
            "; ".join(report2.notes),
        )
        again = second.kill_switch.check()
        self.check("the workflow ran again in the new process", again is not None and again.clean)

        print("\n== 5. operator resumes, one supervisor tick")
        second.kill_switch.resume(operator="ops-check", reason="stop restored, books match")
        self.check(
            "kill switch is off after the resume", not second.manager.risk_state.kill_switch_active
        )
        last = self.probes.last_price()
        allowed = second.risk.evaluate_entry(
            EntryProposal(
                OTHER, SYMBOL, "LONG", last, e2e.round_price(last * Decimal("0.97")), e2e.now_ms()
            ),
            self.rules,
            {SYMBOL: last},
        ).approved
        self.check("entries are allowed again", allowed)
        tick = second.supervisor.tick()
        self.note(
            "tick",
            healthy=tick.health.healthy,
            problems=tick.health.problems,
            equity=tick.health.portfolio_equity,
            gross=tick.health.gross_exposure,
            reconciled=None if tick.reconciliation is None else tick.reconciliation.ok,
        )
        self.check(
            "the tick found the exchange and the books in agreement",
            tick.reconciliation is not None and tick.reconciliation.ok,
        )
        self.check("the health snapshot is healthy", tick.health.healthy, str(tick.health.problems))
        self.check("an equity snapshot was stored", bool(self.store.equity_snapshots(None)))

        print("\n== 6. bot A exits")
        position = second.manager.ledger.account(BOT).positions[SYMBOL]
        decision = second.risk.evaluate_exit(ExitProposal(BOT, SYMBOL))
        exit_result = second.manager.submit_batch(
            SYMBOL,
            [BotRequest(BOT, SYMBOL, -position.quantity, "EXIT", decision)],
            {SYMBOL: self.probes.last_price()},
        )
        self.note("exit", state=exit_result.state.value)
        final = self._settle(Decimal(0))
        self.check(
            "exit filled and the exchange is flat",
            exit_result.state.value == "FILLED" and final["net"] == 0,
        )
        self.check("no stop left on the exchange", not final["stops"])
        return True, second

    def _settle(self, expected: Decimal) -> dict[str, Any]:
        view: dict[str, Any] = {}
        for _ in range(5):
            view = self.exchange()
            if view["net"] == expected:
                break
            time.sleep(1.0)
        return view


def run_flow(
    flow: Flow,
) -> tuple[bool, bool]:
    completed = False
    try:
        completed, _ = flow.run()
    except e2e.Abort as exc:
        print(f"\nABORT: {exc}")
    except (BingXAPIError, httpx.HTTPError, ValueError, KeyError) as exc:
        print(f"\nSTOPPED by {type(exc).__name__}: {exc}")
    finally:
        rec = vv.Recorder()
        flat = vv.cleanup(flow.api, rec, "ops")
        flow.note(
            "cleanup",
            closed_with_reduce_only=len([s for s in rec.steps if "cleanup_close" in s["step"]]),
            stops_cancelled=len([s for s in rec.steps if "cleanup_cancel_stop" in s["step"]]),
            flat=flat,
        )
    return completed, flat


def send_telegram_test(token: str, chat_id: str) -> bool:
    sink = TelegramAlertSink(token, chat_id)
    try:
        sink.send(
            Alert(
                "ops_check",
                "INFO",
                "hedge-fund ops check",
                "Telegram test message from scripts/vst_ops_check.py (VST demo, no action needed).",
                e2e.now_ms(),
            )
        )
        return True
    except Exception as exc:  # noqa: BLE001 - report the type only, never a URL
        print(f"telegram test failed: {type(exc).__name__}: {exc}")
        return False
    finally:
        sink.close()


def main() -> int:
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawTextHelpFormatter
    )
    parser.add_argument("--i-approve-vst-demo-orders", action="store_true")
    parser.add_argument("--telegram-test", action="store_true")
    parser.add_argument("--out", type=Path, default=None)
    args = parser.parse_args()
    approved: bool = args.i_approve_vst_demo_orders

    settings = load_env_settings()
    api_key = settings.bingx_vst_api_key.get_secret_value()
    secret = settings.bingx_vst_secret.get_secret_value()
    token = settings.telegram_bot_token.get_secret_value()
    chat_id = settings.telegram_chat_id
    if not api_key or not secret:
        print("BINGX_VST_API_KEY or BINGX_VST_SECRET is empty in .env", file=sys.stderr)
        return 2
    print(f"telegram configured: {bool(token and chat_id)}")

    with BingXVSTReadOnlyAccount(api_key, secret) as account:
        account.sync_server_time()
        problems = vv.preflight(account)
        if problems:
            print("PREFLIGHT FAILED, nothing was sent:")
            for problem in problems:
                print(f"  - {problem}")
            return 3
        print(f"preflight ok: One-way mode, {SYMBOL} flat, no open {SYMBOL} orders")

        params = load_config(ROOT / "config").risk.risk
        with tempfile.TemporaryDirectory(prefix="hf-ops-") as tmp, BingXVSTClient() as public:
            engine = create_db_engine(f"sqlite:///{(Path(tmp) / 'ops.db').as_posix()}")
            Base.metadata.create_all(engine)
            store = OrderStore(create_session_factory(engine))
            rules = InstrumentRules.from_contract(public.contracts(SYMBOL)[0])

            def one_way() -> bool:
                mode = account.position_mode()
                return str(mode.get("dualSidePosition")).lower() == "false"

            def exchange_rules() -> Mapping[str, InstrumentRules]:
                return {SYMBOL: InstrumentRules.from_contract(public.contracts(SYMBOL)[0])}

            def last_bar_open() -> int | None:
                # the newest row is the bar still in progress: use the newest CLOSED bar
                bars = public.klines(SYMBOL, "1h", limit=3)
                now = e2e.now_ms()
                closed = [b.open_time_ms for b in bars if b.open_time_ms + 3_600_000 <= now]
                return max(closed, default=None)

            probes = Probes(
                one_way, exchange_rules, lambda: public.ticker(SYMBOL).last_price, last_bar_open
            )

            with BingXVSTTradingApi(api_key, secret, permit_writes=approved) as api:
                api.sync_server_time()
                flow = Flow(api, probes, rules, params, store)
                if not approved:
                    print("\nPLAN (read-only): startup on the flat account")
                    proc = flow.process(rebuild=False)
                    report = flow.startup_checks(proc)
                    for c in report.checks:
                        print(f"  {'ok  ' if c.ok else 'FAIL'} {c.name} {c.detail}")
                    print(
                        "\nplan only. Re-run with --i-approve-vst-demo-orders for the live steps."
                    )
                    return 0 if report.state == StartupState.READY else 1
                completed, flat = run_flow(flow)
            engine.dispose()

    telegram_ok: bool | None = None
    if args.telegram_test:
        telegram_ok = send_telegram_test(token, chat_id) if token and chat_id else False
        flow.check("a Telegram test message was delivered", bool(telegram_ok))

    passed = completed and flat and all(ok for _, ok, _ in flow.checks)
    print(f"\n{SYMBOL} flat: {flat}; steps completed: {completed}; all checks passed: {passed}")
    if args.out:
        args.out.parent.mkdir(parents=True, exist_ok=True)
        args.out.write_text(
            json.dumps(
                {
                    "flat": flat,
                    "completed": completed,
                    "observations": flow.notes,
                    "checks": [{"name": n, "passed": ok, "detail": d} for n, ok, d in flow.checks],
                },
                indent=2,
                default=str,
            ),
            encoding="utf-8",
        )
        print(f"report written to {args.out}")
    return 0 if passed else 1


if __name__ == "__main__":
    raise SystemExit(main())
