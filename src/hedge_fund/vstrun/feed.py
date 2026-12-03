"""Market data for the week run: a small protocol and the VST public-data implementation.

Only the public VST endpoints are used (klines, ticker, funding history). Bars come from a local
SQLite candle store that is topped up when a new bar should exist.
"""

from __future__ import annotations

from collections.abc import Callable
from decimal import Decimal
from typing import Protocol

import httpx

from hedge_fund.exchange.bingx_rest import BingXAPIError, BingXVSTClient, Candle
from hedge_fund.market_data.collector import collect
from hedge_fund.market_data.repository import CandleRepository
from hedge_fund.market_data.timeframes import interval_ms

FUNDING_LOOKBACK_MS = 4 * 86_400_000


class MarketFeed(Protocol):
    def price(self, symbol: str) -> Decimal: ...

    def closed_bars(self, symbol: str, interval: str, now_ms: int, limit: int) -> list[Candle]: ...

    def funding(self, symbol: str, now_ms: int) -> list[tuple[int, Decimal]]: ...


class VSTMarketFeed:
    def __init__(
        self,
        client: BingXVSTClient,
        repo: CandleRepository,
        log: Callable[[str], None] = lambda _m: None,
    ) -> None:
        self._client = client
        self._repo = repo
        self._log = log

    def price(self, symbol: str) -> Decimal:
        return self._client.ticker(symbol).last_price

    def closed_bars(self, symbol: str, interval: str, now_ms: int, limit: int) -> list[Candle]:
        step = interval_ms(interval)
        expected = now_ms // step * step - step
        latest = self._repo.latest_open_ms(symbol, interval)
        if latest is None or latest < expected:
            try:
                collect(self._client, self._repo, symbol, interval, now_ms)
            except (BingXAPIError, httpx.HTTPError, ValueError) as exc:
                self._log(f"collect {symbol} {interval} failed: {type(exc).__name__}")
        return list(self._repo.load(symbol, interval, start_ms=expected - (limit - 1) * step))

    def funding(self, symbol: str, now_ms: int) -> list[tuple[int, Decimal]]:
        try:
            rates = self._client.funding_history(symbol, now_ms - FUNDING_LOOKBACK_MS, now_ms)
        except (BingXAPIError, httpx.HTTPError, ValueError) as exc:
            self._log(f"funding {symbol} failed: {type(exc).__name__}")
            return []
        return [(r.funding_time_ms, r.funding_rate) for r in rates]
