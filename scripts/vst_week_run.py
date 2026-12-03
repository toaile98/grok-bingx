"""Owner-authorised one-week run on BingX VST (decision D-M9). Demo money only.

THIS PLACES REAL ORDERS ON VST (virtual money) when started with ``--i-approve-vst-demo-orders``.
Without that flag it only reads (balance, position mode, positions, open orders) and prints the
plan. Nothing else changes: no leverage, margin or position-mode call exists in this path.

What runs: the five bots on closed bars of BTC-USDT and ETH-USDT, every order through the signal
pipeline (Signal Validator, Risk Engine, Order Manager). Limits (config/vst_run.yaml and
config/risk.yaml): each bot has 10 % of the total balance, leverage 2x, 0.5 % risk per trade, daily
loss 3 %, bot drawdown 8 %, kill switch 15 %, halt and flatten at a 5 % portfolio loss, stop after
exactly 7 days. Alerts go to the log only (no Telegram, no outbound message of any kind).

State lives in data/vstrun/ (git-ignored): run.db (orders, ledger events, risk state, run state),
market_run.db (candles), status.json (read by the dashboard), run.log, RUN_ACTIVE (present while
the run is active) and run.lock (one instance at a time). A restart resumes the same run.

Usage (WSL venv, repo root):
    python scripts/vst_week_run.py                                  # read-only plan
    python scripts/vst_week_run.py --i-approve-vst-demo-orders      # start or resume the run
"""

from __future__ import annotations

import argparse
import fcntl
import json
import logging
import sys
import time
from collections.abc import Mapping
from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from hedge_fund.backtesting.models import InstrumentRules  # noqa: E402
from hedge_fund.config.loader import load_config, load_env_settings  # noqa: E402
from hedge_fund.database.connection import create_db_engine, create_session_factory  # noqa: E402
from hedge_fund.database.models import Base  # noqa: E402
from hedge_fund.exchange.bingx_readonly_account import BingXVSTReadOnlyAccount  # noqa: E402
from hedge_fund.exchange.bingx_rest import BingXVSTClient  # noqa: E402
from hedge_fund.exchange.bingx_vst_trading import BingXVSTTradingApi  # noqa: E402
from hedge_fund.execution.bingx_gateway import BingXVSTGateway  # noqa: E402
from hedge_fund.execution.store import OrderStore, PersistentStopIds  # noqa: E402
from hedge_fund.market_data.repository import CandleRepository  # noqa: E402
from hedge_fund.monitoring.alerts import LogAlertSink  # noqa: E402
from hedge_fund.vstrun import VSTMarketFeed, build_engine, load_run_settings  # noqa: E402
from hedge_fund.vstrun.engine import FINAL, STATE_KEY  # noqa: E402

RUN_DIR = ROOT / "data" / "vstrun"
ACTIVE = RUN_DIR / "RUN_ACTIVE"


def now_ms() -> int:
    return int(time.time() * 1000)


def log(message: str) -> None:
    print(f"{datetime.now(UTC).strftime('%Y-%m-%dT%H:%M:%SZ')} {message}", flush=True)


def total_balance(raw: Any) -> Decimal:
    """Equity of the VST futures account from the v3 balance answer (list of assets or one)."""
    item: Any = raw
    if isinstance(raw, list):
        matches = [r for r in raw if str(r.get("asset", "")).upper() in ("VST", "USDT", "VUSDT")]
        item = matches[0] if matches else (raw[0] if raw else {})
    if isinstance(item, dict) and isinstance(item.get("balance"), dict):
        item = item["balance"]
    value = item.get("equity", item.get("balance")) if isinstance(item, dict) else None
    if value is None:
        raise ValueError("balance answer has no equity or balance field")
    amount = Decimal(str(value))
    if amount <= 0:
        raise ValueError("balance is not positive")
    return amount


def exchange_problems(account: BingXVSTReadOnlyAccount, symbols: tuple[str, ...]) -> list[str]:
    problems: list[str] = []
    mode = account.position_mode()
    dual = mode.get("dualSidePosition") if isinstance(mode, dict) else None
    if str(dual).lower() != "false":
        problems.append(f"position mode must be One-way (dualSidePosition=false), got {dual!r}")
    for position in account.positions() or []:
        if str(position.get("symbol", "")) in symbols and Decimal(
            str(position.get("positionAmt", "0"))
        ) != Decimal(0):
            problems.append(f"{position.get('symbol')} already has a position")
    for symbol in symbols:
        if account.open_orders(symbol):
            problems.append(f"{symbol} already has open orders")
    return problems


