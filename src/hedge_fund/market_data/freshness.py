"""Market-data freshness check (plan section 13: data freshness is a health signal).

A bar with open time ``t`` closes at ``t + interval``. Data is fresh when the newest closed bar
is no more than ``max_lag_bars`` intervals behind the clock. Data from the future (clock skew or
bad timestamps) is treated as not fresh.
"""

from __future__ import annotations

from dataclasses import dataclass

from hedge_fund.market_data.timeframes import interval_ms


@dataclass(frozen=True)
class Freshness:
    ok: bool
    lag_ms: int
    reason: str


def check_freshness(
    last_open_ms: int | None,
    interval: str,
    now_ms: int,
    max_lag_bars: int = 2,
) -> Freshness:
    if max_lag_bars < 1:
        raise ValueError("max_lag_bars must be >= 1")
    if last_open_ms is None:
        return Freshness(ok=False, lag_ms=-1, reason="no candles stored")

    step = interval_ms(interval)
    closed_at_ms = last_open_ms + step
    lag = now_ms - closed_at_ms
    if lag < 0:
        return Freshness(ok=False, lag_ms=lag, reason="candle closes in the future (clock skew?)")
    if lag > max_lag_bars * step:
        return Freshness(
            ok=False,
            lag_ms=lag,
            reason=f"stale: last closed bar is {lag // step} intervals old (max {max_lag_bars})",
        )
    return Freshness(ok=True, lag_ms=lag, reason="fresh")
