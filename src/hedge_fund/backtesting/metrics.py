"""Performance metrics from a backtest result (plan section 12).

Money stays ``Decimal``. Ratios that need square roots or standard deviations (Sharpe, Sortino)
use ``float`` and are reported as diagnostics, never used for accounting.
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from decimal import Decimal

from hedge_fund.backtesting.models import BacktestResult

MS_PER_YEAR = 365 * 24 * 3600 * 1000


@dataclass(frozen=True)
class Metrics:
    bars: int
    trades: int
    net_pnl: Decimal
    net_return: Decimal
    fees_total: Decimal
    funding_total: Decimal
    win_rate: Decimal | None
    profit_factor: Decimal | None
    expectancy: Decimal | None
    avg_win: Decimal | None
    avg_loss: Decimal | None
    max_drawdown: Decimal  # fraction of the high-water mark, >= 0
    max_drawdown_abs: Decimal
    recovery_factor: Decimal | None
    sharpe: float | None
    sortino: float | None
    exposure: Decimal  # fraction of evaluated bars with a position open
    turnover: Decimal  # traded notional / initial equity
    rejected_entries: int


def _max_drawdown(curve: list[Decimal]) -> tuple[Decimal, Decimal]:
    peak = curve[0] if curve else Decimal(0)
    worst_frac = Decimal(0)
    worst_abs = Decimal(0)
    for value in curve:
        if value > peak:
            peak = value
        if peak > 0:
            frac = (peak - value) / peak
            if frac > worst_frac:
                worst_frac = frac
                worst_abs = peak - value
    return worst_frac, worst_abs


def _ratio(returns: list[float], downside_only: bool, periods_per_year: float) -> float | None:
    if len(returns) < 2:
        return None
    if downside_only:
        sq = [min(r, 0.0) ** 2 for r in returns]
        denom = math.sqrt(sum(sq) / len(returns))
        mean = sum(returns) / len(returns)
    else:
        mean = sum(returns) / len(returns)
        var = sum((r - mean) ** 2 for r in returns) / (len(returns) - 1)
        denom = math.sqrt(var)
    if denom == 0:
        return None
    return mean / denom * math.sqrt(periods_per_year)


def compute_metrics(result: BacktestResult) -> Metrics:
    initial = result.config.initial_equity
    curve = [p.equity for p in result.equity_curve]
    trades = result.trades
    wins = [t.net_pnl for t in trades if t.net_pnl > 0]
    losses = [t.net_pnl for t in trades if t.net_pnl < 0]
    gross_profit = sum(wins, Decimal(0))
    gross_loss = -sum(losses, Decimal(0))

    net_pnl = result.final_equity - initial
    max_dd, max_dd_abs = _max_drawdown(curve)
    recovery = None if max_dd_abs == 0 else net_pnl / max_dd_abs

    returns: list[float] = []
    for prev, cur in zip(curve, curve[1:], strict=False):
        if prev > 0:
            returns.append(float((cur - prev) / prev))
    periods_per_year = MS_PER_YEAR / result.config.interval_ms

    bars = result.bars_evaluated
    return Metrics(
        bars=bars,
        trades=len(trades),
        net_pnl=net_pnl,
        net_return=net_pnl / initial,
        fees_total=result.fees_total,
        funding_total=result.funding_total,
        win_rate=None if not trades else Decimal(len(wins)) / Decimal(len(trades)),
        profit_factor=None if gross_loss == 0 else gross_profit / gross_loss,
        expectancy=None
        if not trades
        else sum((t.net_pnl for t in trades), Decimal(0)) / len(trades),
        avg_win=None if not wins else gross_profit / len(wins),
        avg_loss=None if not losses else -gross_loss / len(losses),
        max_drawdown=max_dd,
        max_drawdown_abs=max_dd_abs,
        recovery_factor=recovery,
        sharpe=_ratio(returns, downside_only=False, periods_per_year=periods_per_year),
        sortino=_ratio(returns, downside_only=True, periods_per_year=periods_per_year),
        exposure=Decimal(0) if bars == 0 else Decimal(result.bars_in_position) / Decimal(bars),
        turnover=result.traded_notional / initial,
        rejected_entries=len(result.rejected_entries),
    )
