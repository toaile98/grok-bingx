"""Rotator: weekly momentum rotation across a universe (spec: docs/strategies/rotator.md).

Version 0.1.0 as written in the spec. NOT backtested (blockers B1 to B3 of the spec: no portfolio
engine, survivorship, universe data), so it is unvalidated and runs only because the owner
authorised it on 2026-12-03.

Rotator is portfolio-level. Its interface is ``decide``: given the daily bars of the universe and
what is held, it returns which positions to exit and which to enter. It never sizes a position
(the Risk Engine does, from the stop) and never chooses leverage. ``on_bar`` exists only so the
class fits the single-symbol bot interface; it never emits an intent.

Weekly rebalance: every 7th day counted from the Unix epoch, at the 00:00 UTC daily bar (so on
Thursdays). Trend-lost exits are checked every day. With fewer than ``min_eligible`` eligible
symbols the bot holds what it has and opens nothing (spec section 9), so a universe of two symbols
can never produce an entry.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from decimal import Decimal

from hedge_fund.backtesting.models import Intent, OpenPosition
from hedge_fund.exchange.bingx_rest import Candle

DAY_MS = 86_400_000
GATE_SYMBOL = "BTC-USDT"


@dataclass(frozen=True)
class RotatorParams:
    lookback: int = 90
    sma_period: int = 50
    top_n: int = 3
    hysteresis_n: int = 6
    rebalance_every_days: int = 7
    atr_period: int = 20
    market_sma: int = 200
    stop_atr_mult: Decimal = Decimal(3)
    max_stop_distance: Decimal = Decimal("0.20")
    min_bars: int = 250
    min_quote_volume: Decimal = Decimal(50_000_000)
    volume_days: int = 30
    reentry_cooldown_days: int = 14
    min_eligible: int = 3

    def __post_init__(self) -> None:
        if self.top_n < 1 or self.hysteresis_n < self.top_n:
            raise ValueError("need 1 <= top_n <= hysteresis_n")
        if self.rebalance_every_days < 1 or self.min_eligible < 1:
            raise ValueError("rebalance_every_days and min_eligible must be >= 1")
        if self.min_bars <= max(self.lookback, self.market_sma):
            raise ValueError("min_bars must exceed lookback and market_sma")


@dataclass(frozen=True)
class RotatorEntry:
    symbol: str
    reference_price: Decimal
    stop_price: Decimal


@dataclass
class RotatorPlan:
    rebalance_day: bool
    exits: list[str] = field(default_factory=list)
    entries: list[RotatorEntry] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)


def _mean(values: Sequence[Decimal]) -> Decimal:
    return sum(values, Decimal(0)) / len(values)


def _sma(bars: Sequence[Candle], period: int) -> Decimal:
    return _mean([c.close for c in bars[-period:]])


def _atr(bars: Sequence[Candle], period: int) -> Decimal:
    trs: list[Decimal] = []
    for k in range(len(bars) - period, len(bars)):
        cur, prev = bars[k], bars[k - 1]
        trs.append(max(cur.high - cur.low, abs(cur.high - prev.close), abs(cur.low - prev.close)))
    return _mean(trs)


class Rotator:
    def __init__(self, params: RotatorParams | None = None) -> None:
        self.params = params or RotatorParams()
        self.name = "rotator_v0.1.0"

    def on_bar(self, history: Sequence[Candle], position: OpenPosition | None) -> Intent | None:
        return None  # portfolio-level bot: see ``decide``

    # ------------------------------------------------------------------------------ helpers
    def is_rebalance_day(self, now_ms: int) -> bool:
        return (now_ms // DAY_MS) % self.params.rebalance_every_days == 0

    def _complete(self, bars: Sequence[Candle], now_ms: int) -> bool:
        """Ends with yesterday's bar, no gap in the last 30 days, long enough."""
        p = self.params
        if len(bars) < p.min_bars:
            return False
        if bars[-1].open_time_ms != (now_ms // DAY_MS - 1) * DAY_MS:
            return False
        recent = bars[-p.volume_days :]
        return all(
            b.open_time_ms - a.open_time_ms == DAY_MS
            for a, b in zip(recent, recent[1:], strict=False)
        )

    def _liquid(self, bars: Sequence[Candle]) -> bool:
        p = self.params
        recent = bars[-p.volume_days :]
        quote = _mean([c.close * c.volume for c in recent])
        return quote >= p.min_quote_volume

    # --------------------------------------------------------------------------------- plan
    def decide(
        self,
        daily: Mapping[str, Sequence[Candle]],
        held: Sequence[str],
        now_ms: int,
        last_exit_ms: Mapping[str, int],
    ) -> RotatorPlan:
        """``daily`` holds closed daily bars per symbol; ``now_ms`` is at or after 00:00 UTC."""
        p = self.params
        plan = RotatorPlan(rebalance_day=self.is_rebalance_day(now_ms))

        # Daily check: a held symbol that lost its trend is exited, on any day.
        usable_held = [s for s in held if s in daily and len(daily[s]) >= p.sma_period]
        for symbol in held:
            if symbol not in usable_held:
                plan.notes.append(f"{symbol}: held but no usable daily data")
                continue
            bars = daily[symbol]
            if bars[-1].close < _sma(bars, p.sma_period):
                plan.exits.append(symbol)

        if not plan.rebalance_day:
            return plan

        eligible: dict[str, Decimal] = {}
        for symbol, bars in daily.items():
            if not self._complete(bars, now_ms):
                plan.notes.append(f"{symbol}: not eligible (data incomplete or too short)")
                continue
            if not self._liquid(bars):
                plan.notes.append(f"{symbol}: not eligible (liquidity)")
                continue
            close = bars[-1].close
            ret = close / bars[-1 - p.lookback].close - 1
            if close > _sma(bars, p.sma_period) and ret > 0:
                eligible[symbol] = ret
        if len(eligible) < p.min_eligible:
            plan.notes.append(f"only {len(eligible)} eligible symbols: holding what is held")
            return plan

        ranking = sorted(eligible, key=lambda s: eligible[s], reverse=True)
        for symbol in held:
            if symbol in plan.exits or symbol not in usable_held:
                continue
            if symbol not in ranking[: p.hysteresis_n]:
                plan.exits.append(symbol)

        gate_bars = daily.get(GATE_SYMBOL)
        gate_on = (
            gate_bars is not None
            and len(gate_bars) >= p.market_sma
            and gate_bars[-1].close > _sma(gate_bars, p.market_sma)
        )
        if not gate_on:
            plan.notes.append("risk-on gate is off: no new entries")
            return plan

        for symbol in ranking[: p.top_n]:
            if symbol in held:
                continue
            last_exit = last_exit_ms.get(symbol)
            if last_exit is not None and now_ms - last_exit < p.reentry_cooldown_days * DAY_MS:
                plan.notes.append(f"{symbol}: in re-entry cooldown")
                continue
            bars = daily[symbol]
            close = bars[-1].close
            atr = _atr(bars, p.atr_period)
            distance = p.stop_atr_mult * atr
            if atr <= 0 or distance / close > p.max_stop_distance:
                plan.notes.append(f"{symbol}: stop distance not allowed")
                continue
            plan.entries.append(RotatorEntry(symbol, close, close - distance))
        return plan
