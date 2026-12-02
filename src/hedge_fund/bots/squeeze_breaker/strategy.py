"""Squeeze Breaker: breakout after a volatility squeeze.

Spec: docs/strategies/squeeze_breaker.md v0.1.0, APPROVED 2026-12-02.

The parameters are the values frozen by the spec. The bot emits direction and stop only; quantity
and approval belong to the sizing and Risk Engine layers. It has no moving-average trend filter and
no channel, so it stays distinct from Trend Rider (spec section 1).

Implementation choice (made before the run, recorded in the spec): the 10th percentile uses the
nearest-rank rule. Over the 120 widths it is the 12th smallest value, and a width at or below it
counts as squeezed.

State: it remembers when the last exit happened (for the cooldown). Call it once per closed bar, in
order, on a fresh instance per independent run.
"""

from __future__ import annotations

import math
from collections.abc import Sequence
from dataclasses import dataclass
from decimal import Decimal

from hedge_fund.backtesting.models import Intent, OpenPosition
from hedge_fund.exchange.bingx_rest import Candle

HOUR_MS = 3_600_000


@dataclass(frozen=True)
class SqueezeBreakerParams:
    """Defaults are the values in the spec. Validated so a typo cannot silently change them."""

    bb_period: int = 20
    bb_std: Decimal = Decimal(2)
    width_lookback: int = 120
    squeeze_pctl: Decimal = Decimal("0.10")
    squeeze_window: int = 10
    atr_period: int = 14
    stop_atr_mult: Decimal = Decimal(2)
    max_hold_bars: int = 36
    cooldown_bars: int = 6
    max_stop_distance: Decimal = Decimal("0.05")
    min_history: int = 300
    interval_ms: int = HOUR_MS

    def __post_init__(self) -> None:
        for name in (
            "bb_period",
            "width_lookback",
            "squeeze_window",
            "atr_period",
            "max_hold_bars",
            "min_history",
            "interval_ms",
        ):
            if getattr(self, name) < 1:
                raise ValueError(f"{name} must be >= 1")
        if self.cooldown_bars < 0:
            raise ValueError("cooldown_bars must be >= 0")
        if not Decimal(0) < self.squeeze_pctl < Decimal(1):
            raise ValueError("squeeze_pctl must be in (0, 1)")
        if self.bb_std <= 0 or self.stop_atr_mult <= 0:
            raise ValueError("bb_std and stop_atr_mult must be positive")
        if not Decimal(0) < self.max_stop_distance < Decimal(1):
            raise ValueError("max_stop_distance must be in (0, 1)")
        if self.min_history < self.width_lookback + self.bb_period + self.squeeze_window:
            raise ValueError("min_history is too short for the lookbacks")


@dataclass(frozen=True)
class _Band:
    mid: Decimal
    upper: Decimal
    lower: Decimal
    width: Decimal


def _mean(values: Sequence[Decimal]) -> Decimal:
    return sum(values, Decimal(0)) / len(values)


def _band_at(history: Sequence[Candle], end: int, p: SqueezeBreakerParams) -> _Band:
    """Bollinger band of bars ``end-bb_period+1 .. end``; width = (upper - lower) / mid."""
    closes = [c.close for c in history[end - p.bb_period + 1 : end + 1]]
    mid = _mean(closes)
    variance = sum(((x - mid) ** 2 for x in closes), Decimal(0)) / len(closes)
    sd = variance.sqrt()
    upper = mid + p.bb_std * sd
    lower = mid - p.bb_std * sd
    width = (upper - lower) / mid if mid > 0 else Decimal(0)
    return _Band(mid=mid, upper=upper, lower=lower, width=width)


def _atr_at(history: Sequence[Candle], end: int, period: int) -> Decimal:
    trs: list[Decimal] = []
    for k in range(end - period + 1, end + 1):
        cur, prev = history[k], history[k - 1]
        trs.append(max(cur.high - cur.low, abs(cur.high - prev.close), abs(cur.low - prev.close)))
    return _mean(trs)


class SqueezeBreaker:
    """Enters on the first close outside a Bollinger band that widens, shortly after a squeeze."""

    def __init__(self, params: SqueezeBreakerParams | None = None) -> None:
        self.params = params or SqueezeBreakerParams()
        self.name = "squeeze_breaker_v0.1.0"
        self._was_in_position = False
        self._last_exit_seen_ms: int | None = None

    def on_bar(self, history: Sequence[Candle], position: OpenPosition | None) -> Intent | None:
        p = self.params
        now_ms = history[-1].open_time_ms

        if self._was_in_position and position is None:
            self._last_exit_seen_ms = now_ms
        self._was_in_position = position is not None

        if len(history) < p.min_history:
            return None

        n = len(history) - 1
        if position is not None:
            return self._maybe_exit(history, position, _band_at(history, n, p))
        return self._maybe_enter(history, now_ms)

    def _maybe_exit(
        self, history: Sequence[Candle], position: OpenPosition, band: _Band
    ) -> Intent | None:
        p = self.params
        bars_held = (history[-1].open_time_ms - position.entry_time_ms) // p.interval_ms + 1
        close = history[-1].close
        back_to_mid = close < band.mid if position.side == "LONG" else close > band.mid
        if back_to_mid or bars_held >= p.max_hold_bars:
            return Intent("exit")
        return None

    def _squeezed(self, history: Sequence[Candle], j: int, widths: dict[int, Decimal]) -> bool:
        """Squeeze flag at bar j: width[j] at or below the nearest-rank 10th percentile."""
        p = self.params
        window = sorted(widths[k] for k in range(j - p.width_lookback + 1, j + 1))
        rank = math.ceil(p.squeeze_pctl * p.width_lookback)  # nearest rank, 1-based
        # Also strictly below the window median: with flat volatility every width ties at the
        # 10th percentile, and a tie is not a compression (implementation choice, see the spec).
        return widths[j] <= window[rank - 1] and widths[j] < window[len(window) // 2]

    def _maybe_enter(self, history: Sequence[Candle], now_ms: int) -> Intent | None:
        p = self.params
        if (
            self._last_exit_seen_ms is not None
            and now_ms - self._last_exit_seen_ms < p.cooldown_bars * p.interval_ms
        ):
            return None

        n = len(history) - 1
        # Widths needed: every bar that a squeeze check can look at (armed window + its lookback).
        first = n - p.squeeze_window - p.width_lookback + 1
        widths = {
            k: _band_at(history, k, p).width for k in range(max(first, p.bb_period - 1), n + 1)
        }
        armed = any(self._squeezed(history, j, widths) for j in range(n - p.squeeze_window, n))
        if not armed:
            return None

        now = _band_at(history, n, p)
        prev = _band_at(history, n - 1, p)
        close = history[-1].close
        prev_close = history[n - 1].close
        if now.width <= prev.width:  # bands must be widening
            return None

        if close > now.upper and prev_close <= prev.upper:
            side = "LONG"
        elif close < now.lower and prev_close >= prev.lower:
            side = "SHORT"
        else:
            return None

        atr = _atr_at(history, n, p.atr_period)
        if atr <= 0:
            return None
        distance = p.stop_atr_mult * atr
        if distance / close > p.max_stop_distance:
            return None
        if side == "LONG":
            return Intent("enter_long", stop_price=close - distance)
        return Intent("enter_short", stop_price=close + distance)
