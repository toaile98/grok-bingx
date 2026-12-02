"""Forward paper run of the frozen bot specs on live VST prices. PAPER ONLY: no order is ever sent.

Registered in docs/strategies/forward_paper.md (window, criteria and bot versions are fixed there).
Each run:
  1. collects the newly closed 1h and 4h bars for BTC-USDT and ETH-USDT (public endpoints);
  2. runs each bot with its default parameters through the backtest engine over the stored bars,
     and counts only trades entered at or after the forward start and already closed;
  3. writes data/paper/<bot>.json (recomputed from the stored bars, so it is reproducible).

A position still open at the last bar is reported separately and is not counted: the engine closes
it at the last bar internally (exit reason "end_of_data"), and that close is not a real exit.

Nothing here can place an order: the module imports only the public market-data client and the
backtest engine (enforced by tests/safety/test_paper_forward_no_orders.py).

Usage (WSL venv, repo root):
    python scripts/paper_forward.py --once     # one run, prints a short summary
    python scripts/paper_forward.py --loop     # hourly, a couple of minutes after each bar closes
"""

from __future__ import annotations

import argparse
import json
import sys
import time
from dataclasses import asdict
from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from hedge_fund.backtesting.engine import run_backtest  # noqa: E402
from hedge_fund.backtesting.models import (  # noqa: E402
    BacktestConfig,
    FundingEvent,
    InstrumentRules,
)
from hedge_fund.bots.dip_buyer import DipBuyer  # noqa: E402
from hedge_fund.bots.squeeze_breaker import SqueezeBreaker  # noqa: E402
from hedge_fund.bots.trend_rider import TrendRider  # noqa: E402
from hedge_fund.database.connection import create_db_engine, create_session_factory  # noqa: E402
from hedge_fund.database.models import Base  # noqa: E402
from hedge_fund.exchange.bingx_rest import BingXVSTClient, Candle  # noqa: E402
from hedge_fund.market_data.collector import collect  # noqa: E402
from hedge_fund.market_data.repository import CandleRepository  # noqa: E402
from hedge_fund.market_data.timeframes import interval_ms  # noqa: E402

SYMBOLS = ("BTC-USDT", "ETH-USDT")
FORWARD_START_MS = int(datetime(2026, 12, 3, tzinfo=UTC).timestamp() * 1000)
FORWARD_END_MS = int(datetime(2027, 6, 3, tzinfo=UTC).timestamp() * 1000)
EQUITY = Decimal(2000)
RISK = Decimal("0.01")
SLIPPAGE = Decimal("0.0005")
HISTORY_START_MS = FORWARD_START_MS - 60 * 86_400_000  # first bars when the database is empty
DAY_MS = 86_400_000

# bot id -> (class, bar interval, bars of warm-up the bot needs before the forward start)
BOTS: dict[str, tuple[type, str, int]] = {
    "trend_rider": (TrendRider, "4h", 250),
    "dip_buyer": (DipBuyer, "1h", 800),
    "squeeze_breaker": (SqueezeBreaker, "1h", 300),
}


def _iso(ms: int) -> str:
    return datetime.fromtimestamp(ms / 1000, tz=UTC).strftime("%Y-%m-%d %H:%M")


def _text(value: Decimal) -> str:
    """A readable decimal: no exponent artefacts such as 0E-26."""
    return format(value.normalize(), "f") if value else "0"


def _summary(nets: list[Decimal]) -> dict[str, Any]:
    gains = sum((x for x in nets if x > 0), Decimal(0))
    losses = -sum((x for x in nets if x < 0), Decimal(0))
    total = sum(nets, Decimal(0))
    best = max(nets, default=Decimal(0))
    return {
        "trades": len(nets),
        "net_pnl": _text(total),
        "profit_factor": None if losses == 0 else _text(gains / losses),
        "net_pnl_without_best_trade": _text(total - best),
        "best_trade_net": _text(best),
    }


def collect_new_bars(client: BingXVSTClient, repo: CandleRepository, now_ms: int) -> list[str]:
    """Store the bars that have closed since the last run. Returns short notes for the log."""
    notes: list[str] = []
    for symbol in SYMBOLS:
        for interval in sorted({i for _, i, _ in BOTS.values()}):
            step = interval_ms(interval)
            end_ms = now_ms - (now_ms % step)  # exclusive: only fully closed bars
            latest = repo.latest_open_ms(symbol, interval)
            start_ms = HISTORY_START_MS if latest is None else latest + step
            if start_ms >= end_ms:
                continue
            report = collect(client, repo, symbol, interval, now_ms, start_ms, end_ms)
            notes.append(
                f"{symbol} {interval}: written {report.written}, gaps {len(report.gaps)}, "
                f"rejected {len(report.rejected)}, fresh {report.freshness.ok}"
            )
    return notes


