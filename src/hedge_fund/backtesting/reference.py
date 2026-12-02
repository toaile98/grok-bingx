"""Reference strategies used to exercise and benchmark the engine.

These are NOT trading bots. They have no tuned parameters and exist to test the engine and to give
baselines (plan 12: compare to simple benchmark strategies). Real strategies need a reviewed spec
in ``docs/strategies/`` first (plan section 5).
"""

from __future__ import annotations

from collections.abc import Sequence
from decimal import Decimal

from hedge_fund.backtesting.models import Intent, OpenPosition
from hedge_fund.exchange.bingx_rest import Candle


def _sma_last(values: Sequence[Decimal], period: int) -> Decimal:
    return sum(values[-period:], Decimal(0)) / period


def _atr_last(history: Sequence[Candle], period: int) -> Decimal:
    trs: list[Decimal] = []
    for i in range(len(history) - period, len(history)):
        c = history[i]
        prev_close = history[i - 1].close
        trs.append(max(c.high - c.low, abs(c.high - prev_close), abs(c.low - prev_close)))
    return sum(trs, Decimal(0)) / period


class SmaCrossReference:
    """Enter long on a fast-over-slow SMA cross up, short on a cross down.

    Exits on the opposite cross (no direct flip in the same bar). The initial stop is
    ``atr_mult`` ATRs from the close that triggered the entry. Only closed bars are used.
    """

    def __init__(
        self,
        fast: int = 10,
        slow: int = 30,
        atr_period: int = 14,
        atr_mult: Decimal = Decimal(2),
    ) -> None:
        if fast >= slow:
            raise ValueError("fast must be shorter than slow")
        self.name = f"sma_cross_{fast}_{slow}_atr{atr_period}x{atr_mult}"
        self._fast = fast
        self._slow = slow
        self._atr_period = atr_period
        self._atr_mult = atr_mult

    def on_bar(self, history: Sequence[Candle], position: OpenPosition | None) -> Intent | None:
        if len(history) < max(self._slow, self._atr_period) + 1:
            return None
        tail = history[-(self._slow + 1) :]  # only the window that matters: O(1) per bar
        closes = [c.close for c in tail]
        fast_now, slow_now = _sma_last(closes, self._fast), _sma_last(closes, self._slow)
        fast_prev = _sma_last(closes[:-1], self._fast)
        slow_prev = _sma_last(closes[:-1], self._slow)
        crossed_up = fast_prev <= slow_prev and fast_now > slow_now
        crossed_down = fast_prev >= slow_prev and fast_now < slow_now

        if position is not None:
            if (position.side == "LONG" and crossed_down) or (
                position.side == "SHORT" and crossed_up
            ):
                return Intent("exit")
            return None

        if not (crossed_up or crossed_down):
            return None
        atr_now = _atr_last(history, self._atr_period)
        if atr_now <= 0:
            return None
        ref = history[-1].close
        if crossed_up:
            return Intent("enter_long", stop_price=ref - self._atr_mult * atr_now)
        return Intent("enter_short", stop_price=ref + self._atr_mult * atr_now)
