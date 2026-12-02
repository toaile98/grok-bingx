"""Validate and normalize a raw candle series. Fail closed: bad rows are rejected, never fixed.

Rules (plan sections 3 and 12):
* open times must sit on the interval boundary;
* OHLC must be internally consistent (low <= open, close <= high, all prices > 0, volume >= 0);
* duplicate open times must be identical, otherwise every row at that time is rejected;
* output is sorted ascending; gaps between consecutive bars are reported, not filled.
"""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass

from hedge_fund.exchange.bingx_rest import Candle
from hedge_fund.market_data.timeframes import interval_ms, validate_symbol


@dataclass(frozen=True)
class RejectedCandle:
    open_time_ms: int
    reason: str


@dataclass(frozen=True)
class Gap:
    """Missing bars between two consecutive accepted candles (exclusive of both ends)."""

    after_open_ms: int
    before_open_ms: int
    missing_bars: int


@dataclass(frozen=True)
class NormalizedSeries:
    symbol: str
    interval: str
    candles: tuple[Candle, ...]
    gaps: tuple[Gap, ...]
    rejected: tuple[RejectedCandle, ...]

    @property
    def is_clean(self) -> bool:
        return not self.gaps and not self.rejected


def _ohlc_problem(c: Candle) -> str | None:
    prices = (c.open, c.high, c.low, c.close)
    if any(p <= 0 for p in prices):
        return "non-positive price"
    if c.volume < 0:
        return "negative volume"
    if c.low > min(c.open, c.close):
        return "low above open/close"
    if c.high < max(c.open, c.close):
        return "high below open/close"
    if c.low > c.high:
        return "low above high"
    return None


def normalize_series(symbol: str, interval: str, raw: Iterable[Candle]) -> NormalizedSeries:
    validate_symbol(symbol)
    step = interval_ms(interval)

    rejected: list[RejectedCandle] = []
    by_time: dict[int, list[Candle]] = {}
    for candle in raw:
        if candle.open_time_ms % step != 0:
            rejected.append(
                RejectedCandle(candle.open_time_ms, "open time not on interval boundary")
            )
            continue
        problem = _ohlc_problem(candle)
        if problem is not None:
            rejected.append(RejectedCandle(candle.open_time_ms, problem))
            continue
        by_time.setdefault(candle.open_time_ms, []).append(candle)

    accepted: list[Candle] = []
    for open_ms in sorted(by_time):
        rows = by_time[open_ms]
        first = rows[0]
        if all(r == first for r in rows):
            accepted.append(first)
        else:
            rejected.append(RejectedCandle(open_ms, "conflicting duplicate rows"))

    gaps: list[Gap] = []
    for prev, nxt in zip(accepted, accepted[1:], strict=False):
        delta = nxt.open_time_ms - prev.open_time_ms
        if delta > step:
            gaps.append(
                Gap(
                    after_open_ms=prev.open_time_ms,
                    before_open_ms=nxt.open_time_ms,
                    missing_bars=delta // step - 1,
                )
            )

    return NormalizedSeries(
        symbol=symbol,
        interval=interval,
        candles=tuple(accepted),
        gaps=tuple(gaps),
        rejected=tuple(sorted(rejected, key=lambda r: r.open_time_ms)),
    )
