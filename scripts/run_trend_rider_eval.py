"""Single-shot evaluation of Trend Rider against the pre-registered acceptance criteria.

Settings are fixed by docs/strategies/trend_rider.md (section 10 and 11). This script has NO
parameter options for the strategy on purpose: the strategy runs with its default parameters, and
the evaluation settings below match the spec. Run it once and record the outcome, pass or fail.

Example (WSL venv, repo root, after download_market_data.py for both symbols at 4h):
    python scripts/run_trend_rider_eval.py --out docs/strategies/trend_rider_results.md
"""

from __future__ import annotations

import argparse
import sys
from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from hedge_fund.backtesting.acceptance import evaluate_acceptance, pool  # noqa: E402
from hedge_fund.backtesting.models import (  # noqa: E402
    BacktestConfig,
    FundingEvent,
    InstrumentRules,
)
from hedge_fund.backtesting.walk_forward import WalkForwardSummary, walk_forward  # noqa: E402
from hedge_fund.bots.trend_rider import TrendRider  # noqa: E402
from hedge_fund.database.connection import create_db_engine, create_session_factory  # noqa: E402
from hedge_fund.exchange.bingx_rest import BingXVSTClient, Candle  # noqa: E402
from hedge_fund.market_data.repository import CandleRepository  # noqa: E402

SYMBOLS = ("BTC-USDT", "ETH-USDT")
INTERVAL = "4h"
INTERVAL_MS = 4 * 3600 * 1000
FUNDING_INTERVAL_MS = 8 * 3600 * 1000
FOLDS = 6
WARMUP = 250
EQUITY = Decimal(2000)
RISK = Decimal("0.01")
SLIPPAGE_BASE = Decimal("0.0005")
SLIPPAGE_STRESS = Decimal("0.001")
SYNTHETIC_FUNDING_RATE = Decimal("0.0001")


def _pct(value: Decimal | None) -> str:
    return "n/a" if value is None else f"{float(value) * 100:.2f}%"


def _num(value: Decimal | float | None, digits: int = 2) -> str:
    return "n/a" if value is None else f"{float(value):.{digits}f}"


def _iso(ms: int) -> str:
    return datetime.fromtimestamp(ms / 1000, tz=UTC).strftime("%Y-%m-%d")


def synthetic_funding(candles: list[Candle]) -> list[FundingEvent]:
    """A constant 0.01% rate every 8h (00:00, 08:00, 16:00 UTC); mark price = candle open."""
    events: list[FundingEvent] = []
    for c in candles:
        if c.open_time_ms % FUNDING_INTERVAL_MS == 0:
            events.append(FundingEvent(c.open_time_ms, SYNTHETIC_FUNDING_RATE, c.open))
    return events


