"""Persistence for normalized candles (table ``market_candles``).

Writes are idempotent upserts keyed by (symbol, timeframe, open_time). Re-running a download
never duplicates bars; a changed bar overwrites the stored one only through this explicit path.
"""

from __future__ import annotations

from collections.abc import Iterable, Sequence
from datetime import UTC, datetime, timedelta

from sqlalchemy import func, select
from sqlalchemy.dialects.sqlite import insert
from sqlalchemy.orm import Session, sessionmaker

from hedge_fund.database.models import MarketCandle
from hedge_fund.exchange.bingx_rest import Candle
from hedge_fund.market_data.timeframes import validate_symbol

EPOCH = datetime(1970, 1, 1, tzinfo=UTC)
_CHUNK = 200


def _to_dt(ms: int) -> datetime:
    return EPOCH + timedelta(milliseconds=ms)


def _to_ms(dt: datetime) -> int:
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=UTC)
    return (dt - EPOCH) // timedelta(milliseconds=1)


class CandleRepository:
    def __init__(self, session_factory: sessionmaker[Session]) -> None:
        self._sessions = session_factory

    def upsert(self, symbol: str, interval: str, candles: Iterable[Candle]) -> int:
        """Insert or update bars. Returns the number of rows written."""
        validate_symbol(symbol)
        rows = [
            {
                "symbol": symbol,
                "timeframe": interval,
                "open_time": _to_dt(c.open_time_ms),
                "open": c.open,
                "high": c.high,
                "low": c.low,
                "close": c.close,
                "volume": c.volume,
            }
            for c in candles
        ]
        if not rows:
            return 0
        with self._sessions.begin() as session:
            # Chunked to stay well under SQLite's bound-parameter limit.
            for start in range(0, len(rows), _CHUNK):
                chunk = rows[start : start + _CHUNK]
                stmt = insert(MarketCandle).values(chunk)
                stmt = stmt.on_conflict_do_update(
                    index_elements=["symbol", "timeframe", "open_time"],
                    set_={
                        "open": stmt.excluded.open,
                        "high": stmt.excluded.high,
                        "low": stmt.excluded.low,
                        "close": stmt.excluded.close,
                        "volume": stmt.excluded.volume,
                    },
                )
                session.execute(stmt)
        return len(rows)

    def latest_open_ms(self, symbol: str, interval: str) -> int | None:
        with self._sessions() as session:
            value = session.scalar(
                select(func.max(MarketCandle.open_time)).where(
                    MarketCandle.symbol == symbol, MarketCandle.timeframe == interval
                )
            )
        return None if value is None else _to_ms(value)

    def load(
        self,
        symbol: str,
        interval: str,
        start_ms: int | None = None,
        end_ms: int | None = None,
    ) -> Sequence[Candle]:
        """Stored bars in ascending order. ``end_ms`` is exclusive."""
        stmt = select(MarketCandle).where(
            MarketCandle.symbol == symbol, MarketCandle.timeframe == interval
        )
        if start_ms is not None:
            stmt = stmt.where(MarketCandle.open_time >= _to_dt(start_ms))
        if end_ms is not None:
            stmt = stmt.where(MarketCandle.open_time < _to_dt(end_ms))
        stmt = stmt.order_by(MarketCandle.open_time)
        with self._sessions() as session:
            rows = session.scalars(stmt).all()
        return [
            Candle(
                open_time_ms=_to_ms(r.open_time),
                open=r.open,
                high=r.high,
                low=r.low,
                close=r.close,
                volume=r.volume,
            )
            for r in rows
        ]
