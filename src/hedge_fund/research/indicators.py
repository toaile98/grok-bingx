"""Causal indicators. Each value at index ``i`` uses only data up to and including ``i``."""

from __future__ import annotations

from collections.abc import Sequence
from decimal import Decimal


def sma(values: Sequence[Decimal], period: int) -> list[Decimal | None]:
    """Simple moving average. ``None`` until ``period`` values are available."""
    if period < 1:
        raise ValueError("period must be >= 1")
    out: list[Decimal | None] = []
    window_sum = Decimal(0)
    for i, value in enumerate(values):
        window_sum += value
        if i >= period:
            window_sum -= values[i - period]
        out.append(window_sum / period if i >= period - 1 else None)
    return out


def true_range(high: Decimal, low: Decimal, prev_close: Decimal | None) -> Decimal:
    if prev_close is None:
        return high - low
    return max(high - low, abs(high - prev_close), abs(low - prev_close))


def atr(
    highs: Sequence[Decimal], lows: Sequence[Decimal], closes: Sequence[Decimal], period: int
) -> list[Decimal | None]:
    """Average true range using a simple mean of true ranges (not Wilder smoothing)."""
    if not (len(highs) == len(lows) == len(closes)):
        raise ValueError("highs, lows and closes must have equal length")
    trs: list[Decimal] = []
    for i in range(len(closes)):
        prev = closes[i - 1] if i > 0 else None
        trs.append(true_range(highs[i], lows[i], prev))
    return sma(trs, period)
