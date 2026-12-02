"""Sprint 9 end-to-end run: the real Order Manager and the real VST gateway, minimum-size orders.

THIS PLACES REAL ORDERS ON VST. VST is the simulated environment (virtual money), but the orders
are real orders on that exchange. Without ``--i-approve-vst-demo-orders`` the script is read-only:
it runs the preflight, sizes the two entries through the Risk Engine, reconciles an empty book with
the exchange and prints what it WOULD do.

What the live run does (BTC-USDT only, two virtual bots with a tiny virtual equity each, so the
Risk Engine sizes about 0.0002 BTC per bot; the script refuses more than 0.0005 BTC per bot):

 1. reconcile an empty ledger with the exchange (must agree);
 2. bot A enters long  -> one market order, exchange stop placed;
 3. bot B enters long with the SAME stop -> the net position grows, the stop price does not change.
    The script reads the stop's quantity from the open orders and compares it with the position
    (docs/vst_integration.md, open item 2). Run 1 showed that VST does not resize the stop, so the
    Order Manager must; this step checks that it does;
 4. both bots tighten their stop -> the Order Manager moves the exchange stop (cancelReplace);
 5. bot A exits (partial for the exchange, reduce-only), the stop is read again;
 6. bot B exits -> the exchange is flat and the stop is cancelled;
 7. reconcile again; compare exchange, ledger, order store and a ledger rebuilt from the store.

The clean-up in ``finally`` cancels the stops and closes anything left with reduce-only orders, and
the script ends by saying whether BTC-USDT is flat. It never changes leverage, margin mode or
position mode.

Usage (WSL venv, repo root):
    python scripts/vst_e2e_demo.py                                    # read-only plan
    python scripts/vst_e2e_demo.py --i-approve-vst-demo-orders --out docs/evidence/e2e.json
"""

from __future__ import annotations

import argparse
import contextlib
import json
import sys
import tempfile
import time
from collections.abc import Callable
from decimal import ROUND_DOWN, Decimal
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(ROOT / "scripts"))

import httpx  # noqa: E402
import verify_vst_orders as vv  # noqa: E402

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
from hedge_fund.execution.order_manager import (  # noqa: E402
    BatchResult,
    BotRequest,
    OrderManager,
    rebuild_ledger,
)
from hedge_fund.execution.store import OrderStore  # noqa: E402
from hedge_fund.portfolio.ledger import PortfolioLedger  # noqa: E402
from hedge_fund.risk.engine import EntryProposal, ExitProposal, RiskEngine  # noqa: E402
from hedge_fund.risk.state import RiskState  # noqa: E402

SYMBOL = vv.SYMBOL
BOT_A, BOT_B = "demo_a", "demo_b"
BOT_EQUITY = Decimal(50)  # virtual VST per bot: 1% risk = 0.5 VST
INITIAL = {BOT_A: BOT_EQUITY, BOT_B: BOT_EQUITY}
STOP_DISTANCE = Decimal("0.03")  # entry stop 3% below the last price
MAX_QUANTITY_PER_BOT = Decimal("0.0005")  # hard cap in this script, whatever the Risk Engine says
SLIPPAGE = Decimal("0.0005")
TOTAL_SECONDS_LIMIT = 300
PRICE_STEP = Decimal("0.1")


class Abort(Exception):
    """A step cannot continue. The run goes straight to the clean-up."""


def now_ms() -> int:
    return int(time.time() * 1000)


def round_price(value: Decimal) -> Decimal:
    return value.quantize(PRICE_STEP, rounding=ROUND_DOWN)


def net_of(rows: Any) -> Decimal:
    total = Decimal(0)
    for row in rows or []:
        amount = Decimal(str(row.get("positionAmt", "0")))
        side = str(row.get("positionSide", "")).upper()
        total += -abs(amount) if side == "SHORT" else amount if side == "BOTH" else abs(amount)
    return total


