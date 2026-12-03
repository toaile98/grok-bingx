"""Funding Hunter: trade against crowded funding (spec: docs/strategies/funding_hunter.md).

Version 0.1.0 as written in the spec, perp-only (blocker B1 resolved by the owner on 2026-12-03:
the directional version is what runs). The parameters below are the spec's fixed values. This bot
has NOT been backtested (blocker B2: VST funding history is incomplete), so it is unvalidated.

The bot emits direction and stop only. Funding settlements are given with ``set_funding``; at bar
``i`` only settlements at or before the bar's close are used, and the entry needs the last three
settlements to be present, eight hours apart, and fresh. Anything missing means no entry.

State: remembers when the last exit happened (cooldown). Call once per closed bar, in order, on a
fresh instance per independent run.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from decimal import Decimal

from hedge_fund.backtesting.models import Intent, OpenPosition
from hedge_fund.exchange.bingx_rest import Candle

HOUR_MS = 3_600_000
SETTLEMENT_MS = 8 * HOUR_MS


@dataclass(frozen=True)
class FundingHunterParams:
    funding_min: Decimal = Decimal("0.0005")
    persist: int = 3
    horizon_settlements: int = 3
    round_trip_cost: Decimal = Decimal("0.002")
    k_adverse: Decimal = Decimal("0.5")
    sma_period: int = 50
    atr_period: int = 14
    exit_funding: Decimal = Decimal("0.0001")
    max_hold_bars: int = 72
    stop_atr_mult: Decimal = Decimal("2.5")
    cooldown_bars: int = 8
    max_stop_distance: Decimal = Decimal("0.08")
    min_history: int = 51
    interval_ms: int = HOUR_MS

    def __post_init__(self) -> None:
        for name in ("persist", "horizon_settlements", "sma_period", "atr_period", "max_hold_bars"):
            if getattr(self, name) < 1:
                raise ValueError(f"{name} must be >= 1")
        if self.funding_min <= 0 or self.exit_funding < 0:
            raise ValueError("funding thresholds must be positive")
        if self.cooldown_bars < 0:
            raise ValueError("cooldown_bars must be >= 0")
        if not Decimal(0) < self.max_stop_distance < Decimal(1):
            raise ValueError("max_stop_distance must be in (0, 1)")
        if self.min_history <= max(self.sma_period, self.atr_period + 1):
            raise ValueError("min_history must cover the indicators")


def _mean(values: Sequence[Decimal]) -> Decimal:
    return sum(values, Decimal(0)) / len(values)


def _sma(history: Sequence[Candle], period: int) -> Decimal:
    return _mean([c.close for c in history[-period:]])


def _atr(history: Sequence[Candle], period: int) -> Decimal:
    trs: list[Decimal] = []
    for k in range(len(history) - period, len(history)):
        cur, prev = history[k], history[k - 1]
        trs.append(max(cur.high - cur.low, abs(cur.high - prev.close), abs(cur.low - prev.close)))
    return _mean(trs)


class FundingHunter:
    def __init__(self, params: FundingHunterParams | None = None) -> None:
        self.params = params or FundingHunterParams()
        self.name = "funding_hunter_v0.1.0"
        self._funding: list[tuple[int, Decimal]] = []
        self._was_in_position = False
        self._last_exit_seen_ms: int | None = None

    def set_funding(self, settlements: Sequence[tuple[int, Decimal]]) -> None:
        """Settlement times (ms) and rates. Replaces what was set before."""
        self._funding = sorted(settlements)

    # ------------------------------------------------------------------------------ funding
    def _recent_rates(self, close_ms: int) -> list[Decimal] | None:
        """The last ``persist`` rates known at ``close_ms``, or None if they are not usable."""
        p = self.params
        known = [(t, r) for t, r in self._funding if t <= close_ms]
        if len(known) < p.persist:
            return None
        last = known[-p.persist :]
        times = [t for t, _ in last]
        if any(b - a != SETTLEMENT_MS for a, b in zip(times, times[1:], strict=False)):
            return None  # a settlement is missing between them
        if close_ms - times[-1] >= SETTLEMENT_MS:
            return None  # stale: the newest settlement is a full period old or more
        return [r for _, r in last]

    # --------------------------------------------------------------------------------- bar
    def on_bar(self, history: Sequence[Candle], position: OpenPosition | None) -> Intent | None:
        p = self.params
        now_ms = history[-1].open_time_ms
        close_ms = now_ms + p.interval_ms

        if self._was_in_position and position is None:
            self._last_exit_seen_ms = now_ms
        self._was_in_position = position is not None

        if len(history) < p.min_history:
            return None
        rates = self._recent_rates(close_ms)
        sma = _sma(history, p.sma_period)
        close = history[-1].close

        if position is not None:
            return self._maybe_exit(history, position, rates, sma)
        if rates is None:
            return None
        return self._maybe_enter(history, rates, sma, close, now_ms)

    def _maybe_exit(
        self,
        history: Sequence[Candle],
        position: OpenPosition,
        rates: list[Decimal] | None,
        sma: Decimal,
    ) -> Intent | None:
        p = self.params
        close = history[-1].close
        bars_held = (history[-1].open_time_ms - position.entry_time_ms) // p.interval_ms + 1
        if bars_held >= p.max_hold_bars:
            return Intent("exit")
        short = position.side == "SHORT"
        if (short and close > sma) or (not short and close < sma):
            return Intent("exit")
        if rates is not None:
            f_avg = _mean(rates)
            adjusted = f_avg if short else -f_avg
            if adjusted < p.exit_funding:
                return Intent("exit")
        return None

    def _maybe_enter(
        self,
        history: Sequence[Candle],
        rates: list[Decimal],
        sma: Decimal,
        close: Decimal,
        now_ms: int,
    ) -> Intent | None:
        p = self.params
        if (
            self._last_exit_seen_ms is not None
            and now_ms - self._last_exit_seen_ms < p.cooldown_bars * p.interval_ms
        ):
            return None
        atr = _atr(history, p.atr_period)
        if atr <= 0:
            return None
        distance = p.stop_atr_mult * atr
        if distance / close > p.max_stop_distance:
            return None

        f_avg = _mean(rates)
        atr_pct = atr / close
        adverse = p.k_adverse * atr_pct * Decimal(24).sqrt()
        horizon = Decimal(p.horizon_settlements)

        if all(r >= p.funding_min for r in rates):  # longs pay: we short and receive
            if horizon * f_avg - p.round_trip_cost - adverse >= 0 and close < sma:
                return Intent("enter_short", stop_price=close + distance)
        elif all(r <= -p.funding_min for r in rates) and (  # shorts pay: we go long
            -horizon * f_avg - p.round_trip_cost - adverse >= 0 and close > sma
        ):
            return Intent("enter_long", stop_price=close - distance)
        return None
