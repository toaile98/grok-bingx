"""Single-shot evaluation of Dip Buyer against the approved acceptance criteria.

Settings are fixed by docs/strategies/dip_buyer.md (sections 10 and 11, approved 2026-12-02). This
script has NO parameter options on purpose: the bot runs with its default parameters. Run it once,
record the outcome (pass or fail) in docs/strategies/dip_buyer_results.md, and do not tune after.

A9 (overlap with Trend Rider) is measured here, as the spec describes: the share of Dip Buyer
entries that fall in the same 4h bar in which Trend Rider also enters, on the same symbol. The
strict version (the same entry timestamp) is reported as information only.

Example (WSL venv, repo root, after download_market_data.py at 1h and 4h for both symbols):
    python scripts/run_dip_buyer_eval.py --out docs/strategies/dip_buyer_results.md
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
    Trade,
)
from hedge_fund.backtesting.walk_forward import WalkForwardSummary, walk_forward  # noqa: E402
from hedge_fund.bots.dip_buyer import DipBuyer  # noqa: E402
from hedge_fund.bots.trend_rider import TrendRider  # noqa: E402
from hedge_fund.database.connection import create_db_engine, create_session_factory  # noqa: E402
from hedge_fund.exchange.bingx_rest import BingXVSTClient, Candle  # noqa: E402
from hedge_fund.market_data.repository import CandleRepository  # noqa: E402

SYMBOLS = ("BTC-USDT", "ETH-USDT")
INTERVAL = "1h"
INTERVAL_MS = 3_600_000
HTF_MS = 4 * INTERVAL_MS
TR_INTERVAL = "4h"
TR_INTERVAL_MS = HTF_MS
FUNDING_INTERVAL_MS = 8 * INTERVAL_MS
FOLDS = 6
WARMUP = 800
TR_WARMUP = 250
EQUITY = Decimal(2000)
RISK = Decimal("0.01")
SLIPPAGE_BASE = Decimal("0.0005")
SLIPPAGE_STRESS = Decimal("0.001")
SYNTHETIC_FUNDING_RATE = Decimal("0.0001")
MAX_OVERLAP = Decimal("0.5")


def _pct(value: Decimal | None) -> str:
    return "n/a" if value is None else f"{float(value) * 100:.2f}%"


def _num(value: Decimal | float | None, digits: int = 2) -> str:
    return "n/a" if value is None else f"{float(value):.{digits}f}"


def _iso(ms: int) -> str:
    return datetime.fromtimestamp(ms / 1000, tz=UTC).strftime("%Y-%m-%d")


def synthetic_funding(candles: list[Candle]) -> list[FundingEvent]:
    """A constant 0.01% rate every 8h (00:00, 08:00, 16:00 UTC); mark price = candle open."""
    return [
        FundingEvent(c.open_time_ms, SYNTHETIC_FUNDING_RATE, c.open)
        for c in candles
        if c.open_time_ms % FUNDING_INTERVAL_MS == 0
    ]


def run_dip(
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
        lambda: DipBuyer(),
        config,
        rules,
        folds=FOLDS,
        warmup_bars=WARMUP,
        funding=funding,
    )


def trend_rider_entries(candles_4h: list[Candle], rules: InstrumentRules) -> list[int]:
    """Entry execution times of Trend Rider on its own 4h settings (same method as its spec)."""
    config = BacktestConfig(
        initial_equity=EQUITY,
        risk_per_trade=RISK,
        slippage_rate=SLIPPAGE_BASE,
        interval_ms=TR_INTERVAL_MS,
    )
    run = walk_forward(
        candles_4h,
        lambda: TrendRider(),
        config,
        rules,
        folds=FOLDS,
        warmup_bars=TR_WARMUP,
    )
    return [t.entry_time_ms for f in run.folds for t in f.trades]


def trades_of(run: WalkForwardSummary) -> list[Trade]:
    return [t for f in run.folds for t in f.trades]


def overlap(dip_trades: list[Trade], tr_entries: list[int], *, strict: bool) -> tuple[int, int]:
    """(Dip Buyer entries that overlap Trend Rider, all Dip Buyer entries)."""
    if strict:
        keys = set(tr_entries)
        hits = sum(1 for t in dip_trades if t.entry_time_ms in keys)
    else:
        keys = {e // HTF_MS for e in tr_entries}
        hits = sum(1 for t in dip_trades if t.entry_time_ms // HTF_MS in keys)
    return hits, len(dip_trades)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Single-shot Dip Buyer evaluation.")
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
    data_4h = {s: list(repo.load(s, TR_INTERVAL)) for s in SYMBOLS}
    engine.dispose()
    for s, c in data.items():
        if len(c) < WARMUP + FOLDS:
            print(f"not enough {INTERVAL} candles for {s}: {len(c)}", file=sys.stderr)
            return 2

    lines: list[str] = []

    def out(text: str = "") -> None:
        lines.append(text)
        print(text)

    out("# Dip Buyer v0.1.0: evaluation results")
    out()
    out(f"Run at {datetime.now(UTC).strftime('%Y-%m-%d %H:%M UTC')} on stored VST candles.")
    out(
        f"Settings (approved, pre-registered): {FOLDS} folds, {WARMUP} warm-up bars, "
        f"equity {EQUITY} VUSDT per fold, risk {RISK:.0%}, "
        f"slippage {SLIPPAGE_BASE} base / {SLIPPAGE_STRESS} stress."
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
                f"## {symbol}: {len(candles)} bars, {_iso(first)} to {_iso(last)}; "
                f"VST funding events {len(vst_funding)} of ~{expected} ({coverage:.0%})"
            )
            out()
            base_run = run_dip(candles, rules, vst_funding, SLIPPAGE_BASE)
            slip_run = run_dip(candles, rules, vst_funding, SLIPPAGE_STRESS)
            fund_run = run_dip(candles, rules, synthetic_funding(candles), SLIPPAGE_BASE)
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

    # A9: overlap with Trend Rider entries on the same symbol (4h bar definition, strict shown too)
    dip_trades: list[Trade] = []
    hits_total = 0
    per_symbol: list[str] = []
    for symbol, run in zip(SYMBOLS, base, strict=True):
        dip_t = trades_of(run)
        tr_e = trend_rider_entries(data_4h[symbol], rules_by[symbol])  # same symbol only
        hits, total = overlap(dip_t, tr_e, strict=False)
        strict_hits, _ = overlap(dip_t, tr_e, strict=True)
        dip_trades.extend(dip_t)
        hits_total += hits
        per_symbol.append(
            f"{symbol}: {hits}/{total} in the same 4h bar; {strict_hits}/{total} at the same "
            f"timestamp (information only)"
        )
    a9_share = Decimal(hits_total) / Decimal(len(dip_trades)) if dip_trades else Decimal(1)

    checks = evaluate_acceptance(base, slip, fund)
    a9_pass = a9_share <= MAX_OVERLAP and bool(dip_trades)
    out("## Acceptance criteria (spec section 11)")
    out()
    out("| id | criterion | result | detail |")
    out("|---|---|---|---|")
    for c in checks:
        out(f"| {c.id} | {c.name} | {'PASS' if c.passed else 'FAIL'} | {c.detail} |")
    out(
        f"| A9 | overlap with Trend Rider entries at most 50% | "
        f"{'PASS' if a9_pass else 'FAIL'} | {_pct(a9_share)} of {len(dip_trades)} entries "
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