class Run:
    def __init__(
        self,
        api: BingXVSTTradingApi,
        manager: OrderManager,
        ledger: PortfolioLedger,
        risk: RiskEngine,
        store: OrderStore,
        rules: InstrumentRules,
        public: BingXVSTClient,
    ) -> None:
        self.api = api
        self.manager = manager
        self.ledger = ledger
        self.risk = risk
        self.store = store
        self.rules = rules
        self.public = public
        self.observations: list[dict[str, Any]] = []
        self.results: list[tuple[str, BatchResult]] = []
        self.checks: list[tuple[str, bool, str]] = []

    # ---------------------------------------------------------------------------- helpers
    def last(self) -> Decimal:
        return self.public.ticker(SYMBOL).last_price

    def note(self, name: str, **data: Any) -> None:
        self.observations.append({"step": name, "at_ms": now_ms(), **data})
        print(f"[{name}] {json.dumps(data, default=str)[:700]}")

    def check(self, name: str, passed: bool, detail: str = "") -> None:
        self.checks.append((name, passed, detail))
        print(f"  {'PASS' if passed else 'FAIL'}  {name}{': ' + detail if detail else ''}")

    def view(self) -> dict[str, Any]:
        """What the exchange says right now, read straight from the exchange (never the ledger)."""
        net = net_of(self.api.positions(SYMBOL))
        orders = self.api.open_orders(SYMBOL)
        stops = [o for o in orders if o.get("type") == "STOP_MARKET"]
        return {
            "net": net,
            "stops": [
                {
                    "id": str(o.get("orderID") or o.get("orderId")),
                    "side": o.get("side"),
                    "stopPrice": o.get("stopPrice"),
                    "origQty": o.get("origQty"),
                    "closePosition": o.get("closePosition"),
                }
                for o in stops
            ],
            "other_open_orders": len(orders) - len(stops),
        }

    def settle(self, expected_net: Decimal) -> dict[str, Any]:
        view: dict[str, Any] = {}
        for _ in range(5):
            view = self.view()
            if view["net"] == expected_net:
                break
            time.sleep(1.0)
        return view

    def entry(self, bot: str, stop_price: Decimal, last: Decimal) -> BotRequest:
        proposal = EntryProposal(bot, SYMBOL, "LONG", last, stop_price, now_ms())
        decision = self.risk.evaluate_entry(proposal, self.rules, {SYMBOL: last})
        if not decision.approved:
            raise Abort(f"Risk Engine refused {bot}: {decision.reasons}")
        if decision.quantity > MAX_QUANTITY_PER_BOT:
            raise Abort(f"{bot} would trade {decision.quantity} BTC, above the script cap")
        return BotRequest(bot, SYMBOL, decision.quantity, "ENTRY", decision, stop_price)

    def exit(self, bot: str) -> BotRequest:
        position = self.ledger.account(bot).positions[SYMBOL]
        decision = self.risk.evaluate_exit(ExitProposal(bot, SYMBOL))
        return BotRequest(bot, SYMBOL, -position.quantity, "EXIT", decision)

    def submit(self, name: str, request: BotRequest, last: Decimal) -> BatchResult:
        result = self.manager.submit_batch(SYMBOL, [request], {SYMBOL: last})
        self.results.append((name, result))
        self.note(
            name,
            client_order_id=result.client_order_id,
            state=result.state.value,
            reasons=list(result.reasons),
            blocks={f"{s}/{k}": v for (s, k), v in self.manager.blocks.items()},
        )
        if result.state.value != "FILLED":
            raise Abort(f"{name}: order ended in {result.state.value} {list(result.reasons)}")
        if self.manager.blocks:
            raise Abort(f"{name}: the Order Manager blocked the symbol: {self.manager.blocks}")
        return result

    # ------------------------------------------------------------------------------ steps
    def step_reconcile_empty(self) -> None:
        report = self.manager.reconcile()
        self.note("reconcile_start", ok=report.ok, differences=report.differences)
        if not report.ok:
            raise Abort(f"the exchange does not match an empty ledger: {report.differences}")

    def step_enter_a(self) -> None:
        last = self.last()
        stop = round_price(last * (1 - STOP_DISTANCE))
        result = self.submit("enter_a", self.entry(BOT_A, stop, last), last)
        qty = self.ledger.net_quantity(SYMBOL)
        view = self.settle(qty)
        self.note("after_enter_a", ledger_net=qty, exchange=view)
        self.check("A: exchange position equals ledger", view["net"] == qty, f"{view['net']}")
        self.check("A: exactly one exchange stop", len(view["stops"]) == 1, str(view["stops"]))
        if view["stops"]:
            self.check(
                "A: exchange stop price is A's stop",
                Decimal(str(view["stops"][0]["stopPrice"])) == stop,
                f"{view['stops'][0]['stopPrice']} vs {stop}",
            )
        order = self.store.get(result.client_order_id)
        self.note(
            "order_a",
            filled=order.filled_quantity,
            avg_price=order.avg_price,
            fee=order.fee_total,
        )

    def step_enter_b(self) -> None:
        stop = self.ledger.account(BOT_A).positions[SYMBOL].stop_price
        last = self.last()
        self.submit("enter_b", self.entry(BOT_B, stop, last), last)
        qty = self.ledger.net_quantity(SYMBOL)
        view = self.settle(qty)
        self.note("after_enter_b", ledger_net=qty, exchange=view)
        self.check("B: exchange position equals ledger", view["net"] == qty, f"{view['net']}")
        self.check("B: still exactly one exchange stop", len(view["stops"]) == 1)
        if len(view["stops"]) == 1:
            stop_qty = Decimal(str(view["stops"][0]["origQty"]))
            follows = stop_qty == view["net"]
            self.note(
                "stop_quantity_after_growth",
                stop_quantity=stop_qty,
                position=view["net"],
                follows=follows,
                closePosition=view["stops"][0]["closePosition"],
            )
            # Run 1 on VST (docs/evidence/e2e_run1_*.json): the exchange does NOT resize a
            # closePosition stop when the position grows, so the Order Manager has to.
            self.check(
                "B: the stop covers the whole position (resized by the Order Manager)",
                follows,
                f"stop {stop_qty}, position {view['net']}",
            )

    def step_tighten_stops(self) -> None:
        last = self.last()
        old = self.ledger.account(BOT_A).positions[SYMBOL].stop_price
        new = round_price(old + (last - old) / 2)
        if not (old < new < last * Decimal("0.995")):
            raise Abort(f"cannot pick a sensible tighter stop: old {old}, new {new}, last {last}")
        for bot in (BOT_A, BOT_B):
            self.ledger.move_stop(bot, SYMBOL, new)
        self.manager.sync_exchange_stop(SYMBOL)
        qty = self.ledger.net_quantity(SYMBOL)
        view = self.settle(qty)
        self.note(
            "after_stop_move",
            new_stop=new,
            exchange=view,
            blocks={f"{s}/{k}": v for (s, k), v in self.manager.blocks.items()},
        )
        self.check("stop move: no block", not self.manager.blocks, str(self.manager.blocks))
        self.check("stop move: exactly one stop", len(view["stops"]) == 1, str(view["stops"]))
        if len(view["stops"]) == 1:
            self.check(
                "stop move: price is the new one",
                Decimal(str(view["stops"][0]["stopPrice"])) == new,
                f"{view['stops'][0]['stopPrice']} vs {new}",
            )
            self.check(
                "stop move: quantity equals the whole position",
                Decimal(str(view["stops"][0]["origQty"])) == view["net"],
                f"{view['stops'][0]['origQty']} vs {view['net']}",
            )

    def step_exit_a(self) -> None:
        last = self.last()
        self.submit("exit_a", self.exit(BOT_A), last)
        qty = self.ledger.net_quantity(SYMBOL)
        view = self.settle(qty)
        self.note("after_exit_a", ledger_net=qty, exchange=view)
        self.check("exit A: exchange position equals ledger", view["net"] == qty, f"{view['net']}")
        self.check("exit A: a stop still protects B", len(view["stops"]) == 1, str(view["stops"]))
        if len(view["stops"]) == 1:
            self.note(
                "stop_quantity_after_partial_exit",
                stop_quantity=view["stops"][0]["origQty"],
                position=view["net"],
            )
            self.check(
                "exit A: the stop covers exactly B's position",
                Decimal(str(view["stops"][0]["origQty"])) == view["net"],
                f"stop {view['stops'][0]['origQty']}, position {view['net']}",
            )

    def step_exit_b(self) -> None:
        last = self.last()
        self.submit("exit_b", self.exit(BOT_B), last)
        view = self.settle(Decimal(0))
        self.note("after_exit_b", exchange=view)
        self.check("exit B: exchange is flat", view["net"] == 0, f"{view['net']}")
        self.check("exit B: no stop left", not view["stops"], str(view["stops"]))
        self.check("exit B: no other open order", view["other_open_orders"] == 0)

    def step_reconcile_end(self) -> None:
        report = self.manager.reconcile()
        self.note("reconcile_end", ok=report.ok, differences=report.differences)
        self.check("final reconcile agrees", report.ok, str(report.differences))

    # -------------------------------------------------------------------------- final checks
    def final_checks(self, initial: dict[str, Decimal]) -> None:
        self.check(
            "every order ended FILLED",
            bool(self.results) and all(r.state.value == "FILLED" for _, r in self.results),
            ", ".join(f"{n}={r.state.value}" for n, r in self.results),
        )
        self.check("no unresolved order in the store", not self.store.active_orders())
        self.check("no block left", not self.manager.blocks, str(self.manager.blocks))
        self.check("ledger is flat", self.ledger.net_quantity(SYMBOL) == 0)
        store_fees = sum(
            (self.store.get(r.client_order_id).fee_total for _, r in self.results), Decimal(0)
        )
        ledger_fees = sum((a.fees_paid for a in self.ledger.accounts.values()), Decimal(0))
        self.check(
            "fees in the store equal fees in the ledger",
            store_fees == ledger_fees,
            f"{store_fees} vs {ledger_fees}",
        )
        rebuilt = rebuild_ledger(self.store, initial)
        same = all(
            rebuilt.account(b).equity({}) == self.ledger.account(b).equity({}) for b in initial
        )
        self.check("a ledger rebuilt from the store gives the same equity", same)
        for bot in initial:
            account = self.ledger.account(bot)
            self.note(
                f"books_{bot}",
                realized_pnl=account.realized_pnl,
                fees=account.fees_paid,
                equity=account.equity({}),
            )


