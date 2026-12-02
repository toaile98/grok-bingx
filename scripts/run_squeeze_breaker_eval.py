"""Single-shot evaluation of Squeeze Breaker against the approved acceptance criteria.

Settings are fixed by docs/strategies/squeeze_breaker.md (sections 10 and 11, approved 2026-12-02).
This script has NO parameter options: the bot runs with its default parameters. Run it once, record
the outcome in docs/strategies/squeeze_breaker_results.md, and do not tune after.

Measurement helpers (costs, synthetic funding, Trend Rider overlap) are shared with the Dip Buyer
evaluation, so both are measured the same way. A9 uses the 4h-bar overlap definition; the strict
same-timestamp count is reported as information only.

Example (WSL venv, repo root):
    python scripts/run_squeeze_breaker_eval.py --out docs/strategies/squeeze_breaker_results.md
"""

from __future__ import annotations

import argparse
import sys
from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(SCRIPTS))

import run_dip_buyer_eval as shared  # noqa: E402

from hedge_fund.backtesting.acceptance import evaluate_acceptance, pool  # noqa: E402
from hedge_fund.backtesting.models import (  # noqa: E402
    BacktestConfig,
    FundingEvent,
    InstrumentRules,
    Trade,
)
from hedge_fund.backtesting.walk_forward import WalkForwardSummary, walk_forward  # noqa: E402
from hedge_fund.bots.squeeze_breaker import SqueezeBreaker  # noqa: E402
from hedge_fund.database.connection import create_db_engine, create_session_factory  # noqa: E402
from hedge_fund.exchange.bingx_rest import BingXVSTClient, Candle  # noqa: E402
from hedge_fund.market_data.repository import CandleRepository  # noqa: E402

SYMBOLS = shared.SYMBOLS
INTERVAL = "1h"
INTERVAL_MS = shared.INTERVAL_MS
FOLDS = shared.FOLDS
WARMUP = 300
EQUITY = shared.EQUITY
RISK = shared.RISK
SLIPPAGE_BASE = shared.SLIPPAGE_BASE
SLIPPAGE_STRESS = shared.SLIPPAGE_STRESS
FUNDING_INTERVAL_MS = shared.FUNDING_INTERVAL_MS
MAX_OVERLAP = Decimal("0.30")  # spec A9 for Squeeze Breaker