def run_scenario(
    candles: list[Candle],
    rules: InstrumentRules,
    funding: list[FundingEvent],
    slippage: Decimal,
) -> WalkForwardSummary:
    config = BacktestConfig(
        initial_equity=EQUITY,
        risk_per_trade=RISK,
        slippage_rate=slippage,
        interval_ms=INTERVAL_MS,
    )
    return walk_forward(
        candles,
        lambda: TrendRider(),
        config,
        rules,
        folds=FOLDS,
        warmup_bars=WARMUP,
        funding=funding,
    )


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Single-shot Trend Rider evaluation.")
    parser.add_argument("--db", default="data/market.db")
    parser.add_argument("--out", default=None, help="write the report to this markdown file")
    args = parser.parse_args(argv)

    db_path = (ROOT / args.db).resolve()
    if not db_path.exists():
        print(f"no database at {db_path}", file=sys.stderr)
        return 2
    engine = create_db_engine(f"sqlite:///{db_path.as_posix()}")
    repo = CandleRepository(create_session_factory(engine))
    data = {s: list(repo.load(s, INTERVAL)) for s in SYMBOLS}
    engine.dispose()
    for s, c in data.items():
        if len(c) < WARMUP + FOLDS:
            print(f"not enough {INTERVAL} candles for {s}: {len(c)}", file=sys.stderr)
            return 2

    lines: list[str] = []

    def out(text: str = "") -> None:
        lines.append(text)
        print(text)

    out("# Trend Rider v0.1.0: evaluation results")
    out()
    out(f"Run at {datetime.now(UTC).strftime('%Y-%m-%d %H:%M UTC')} on stored VST candles.")
    out(
        f"Settings (pre-registered): {FOLDS} folds, {WARMUP} warm-up bars, equity {EQUITY} VUSDT "
        f"per fold, risk {RISK:.0%}, slippage {SLIPPAGE_BASE} base / {SLIPPAGE_STRESS} stress."
    )
    out()

    base: list[WalkForwardSummary] = []
    slip: list[WalkForwardSummary] = []
    fund: list[WalkForwardSummary] = []
    provisional = False
    with BingXVSTClient() as client:
        for symbol in SYMBOLS:
            candles = data[symbol]
            first = candles[0].open_time_ms
            last = candles[-1].open_time_ms + INTERVAL_MS
            rules = InstrumentRules.from_contract(client.contract(symbol))
            rates = client.funding_history(symbol, first, last)
            vst_funding = [
                FundingEvent(r.funding_time_ms, r.funding_rate, r.mark_price) for r in rates
            ]
            expected = (last - first) // FUNDING_INTERVAL_MS
            coverage = len(vst_funding) / expected if expected else 0.0
            if coverage < 0.9:
                provisional = True
            out(
                f"## {symbol}: {len(candles)} bars, {_iso(first)} to {_iso(last)}; "
                f"VST funding events {len(vst_funding)} of ~{expected} ({coverage:.0%})"
            )
            out()
            base_run = run_scenario(candles, rules, vst_funding, SLIPPAGE_BASE)
            slip_run = run_scenario(candles, rules, vst_funding, SLIPPAGE_STRESS)
            fund_run = run_scenario(candles, rules, synthetic_funding(candles), SLIPPAGE_BASE)
            base.append(base_run)
            slip.append(slip_run)
            fund.append(fund_run)

            out(
                "| fold | period | trades | net return | benchmark | max DD | PF | fees | funding |"
            )
            out("|---:|---|---:|---:|---:|---:|---:|---:|---:|")
            for f in base_run.folds:
                m = f.strategy
                out(
                    f"| {f.index} | {_iso(f.start_ms)} to {_iso(f.end_ms)} | {m.trades} | "
                    f"{_pct(m.net_return)} | {_pct(f.benchmark_return)} | {_pct(m.max_drawdown)} | "
                    f"{_num(m.profit_factor)} | {m.fees_total:.2f} | {m.funding_total:.2f} |"
                )
            out()

    out("## Pooled results")
    out()
    out(
        "| scenario | folds | trades | net PnL (VUSDT) | profit factor "
        "| profitable folds | worst DD |"
    )
    out("|---|---:|---:|---:|---:|---:|---:|")
    for name, runs in (
        ("base (VST funding, 5 bps)", base),
        ("slippage stress (10 bps)", slip),
        ("synthetic funding 0.01%/8h", fund),
    ):
        p = pool(runs)
        out(
            f"| {name} | {p.folds} | {len(p.trades)} | {p.net_pnl:.2f} | "
            f"{_num(p.profit_factor)} | {_pct(p.profitable_fraction)} | {_pct(p.worst_drawdown)} |"
        )
    out()

    checks = evaluate_acceptance(base, slip, fund)
    out("## Acceptance criteria (spec section 11)")
    out()
    out("| id | criterion | result | detail |")
    out("|---|---|---|---|")
    for c in checks:
        out(f"| {c.id} | {c.name} | {'PASS' if c.passed else 'FAIL'} | {c.detail} |")
    out()
    passed = all(c.passed for c in checks)
    out(f"**Overall: {'PASS' if passed else 'FAIL'}** ({sum(c.passed for c in checks)}/8)")
    if provisional:
        out()
        out(
            "Note: VST funding history is incomplete (coverage under 90%), so funding cost in the "
            "base scenario is understated. Criterion A8 uses synthetic funding for that reason, "
            "and a PASS on the base scenario alone is provisional."
        )

    if args.out:
        path = (ROOT / args.out).resolve()
        path.write_text("\n".join(lines) + "\n", encoding="utf-8")
        print(f"\nwritten: {path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
