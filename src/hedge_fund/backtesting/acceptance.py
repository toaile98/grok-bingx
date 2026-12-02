"""Acceptance checks for a strategy spec (Trend Rider spec section 11, criteria A1-A8).

The thresholds are fixed in the spec before results are seen. This module only evaluates them;
it never tunes anything. Pooling is over every fold of every symbol that was run.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from decimal import Decimal

from hedge_fund.backtesting.models import Trade
from hedge_fund.backtesting.walk_forward import FoldResult, WalkForwardSummary


@dataclass(frozen=True)
class AcceptanceCriteria:
    min_trades: int = 30
    min_profit_factor: Decimal = Decimal("1.3")
    min_profitable_fold_fraction: Decimal = Decimal("0.5")
    max_fold_drawdown: Decimal = Decimal("0.08")


@dataclass(frozen=True)
class Check:
    id: str
    name: str
    passed: bool
    detail: str


@dataclass(frozen=True)
class Pooled:
    folds: int
    trades: tuple[Trade, ...]
    net_pnl: Decimal
    profit_factor: Decimal | None  # None when there are no losing trades
    profitable_fraction: Decimal
    worst_drawdown: Decimal


def _folds(summaries: Sequence[WalkForwardSummary]) -> list[FoldResult]:
    return [fold for summary in summaries for fold in summary.folds]


def pool(summaries: Sequence[WalkForwardSummary]) -> Pooled:
    folds = _folds(summaries)
    trades = tuple(t for f in folds for t in f.trades)
    gross_profit = sum((t.net_pnl for t in trades if t.net_pnl > 0), Decimal(0))
    gross_loss = -sum((t.net_pnl for t in trades if t.net_pnl < 0), Decimal(0))
    profitable = sum(1 for f in folds if f.strategy.net_pnl > 0)
    return Pooled(
        folds=len(folds),
        trades=trades,
        net_pnl=sum((f.strategy.net_pnl for f in folds), Decimal(0)),
        profit_factor=None if gross_loss == 0 else gross_profit / gross_loss,
        profitable_fraction=Decimal(profitable) / Decimal(len(folds)) if folds else Decimal(0),
        worst_drawdown=max((f.strategy.max_drawdown for f in folds), default=Decimal(0)),
    )


def evaluate_acceptance(
    base: Sequence[WalkForwardSummary],
    slippage_stress: Sequence[WalkForwardSummary],
    funding_stress: Sequence[WalkForwardSummary],
    criteria: AcceptanceCriteria | None = None,
) -> list[Check]:
    c = criteria or AcceptanceCriteria()
    b = pool(base)
    checks: list[Check] = []

    checks.append(
        Check(
            "A1",
            f"total trades >= {c.min_trades}",
            len(b.trades) >= c.min_trades,
            f"{len(b.trades)} trades",
        )
    )
    checks.append(
        Check("A2", "pooled net PnL > 0", b.net_pnl > 0, f"net PnL {b.net_pnl:.2f} VUSDT")
    )
    if b.profit_factor is None:
        pf_ok = b.net_pnl > 0 and len(b.trades) > 0
        pf_text = "no losing trades" if b.trades else "no trades"
    else:
        pf_ok = b.profit_factor >= c.min_profit_factor
        pf_text = f"profit factor {b.profit_factor:.2f}"
    checks.append(Check("A3", f"profit factor >= {c.min_profit_factor}", pf_ok, pf_text))
    checks.append(
        Check(
            "A4",
            f"profitable folds >= {c.min_profitable_fold_fraction:.0%}",
            b.profitable_fraction >= c.min_profitable_fold_fraction,
            f"{b.profitable_fraction:.0%} of {b.folds} folds",
        )
    )
    checks.append(
        Check(
            "A5",
            f"worst fold drawdown <= {c.max_fold_drawdown:.0%}",
            b.worst_drawdown <= c.max_fold_drawdown,
            f"worst {b.worst_drawdown:.2%}",
        )
    )
    if b.trades:
        best = max(t.net_pnl for t in b.trades)
        without_best = b.net_pnl - best
        checks.append(
            Check(
                "A6",
                "net PnL without best trade > 0",
                without_best > 0,
                f"{without_best:.2f} VUSDT (best trade {best:.2f})",
            )
        )
    else:
        checks.append(Check("A6", "net PnL without best trade > 0", False, "no trades"))

    slip = pool(slippage_stress)
    checks.append(
        Check(
            "A7",
            "stress: slippage 10 bps, net PnL > 0",
            slip.net_pnl > 0,
            f"net PnL {slip.net_pnl:.2f} VUSDT",
        )
    )
    fund = pool(funding_stress)
    checks.append(
        Check(
            "A8",
            "stress: synthetic funding 0.01%/8h, net PnL > 0",
            fund.net_pnl > 0,
            f"net PnL {fund.net_pnl:.2f} VUSDT",
        )
    )
    return checks