def run_bot(
    bot_id: str,
    symbol: str,
    repo: CandleRepository,
    client: BingXVSTClient,
    rules: InstrumentRules,
    now_ms: int,
) -> tuple[dict[str, Any], list[Decimal]]:
    """Returns the JSON record for one bot and symbol, and the net PnL of its counted trades."""
    cls, interval, warmup = BOTS[bot_id]
    candles: list[Candle] = list(repo.load(symbol, interval))
    forward_idx = next(
        (i for i, c in enumerate(candles) if c.open_time_ms >= FORWARD_START_MS), None
    )
    if forward_idx is None or not candles:
        return {"symbol": symbol, "status": "no forward bars yet"}, []

    start = max(0, forward_idx - warmup)
    window = candles[start:]
    rates = client.funding_history(symbol, window[0].open_time_ms, now_ms)
    funding = [FundingEvent(r.funding_time_ms, r.funding_rate, r.mark_price) for r in rates]
    config = BacktestConfig(
        initial_equity=EQUITY,
        risk_per_trade=RISK,
        slippage_rate=SLIPPAGE,
        interval_ms=interval_ms(interval),
    )
    try:
        result = run_backtest(
            window,
            cls(),
            config,
            rules,
            funding=funding,
            evaluate_from_index=forward_idx - start,
            symbol=symbol,
            interval=interval,
        )
    except ValueError as exc:  # gapped series: refuse rather than guess
        return {"symbol": symbol, "status": f"refused: {exc}"}, []

    forward = [t for t in result.trades if t.entry_time_ms >= FORWARD_START_MS]
    closed = [t for t in forward if t.exit_reason != "end_of_data"]
    still_open = [t for t in forward if t.exit_reason == "end_of_data"]
    record = {
        "symbol": symbol,
        "interval": interval,
        "status": "ok",
        "last_bar": _iso(window[-1].open_time_ms),
        "funding_events_seen": len(funding),
        "summary": _summary([t.net_pnl for t in closed]),
        "open_at_last_bar": [
            {"side": t.side, "entry_time": _iso(t.entry_time_ms), "entry_price": str(t.entry_price)}
            for t in still_open
        ],
        "closed_trades": [
            {**{k: str(v) for k, v in asdict(t).items()}, "net_pnl": str(t.net_pnl)} for t in closed
        ],
    }
    return record, [t.net_pnl for t in closed]


def run_once(out_dir: Path, db_path: Path) -> dict[str, Any]:
    now_ms = int(time.time() * 1000)
    engine = create_db_engine(f"sqlite:///{db_path.as_posix()}")
    Base.metadata.create_all(engine)
    repo = CandleRepository(create_session_factory(engine))
    out_dir.mkdir(parents=True, exist_ok=True)

    per_bot: dict[str, Any] = {}
    with BingXVSTClient() as client:
        notes = collect_new_bars(client, repo, now_ms)
        rules_by = {s: InstrumentRules.from_contract(client.contract(s)) for s in SYMBOLS}
        for bot_id in BOTS:
            records: list[dict[str, Any]] = []
            nets: list[Decimal] = []
            for symbol in SYMBOLS:
                record, symbol_nets = run_bot(
                    bot_id, symbol, repo, client, rules_by[symbol], now_ms
                )
                records.append(record)
                nets.extend(symbol_nets)
            per_bot[bot_id] = {
                "bot": bot_id,
                "forward_start": _iso(FORWARD_START_MS),
                "forward_end": _iso(FORWARD_END_MS),
                "as_of": _iso(now_ms),
                "pooled_summary": _summary(nets),
                "symbols": records,
            }
            (out_dir / f"{bot_id}.json").write_text(
                json.dumps(per_bot[bot_id], indent=2), encoding="utf-8"
            )
    engine.dispose()
    with (out_dir / "paper.log").open("a", encoding="utf-8") as log:
        log.write(f"{_iso(now_ms)} UTC | " + " ; ".join(notes) + "\n")
    return per_bot


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Forward paper run (no orders).")
    parser.add_argument("--once", action="store_true")
    parser.add_argument("--loop", action="store_true", help="run every hour after the bar closes")
    parser.add_argument("--db", default="data/market.db")
    parser.add_argument("--out", default="data/paper")
    args = parser.parse_args(argv)
    db_path = (ROOT / args.db).resolve()
    out_dir = (ROOT / args.out).resolve()

    if args.loop:
        while True:
            try:
                result = run_once(out_dir, db_path)
                counts = ", ".join(
                    f"{k}={v['pooled_summary']['trades']}" for k, v in result.items()
                )
                print(f"{_iso(int(time.time() * 1000))} UTC run ok, closed trades: {counts}")
            except Exception as exc:  # noqa: BLE001 - keep the loop alive; log the type only
                print(f"{_iso(int(time.time() * 1000))} UTC run failed: {type(exc).__name__}")
            hour = 3_600_000
            now = int(time.time() * 1000)
            next_run = (now // hour + 1) * hour + 120_000
            time.sleep(max(0, next_run - now) / 1000)

    result = run_once(out_dir, db_path)
    for bot_id, record in result.items():
        print(bot_id, record["pooled_summary"])
        for s in record["symbols"]:
            print("   ", s["symbol"], s["status"], s.get("summary", {}))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
