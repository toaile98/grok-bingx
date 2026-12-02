"""Run the reference SMA-cross strategy with costs and walk-forward folds on stored candles.

This is an ENGINE CHECK, not a bot evaluation. The reference strategy has fixed, untuned parameters.

Example (WSL venv, repo root, after download_market_data.py):
    python scripts/run_backtest.py --symbol BTC-USDT --interval 1h --folds 4 --warmup 60
"""

from __future__ import annotations

import argparse
import sys
from decimal import Decimal
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from hedge_fund.backtesting.models import (  # noqa: E402
    BacktestConfig,
    FundingEvent,
    InstrumentRules,
)
from hedge_fund.backtesting.reference import SmaCrossReference  # noqa: E402
from hedge_fund.backtesting.walk_forward import walk_forward  # noqa: E402
from hedge_fund.database.connection import create_db_engine, create_session_factory  # noqa: E402
from hedge_fund.exchange.bingx_rest import BingXVSTClient  # noqa: E402
from hedge_fund.market_data.repository import CandleRepository  # noqa: E402
from hedge_fund.market_data.timeframes import TIMEFRAME_MS  # noqa: E402

FUNDING_INTERVAL_MS = 8 * 3600 * 1000  # BingX USDT-M perpetuals settle every 8h (verified on VST)


def _pct(value: Decimal | None) -> str:
    return "n/a" if value is None else f"{float(value) * 100:.2f}%"


def _num(value: Decimal | float | None, digits: int = 2) -> str:
    return "n/a" if value is None else f"{float(value):.{digits}f}"


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Engine check with the reference strategy.")
    parser.add_argument("--symbol", required=True)
    parser.add_argument("--interval", required=True, choices=sorted(TIMEFRAME_MS))
    parser.add_argument("--folds", type=int, default=4)
    parser.add_argument("--warmup", type=int, default=60, help="warm-up bars before each fold")
    parser.add_argument("--equity", default="2000", help="virtual equity for this bot (VUSDT)")
    parser.add_argument("--risk", default="0.01")
    parser.add_argument("--slippage", default="0.0005")
    parser.add_argument("--db", default="data/market.db")
    args = parser.parse_args(argv)

    db_path = (ROOT / args.db).resolve()
    if not db_path.exists():
        print(f"no database at {db_path}; run download_market_data.py first", file=sys.stderr)
        return 2
    engine = create_db_engine(f"sqlite:///{db_path.as_posix()}")
    repo = CandleRepository(create_session_factory(engine))
    candles = list(repo.load(args.symbol, args.interval))
    engine.dispose()
    if not candles:
        print("no stored candles for this symbol/interval", file=sys.stderr)
        return 2

    step = TIMEFRAME_MS[args.interval]
    first, last = candles[0].open_time_ms, candles[-1].open_time_ms + step
    with BingXVSTClient() as client:
        rules = InstrumentRules.from_contract(client.contract(args.symbol))
        funding_rates = client.funding_history(args.symbol, first, last)
    funding = [
        FundingEvent(time_ms=r.funding_time_ms, rate=r.funding_rate, mark_price=r.mark_price)
        for r in funding_rates
    ]
    # Coverage check: VST funding history can have holes. Missing settlements mean missing
    # funding cost in the backtest, so say so instead of silently under-charging.
    expected = (last - first) // FUNDING_INTERVAL_MS
    gaps_h = [
        (b.time_ms - a.time_ms) / 3_600_000 for a, b in zip(funding, funding[1:], strict=False)
    ]
    max_gap_h = max(gaps_h, default=0.0)
    coverage = len(funding) / expected if expected else 0.0
    warn = (
        "  WARNING: funding history incomplete, funding cost is understated"
        if coverage < 0.9
        else ""
    )
    print(
        f"funding coverage: {len(funding)} of ~{expected} expected (8h cadence), "
        f"max gap {max_gap_h:.0f}h{warn}"
    )

    config = BacktestConfig(
        initial_equity=Decimal(args.equity),
        risk_per_trade=Decimal(args.risk),
        slippage_rate=Decimal(args.slippage),
        interval_ms=step,
    )
    summary = walk_forward(
        candles,
        lambda: SmaCrossReference(),
        config,
        rules,
        folds=args.folds,
        warmup_bars=args.warmup,
        funding=funding,
    )

    print(
        f"symbol={args.symbol} interval={args.interval} bars={len(candles)} "
        f"funding_events={len(funding)} folds={args.folds} warmup={args.warmup}"
    )
    print(
        f"rules: min_qty={rules.min_quantity} min_notional={rules.min_notional_usdt} "
        f"taker={rules.taker_fee_rate} slippage={args.slippage}"
    )
    header = (
        f"{'fold':>4} {'trades':>6} {'net_ret':>8} {'bench':>8} "
        f"{'maxDD':>7} {'PF':>6} {'sharpe':>7} {'expos':>6}"
    )
    print(header)
    for f in summary.folds:
        m = f.strategy
        print(
            f"{f.index:>4} {m.trades:>6} {_pct(m.net_return):>8} {_pct(f.benchmark_return):>8} "
            f"{_pct(m.max_drawdown):>7} {_num(m.profit_factor):>6} {_num(m.sharpe):>7} "
            f"{_pct(m.exposure):>6}"
        )
    print(
        f"summary: profitable_folds={_pct(summary.profitable_fraction)} "
        f"median_net={_pct(summary.median_net_return)} "
        f"median_bench={_pct(summary.median_benchmark_return)} "
        f"beats_bench={_pct(summary.beats_benchmark_fraction)} trades={summary.total_trades}"
    )
    fees = sum((f.strategy.fees_total for f in summary.folds), Decimal(0))
    funding_total = sum((f.strategy.funding_total for f in summary.folds), Decimal(0))
    print(f"costs: fees={fees:.2f} funding={funding_total:.2f} VUSDT (all folds)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