def sizing_plan(run: Run, last: Decimal) -> list[str]:
    """Read-only: what the Risk Engine would approve right now."""
    problems: list[str] = []
    stop = round_price(last * (1 - STOP_DISTANCE))
    for bot in (BOT_A, BOT_B):
        decision = run.risk.evaluate_entry(
            EntryProposal(bot, SYMBOL, "LONG", last, stop, now_ms()), run.rules, {SYMBOL: last}
        )
        print(
            f"  {bot}: approved={decision.approved} quantity={decision.quantity} "
            f"notional={decision.notional:.2f} leverage={decision.leverage:.2f}x "
            f"worst-case loss={decision.worst_case_loss:.3f} VST "
            f"{'' if decision.approved else decision.reasons}"
        )
        if not decision.approved:
            problems.append(f"Risk Engine refuses {bot}: {decision.reasons}")
        elif decision.quantity > MAX_QUANTITY_PER_BOT:
            problems.append(f"{bot} would trade {decision.quantity} BTC, above the script cap")
    print(f"  entry stop {stop} (last {last}, {STOP_DISTANCE:.0%} below)")
    return problems


def make_run(
    api: BingXVSTTradingApi,
    public: BingXVSTClient,
    rules: InstrumentRules,
    store: OrderStore,
    params: RiskParams,
) -> Run:
    """Wire the real Order Manager to the VST gateway over ``api`` (used by the tests as well)."""
    ledger = PortfolioLedger(INITIAL)
    state = RiskState(params)
    risk = RiskEngine(params, ledger, state, slippage_rate=SLIPPAGE)
    manager = OrderManager(
        ledger=ledger,
        risk_state=state,
        gateway=BingXVSTGateway(api),
        store=store,
        rules={SYMBOL: rules},
        slippage_rate=SLIPPAGE,
        clock_ms=now_ms,
    )
    return Run(api, manager, ledger, risk, store, rules, public)