def write_status(snapshot: Mapping[str, Any], notes: tuple[str, ...]) -> None:
    out = RUN_DIR / "status.json"
    temp = out.with_suffix(".tmp")
    payload = {**snapshot, "notes": list(notes), "written_at_ms": now_ms()}
    temp.write_text(json.dumps(payload, indent=2, default=str) + "\n", encoding="utf-8")
    temp.replace(out)


def main() -> int:
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawTextHelpFormatter
    )
    parser.add_argument("--i-approve-vst-demo-orders", action="store_true")
    approved: bool = parser.parse_args().i_approve_vst_demo_orders
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(message)s", stream=sys.stdout)
    logging.getLogger("httpx").setLevel(logging.WARNING)  # request URLs carry signatures

    config = load_config(ROOT / "config")
    settings = load_run_settings(ROOT / "config" / "vst_run.yaml")
    env = load_env_settings()
    api_key = env.bingx_vst_api_key.get_secret_value()
    secret = env.bingx_vst_secret.get_secret_value()
    if not api_key or not secret:
        print("BINGX_VST_API_KEY or BINGX_VST_SECRET is empty in .env", file=sys.stderr)
        return 2
    enabled = sorted(b for b, c in config.bots.items() if c.enabled)

    RUN_DIR.mkdir(parents=True, exist_ok=True)
    lock = (RUN_DIR / "run.lock").open("w")
    try:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        print("another week run process is already running", file=sys.stderr)
        return 3

    db = create_db_engine(f"sqlite:///{(RUN_DIR / 'run.db').as_posix()}")
    Base.metadata.create_all(db)
    store = OrderStore(create_session_factory(db))
    saved = store.get_state(STATE_KEY)
    if saved is not None and saved.get("status") in FINAL:
        log(f"the run is already finished ({saved['status']}: {saved.get('halt_reason', '')})")
        ACTIVE.unlink(missing_ok=True)
        return 0

    with (
        BingXVSTReadOnlyAccount(api_key, secret) as account,
        BingXVSTClient() as public,
        BingXVSTTradingApi(api_key, secret, permit_writes=approved) as api,
    ):
        account.sync_server_time()
        api.sync_server_time()
        if saved is None:
            problems = exchange_problems(account, settings.symbols)
            if problems:
                print("PREFLIGHT FAILED, nothing was sent:")
                for problem in problems:
                    print(f"  - {problem}")
                return 4  # a start-up condition failed: the watcher must not retry this
            total = total_balance(account.balance())
            initial = config.system.portfolio.bot_equities(total)
        else:
            initial = {k: Decimal(v) for k, v in saved["initial_equity"].items()}
            total = sum(initial.values(), Decimal(0)) / config.system.portfolio.capital_fraction
        log(f"enabled bots: {enabled}; symbols: {list(settings.symbols)}")
        log(f"total balance {total:.2f}; per bot {next(iter(initial.values())):.2f}")
        if not approved:
            print("\nplan only. Re-run with --i-approve-vst-demo-orders to start or resume.")
            return 0

        market_db = create_db_engine(f"sqlite:///{(RUN_DIR / 'market_run.db').as_posix()}")
        Base.metadata.create_all(market_db)
        candles = CandleRepository(create_session_factory(market_db))
        feed = VSTMarketFeed(public, candles, log)

        def one_way() -> bool:
            return str(account.position_mode().get("dualSidePosition")).lower() == "false"

        def exchange_rules() -> dict[str, InstrumentRules]:
            return {
                s: InstrumentRules.from_contract(public.contracts(s)[0]) for s in settings.symbols
            }

        engine = build_engine(
            config=config,
            settings=settings,
            store=store,
            gateway=BingXVSTGateway(api, stop_ids=PersistentStopIds(store, now_ms)),
            feed=feed,
            clock_ms=now_ms,
            initial_equity=initial,
            rules=exchange_rules(),
            position_mode_is_one_way=one_way,
            exchange_rules=exchange_rules,
            alert_sinks=[LogAlertSink()],
            log=log,
        )
        started = engine.begin()
        ACTIVE.write_text(datetime.now(UTC).isoformat() + "\n", encoding="utf-8")
        log("run started" if started else "run resumed")
        while True:
            began = time.monotonic()
            report = engine.tick()
            write_status(engine.snapshot(), report.notes)
            if report.status in FINAL:
                log(f"run finished: {report.status}")
                ACTIVE.unlink(missing_ok=True)
                return 0
            time.sleep(max(1.0, settings.tick_seconds - (time.monotonic() - began)))


if __name__ == "__main__":
    raise SystemExit(main())
