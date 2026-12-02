"""Trend Rider: breakout after trend confirmation (spec: docs/strategies/trend_rider.md v0.1.0).

The bot emits direction and a stop only. Quantity, leverage and approval belong to the sizing and
Risk Engine layers. All parameters are fixed by the spec; do not tune them on the evaluation
folds (a change is a new spec version).

State: it remembers when the last exit happened (for the cooldown). The strategy must therefore
be called once per closed bar, in order, on a fresh instance per independent run.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from decimal import Decimal

from hedge_fund.backtesting.models import Intent, OpenPosition
from hedge_fund.exchange.bingx_rest import Candle


@dataclass(frozen=True)
class TrendRiderParams:
    """Defaults are the values in the spec. Validated so a typo cannot silently change them."""

    entry_n: int = 55
    exit_n: int = 20
    trend_fast: int = 50
    trend_slow: int = 200
    slope_lookback: int = 20
    atr_period: int = 14
    stop_atr_mult: Decimal = Decimal(3)
    cooldown_bars: int = 6
    max_hold_bars: int = 180
    max_stop_distance: Decimal = Decimal("0.10")
    interval_ms: int = 14_400_000  # 4h

    def __post_init__(self) -> None:
        for name in (
            "entry_n",
            "exit_n",
            "trend_fast",
            "trend_slow",
            "slope_lookback",
            "atr_period",
            "max_hold_bars",
            "interval_ms",
        ):
            if getattr(self, name) < 1:
                raise ValueError(f"{name} must be >= 1")
        if self.cooldown_bars < 0:
            raise ValueError("cooldown_bars must be >= 0")
        if self.trend_fast >= self.trend_slow:
            raise ValueError("trend_fast must be shorter than trend_slow")
        if self.stop_atr_mult <= 0:
            raise ValueError("stop_atr_mult must be positive")
        if not Decimal(0) < self.max_stop_distance < Decimal(1):
            raise ValueError("max_stop_distance must be in (0, 1)")

    @property
    def min_history(self) -> int:
        """Closed bars needed before the strategy may act (spec section 9)."""
        return max(self.trend_slow + self.slope_lookback, self.entry_n + 1, self.atr_period + 1)


def _mean(values: Sequence[Decimal]) -> Decimal:
    return sum(values, Decimal(0)) / len(values)


def _atr(history: Sequence[Candle], period: int) -> Decimal:
    window = history[-(period + 1) :]
    trs = [
        max(cur.high - cur.low, abs(cur.high - prev.close), abs(cur.low - prev.close))
        for prev, cur in zip(window, window[1:], strict=False)
    ]
    return _mean(trs)


class TrendRider:
    """Donchian breakout with a moving-average trend filter and an ATR stop."""

    def __init__(self, params: TrendRiderParams | None = None) -> None:
        self.params = params or TrendRiderParams()
        self.name = "trend_rider_v0.1.0"
        self._was_in_position = False
        self._last_exit_seen_ms: int | None = None

    def on_bar(self, history: Sequence[Candle], position: OpenPosition | None) -> Intent | None:
        p = self.params
        now_ms = history[-1].open_time_ms

        # Cooldown bookkeeping runs on every bar, including warm-up and ignored ones.
        if self._was_in_position and position is None:
            self._last_exit_seen_ms = now_ms
        self._was_in_position = position is not None

        if len(history) < p.min_history:
            return None

        closes = [c.close for c in history[-(p.trend_slow + p.slope_lookback) :]]
        sma_fast = _mean(closes[-p.trend_fast :])
        sma_slow = _mean(closes[-p.trend_slow :])
        sma_slow_before = _mean(closes[-(p.trend_slow + p.slope_lookback) : -p.slope_lookback])
        close = history[-1].close

        if position is not None:
            return self._maybe_exit(history, position, close, sma_fast, sma_slow)
        return self._maybe_enter(history, close, sma_fast, sma_slow, sma_slow_before, now_ms)

    def _maybe_exit(
        self,
        history: Sequence[Candle],
        position: OpenPosition,
        close: Decimal,
        sma_fast: Decimal,
        sma_slow: Decimal,
    ) -> Intent | None:
        p = self.params
        prior = history[-(p.exit_n + 1) : -1]  # bars i-exit_n .. i-1, current bar excluded
        bars_held = (history[-1].open_time_ms - position.entry_time_ms) // p.interval_ms + 1
        if bars_held >= p.max_hold_bars:
            return Intent("exit")
        if position.side == "LONG":
            if close < min(c.low for c in prior) or sma_fast < sma_slow:
                return Intent("exit")
        elif close > max(c.high for c in prior) or sma_fast > sma_slow:
            return Intent("exit")
        return None

    def _maybe_enter(
        self,
        history: Sequence[Candle],
        close: Decimal,
        sma_fast: Decimal,
        sma_slow: Decimal,
        sma_slow_before: Decimal,
        now_ms: int,
    ) -> Intent | None:
        p = self.params
        if (
            self._last_exit_seen_ms is not None
            and now_ms - self._last_exit_seen_ms < p.cooldown_bars * p.interval_ms
        ):
            return None

        prior = history[-(p.entry_n + 1) : -1]  # bars i-entry_n .. i-1, current bar excluded
        trend_up = sma_fast > sma_slow and close > sma_slow and sma_slow > sma_slow_before
        trend_down = sma_fast < sma_slow and close < sma_slow and sma_slow < sma_slow_before
        long_signal = trend_up and close > max(c.high for c in prior)
        short_signal = trend_down and close < min(c.low for c in prior)
        if not (long_signal or short_signal):
            return None

        atr = _atr(history, p.atr_period)
        if atr <= 0:
            return None
        distance = p.stop_atr_mult * atr
        if distance / close > p.max_stop_distance:
            return None
        if long_signal:
            return Intent("enter_long", stop_price=close - distance)
        return Intent("enter_short", stop_price=close + distance)