def run_all(run: Run) -> tuple[bool, bool]:
    """Run the steps in order, then always clean up. Returns (all steps completed, flat)."""
    steps: list[tuple[str, Callable[[], None]]] = [
        ("reconcile_empty", run.step_reconcile_empty),
        ("enter_a", run.step_enter_a),
        ("enter_b", run.step_enter_b),
        ("tighten_stops", run.step_tighten_stops),
        ("exit_a", run.step_exit_a),
        ("exit_b", run.step_exit_b),
        ("reconcile_end", run.step_reconcile_end),
    ]
    started = time.time()
    completed = False
    flat = False
    try:
        for name, step in steps:
            if time.time() - started > TOTAL_SECONDS_LIMIT:
                raise Abort("time limit reached")
            print(f"\n== {name}")
            step()
        completed = True
    except Abort as exc:
        print(f"\nABORT: {exc}")
    except (BingXAPIError, httpx.HTTPError, ValueError, KeyError) as exc:
        print(f"\nSTOPPED by {type(exc).__name__}: {exc}")
    finally:
        rec = vv.Recorder()
        flat = vv.cleanup(run.api, rec, "e2e")
        run.note(
            "cleanup",
            closed_with_reduce_only=len([s for s in rec.steps if "cleanup_close" in s["step"]]),
            stops_cancelled=len([s for s in rec.steps if "cleanup_cancel_stop" in s["step"]]),
            flat=flat,
        )
    return completed, flat