def run_squeeze(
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
        lambda: SqueezeBreaker(),
        config,
        rules,
        folds=FOLDS,
        warmup_bars=WARMUP,
        funding=funding,
    )


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Single-shot Squeeze Breaker evaluation.")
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
    data_4h = {s: list(repo.load(s, shared.TR_INTERVAL)) for s in SYMBOLS}
    engine.dispose()
    for s, c in data.items():
        if len(c) < WARMUP + FOLDS:
            print(f"not enough {INTERVAL} candles for {s}: {len(c)}", file=sys.stderr)
            return 2

    lines: list[str] = []

    def out(text: str = "") -> None:
        lines.append(text)
        print(text)

    out("# Squeeze Breaker v0.1.0: evaluation results")
    out()
    out(f"Run at {datetime.now(UTC).strftime('%Y-%m-%d %H:%M UTC')} on stored VST candles.")
    out(
        f"Settings (approved, pre-registered): {FOLDS} folds, {WARMUP} warm-up bars, "
        f"equity {EQUITY} VUSDT per fold, risk {RISK:.0%}, "
        f"slippage {SLIPPAGE_BASE} base / {SLIPPAGE_STRESS} stress."
    )
    out(
        "Data note: the same stored 1h VST series as the Dip Buyer run, so this is a second "
        "test on that data, not fresh data."
    )
    out()

    base: list[WalkForwardSummary] = []
    slip: list[WalkForwardSummary] = []
    fund: list[WalkForwardSummary] = []
    provisional = False
    rules_by: dict[str, InstrumentRules] = {}
    with BingXVSTClient() as client:
        for symbol in SYMBOLS:
            candles = data[symbol]
            first = candles[0].open_time_ms
            last = candles[-1].open_time_ms + INTERVAL_MS
            rules = InstrumentRules.from_contract(client.contract(symbol))
            rules_by[symbol] = rules
            rates = client.funding_history(symbol, first, last)
            vst_funding = [
                FundingEvent(r.funding_time_ms, r.funding_rate, r.mark_price) for r in rates
            ]
            expected = (last - first) // FUNDING_INTERVAL_MS
            coverage = len(vst_funding) / expected if expected else 0.0
            if coverage < 0.9:
                provisional = True
            out(
                f"## {symbol}: {len(candles)} bars, {shared._iso(first)} to {shared._iso(last)}; "
                f"VST funding events {len(vst_funding)} of ~{expected} ({coverage:.0%})"
            )
            out()
            base_run = run_squeeze(candles, rules, vst_funding, SLIPPAGE_BASE)
            slip_run = run_squeeze(candles, rules, vst_funding, SLIPPAGE_STRESS)
            fund_run = run_squeeze(candles, rules, shared.synthetic_funding(candles), SLIPPAGE_BASE)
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
                    f"| {f.index} | {shared._iso(f.start_ms)} to {shared._iso(f.end_ms)} | "
                    f"{m.trades} | {shared._pct(m.net_return)} | "
                    f"{shared._pct(f.benchmark_return)} | {shared._pct(m.max_drawdown)} | "
                    f"{shared._num(m.profit_factor)} | {m.fees_total:.2f} | {m.funding_total:.2f} |"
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
            f"{shared._num(p.profit_factor)} | {shared._pct(p.profitable_fraction)} | "
            f"{shared._pct(p.worst_drawdown)} |"
        )
    out()

    tr_cache: dict[str, list[int]] = {}
    sq_trades: list[Trade] = []
    hits_total = 0
    per_symbol: list[str] = []
    for symbol, run in zip(SYMBOLS, base, strict=True):
        trades = shared.trades_of(run)
        if symbol not in tr_cache:
            tr_cache[symbol] = shared.trend_rider_entries(data_4h[symbol], rules_by[symbol])
        hits, total = shared.overlap(trades, tr_cache[symbol], strict=False)
        strict_hits, _ = shared.overlap(trades, tr_cache[symbol], strict=True)
        sq_trades.extend(trades)
        hits_total += hits
        per_symbol.append(
            f"{symbol}: {hits}/{total} in the same 4h bar; {strict_hits}/{total} at the same "
            f"timestamp (information only)"
        )
    a9_share = Decimal(hits_total) / Decimal(len(sq_trades)) if sq_trades else Decimal(1)
    a9_pass = a9_share <= MAX_OVERLAP and bool(sq_trades)

    checks = evaluate_acceptance(base, slip, fund)
    out("## Acceptance criteria (spec section 11)")
    out()
    out("| id | criterion | result | detail |")
    out("|---|---|---|---|")
    for c in checks:
        out(f"| {c.id} | {c.name} | {'PASS' if c.passed else 'FAIL'} | {c.detail} |")
    out(
        f"| A9 | overlap with Trend Rider entries at most 30% | "
        f"{'PASS' if a9_pass else 'FAIL'} | {shared._pct(a9_share)} of {len(sq_trades)} entries "
        f"({'; '.join(per_symbol)}) |"
    )
    out()
    all_pass = all(c.passed for c in checks) and a9_pass
    passed_count = sum(c.passed for c in checks) + int(a9_pass)
    out(f"**Overall: {'PASS' if all_pass else 'FAIL'}** ({passed_count}/9)")
    if provisional:
        out()
        out(
            "Note: VST funding history is incomplete (coverage under 90%), so funding cost in the "
            "base scenario is understated. A8 uses synthetic funding for that reason, and a PASS "
            "on the base scenario alone is provisional."
        )

    if args.out:
        path = (ROOT / args.out).resolve()
        path.write_text("\n".join(lines) + "\n", encoding="utf-8")
        print(f"\nwritten: {path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
