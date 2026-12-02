"""Download, validate, store and health-check klines from the VST public API.

Read-only: only public market-data endpoints are used. Nothing here touches accounts or orders.
"""

from __future__ import annotations

from dataclasses import dataclass

from hedge_fund.exchange.bingx_rest import BingXVSTClient, Candle
from hedge_fund.market_data.freshness import Freshness, check_freshness
from hedge_fund.market_data.normalizer import Gap, RejectedCandle, normalize_series
from hedge_fund.market_data.repository import CandleRepository
from hedge_fund.market_data.timeframes import interval_ms, validate_symbol

MAX_BARS_PER_CALL = 1000


@dataclass(frozen=True)
class CollectReport:
    symbol: str
    interval: str
    fetched: int
    in_progress_dropped: int
    accepted: int
    written: int
    rejected: tuple[RejectedCandle, ...]
    gaps: tuple[Gap, ...]
    latest_open_ms: int | None
    freshness: Freshness


def _fetch_window(
    client: BingXVSTClient, symbol: str, interval: str, start_ms: int, end_ms: int
) -> list[Candle]:
    return client.klines(
        symbol, interval, limit=MAX_BARS_PER_CALL, start_ms=start_ms, end_ms=end_ms
    )


def collect(
    client: BingXVSTClient,
    repo: CandleRepository,
    symbol: str,
    interval: str,
    now_ms: int,
    start_ms: int | None = None,
    end_ms: int | None = None,
    max_lag_bars: int = 2,
) -> CollectReport:
    """Fetch bars for ``[start_ms, end_ms)`` (or the latest window if no range is given).

    Bars that have not closed yet at ``now_ms`` are dropped so an in-progress candle is never
    stored as if it were final.
    """
    validate_symbol(symbol)
    step = interval_ms(interval)

    raw: list[Candle] = []
    if start_ms is None or end_ms is None:
        raw.extend(client.klines(symbol, interval, limit=MAX_BARS_PER_CALL))
    else:
        if end_ms <= start_ms:
            raise ValueError("end_ms must be greater than start_ms")
        window = MAX_BARS_PER_CALL * step
        cursor = start_ms
        while cursor < end_ms:
            upper = min(cursor + window, end_ms)
            raw.extend(_fetch_window(client, symbol, interval, cursor, upper))
            cursor = upper

    closed = [c for c in raw if c.open_time_ms + step <= now_ms]
    dropped = len(raw) - len(closed)

    series = normalize_series(symbol, interval, closed)
    written = repo.upsert(symbol, interval, series.candles)
    latest = repo.latest_open_ms(symbol, interval)

    return CollectReport(
        symbol=symbol,
        interval=interval,
        fetched=len(raw),
        in_progress_dropped=dropped,
        accepted=len(series.candles),
        written=written,
        rejected=series.rejected,
        gaps=series.gaps,
        latest_open_ms=latest,
        freshness=check_freshness(latest, interval, now_ms, max_lag_bars=max_lag_bars),
    )