def main() -> int:
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawTextHelpFormatter
    )
    parser.add_argument("--i-approve-vst-demo-orders", action="store_true")
    parser.add_argument("--out", type=Path, default=None)
    parser.add_argument("--db", type=Path, default=None, help="keep the order DB at this path")
    args = parser.parse_args()
    with contextlib.ExitStack() as stack:
        return execute(args, stack)


def execute(args: argparse.Namespace, stack: contextlib.ExitStack) -> int:
    approved: bool = args.i_approve_vst_demo_orders

    settings = load_env_settings()
    api_key = settings.bingx_vst_api_key.get_secret_value()
    secret = settings.bingx_vst_secret.get_secret_value()
    if not api_key or not secret:
        print("BINGX_VST_API_KEY or BINGX_VST_SECRET is empty in .env", file=sys.stderr)
        return 2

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
    tmp_dir = stack.enter_context(tempfile.TemporaryDirectory(prefix="hf-e2e-"))
    db_path = args.db or Path(tmp_dir) / "e2e_orders.db"
    engine = create_db_engine(f"sqlite:///{db_path.as_posix()}")
    stack.callback(engine.dispose)
    Base.metadata.create_all(engine)
    store = OrderStore(create_session_factory(engine))
    exit_code = 1

    with (
        BingXVSTClient() as public,
        BingXVSTTradingApi(api_key, secret, permit_writes=approved) as api,
    ):
        api.sync_server_time()
        rules = InstrumentRules.from_contract(public.contracts(SYMBOL)[0])
        run = make_run(api, public, rules, store, params)
        manager = run.manager
        last = run.last()
        print(
            f"{SYMBOL} last={last}; min quantity {rules.min_quantity}, "
            f"min notional {rules.min_notional_usdt}, taker fee {rules.taker_fee_rate}"
        )
        print(f"virtual equity: {BOT_EQUITY} VST per bot; order DB: {db_path}")

        manager.recover()
        if not approved:
            print("\nPLAN (read-only):")
            report = manager.reconcile()  # reads only; also lets the Risk Engine approve
            print(f"  empty-book reconcile: ok={report.ok} {report.differences}")
            plan_problems = sizing_plan(run, last)
            for problem in plan_problems:
                print(f"  PROBLEM: {problem}")
            print("\nplan only. Re-run with --i-approve-vst-demo-orders to place the VST orders.")
            return 0 if report.ok and not plan_problems else 1

        completed, flat = run_all(run)

        print("\nFINAL CHECKS")
        if completed:
            run.final_checks(INITIAL)
        passed = all(ok for _, ok, _ in run.checks) and completed and flat
        print(f"\n{SYMBOL} flat at the end: {flat}")
        print(f"all steps completed: {completed}; all checks passed: {passed}")
        exit_code = 0 if passed else 1

        if args.out:
            args.out.parent.mkdir(parents=True, exist_ok=True)
            args.out.write_text(
                json.dumps(
                    {
                        "symbol": SYMBOL,
                        "flat": flat,
                        "completed": completed,
                        "observations": run.observations,
                        "checks": [
                            {"name": n, "passed": ok, "detail": d} for n, ok, d in run.checks
                        ],
                        "orders": [
                            {
                                "step": n,
                                "client_order_id": r.client_order_id,
                                "state": r.state.value,
                            }
                            for n, r in run.results
                        ],
                    },
                    indent=2,
                    default=str,
                ),
                encoding="utf-8",
            )
            print(f"report written to {args.out}")
    return exit_code


if __name__ == "__main__":
    raise SystemExit(main())
