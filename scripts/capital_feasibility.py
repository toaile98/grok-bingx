"""Diagnostic: would a small per-bot capital still produce tradable orders under tight risk?

For each bot and symbol it replays the UNCHANGED bot on the stored candles at three account
settings and counts how many entry signals the position sizing accepts or rejects (minimum lot,
minimum notional, leverage cap). It is not an evaluation: it does not look at profit, it changes no
parameter, and it does not touch the frozen acceptance results.

Reads data/market.db (read-only) and one public contract endpoint per symbol on the VST host.
Places no order.

Usage (WSL venv, repo root):
    python scripts/capital_feasibility.py --out docs/evidence/capital_feasibility.md
"""

from __future__ import annotations

import argparse
import sys
from collections import Counter
from decimal import Decimal
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from hedge_fund.backtesting.engine import run_backtest  # noqa: E402
from hedge_fund.backtesting.models import BacktestConfig, InstrumentRules  # noqa: E402
from hedge_fund.bots.dip_buyer import DipBuyer  # noqa: E402
from hedge_fund.bots.squeeze_breaker import SqueezeBreaker  # noqa: E402
from hedge_fund.bots.trend_rider import TrendRider  # noqa: E402
from hedge_fund.database.connection import create_db_engine, create_session_factory  # noqa: E402
from hedge_fund.exchange.bingx_rest import BingXVSTClient  # noqa: E402
from hedge_fund.market_data.repository import CandleRepository  # noqa: E402

SYMBOLS = ("BTC-USDT", "ETH-USDT")
INTERVAL_MS = {"1h": 3_600_000, "4h": 14_400_000}
BOTS: dict[str, tuple[type, str, int]] = {
    "trend_rider": (TrendRider, "4h", 250),
    "dip_buyer": (DipBuyer, "1h", 800),
    "squeeze_breaker": (SqueezeBreaker, "1h", 300),
}
SCENARIOS: tuple[tuple[str, Decimal, Decimal, Decimal], ...] = (
    ("as backtested: 2000, 1%, 10x", Decimal(2000), Decimal("0.01"), Decimal(10)),
    ("current config, 2000 per bot: 0.5%, 2x", Decimal(2000), Decimal("0.005"), Decimal(2)),
    ("spec capital, 20 per bot: 0.5%, 2x", Decimal(20), Decimal("0.005"), Decimal(2)),
)
SLIPPAGE = Decimal("0.0005")


def short_reason(reason: str) -> str:
    # The notional message also contains "below minimum", so it must be checked first.
    if reason.startswith("notional"):
        return "below minimum notional"
    if reason.startswith("quantity") and "below minimum" in reason:
        return "below minimum lot"
    for key in ("leverage", "max-loss", "position already open"):
        if key in reason:
            return key
    return reason[:40]


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--db", default="data/market.db")
    parser.add_argument("--out", default=None)
    args = parser.parse_args()
    db = (ROOT / args.db).resolve()
    if not db.exists():
        print(f"no database at {db}", file=sys.stderr)
        return 2
    engine = create_db_engine(f"sqlite:///{db.as_posix()}")
    repo = CandleRepository(create_session_factory(engine))

    lines = [
        "# Capital feasibility check (diagnostic, not an evaluation)",
        "",
        "Unchanged bots replayed on the stored candles; counts of entry signals that the position",
        "sizing accepts or rejects. No profit figure is used and no parameter was changed.",
        "",
        "| bot | symbol | setting | entry signals | accepted | rejected | main rejection reasons |",
        "|---|---|---|---|---|---|---|",
    ]
    with BingXVSTClient() as client:
        rules_by = {s: InstrumentRules.from_contract(client.contract(s)) for s in SYMBOLS}
    for bot_id, (cls, interval, warmup) in BOTS.items():
        for symbol in SYMBOLS:
            candles = list(repo.load(symbol, interval))
            if len(candles) <= warmup:
                continue
            for label, equity, risk, leverage in SCENARIOS:
                config = BacktestConfig(
                    initial_equity=equity,
                    risk_per_trade=risk,
                    max_leverage=leverage,
                    slippage_rate=SLIPPAGE,
                    interval_ms=INTERVAL_MS[interval],
                )
                result = run_backtest(
                    candles,
                    cls(),
                    config,
                    rules_by[symbol],
                    evaluate_from_index=warmup,
                    symbol=symbol,
                    interval=interval,
                )
                accepted = len(result.trades)
                reasons = Counter(
                    short_reason(r.reason)
                    for r in result.rejected_entries
                    if r.reason != "position already open"
                )
                rejected = sum(reasons.values())
                text = ", ".join(f"{k} x{v}" for k, v in reasons.most_common(3)) or "-"
                lines.append(
                    f"| {bot_id} | {symbol} | {label} | {accepted + rejected} | {accepted} "
                    f"| {rejected} | {text} |"
                )
    engine.dispose()
    output = "\n".join(lines) + "\n"
    print(output)
    if args.out:
        Path(args.out).write_text(output, encoding="utf-8")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
