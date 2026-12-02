from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path

import httpx
import pytest

from hedge_fund.database.connection import create_db_engine, create_session_factory
from hedge_fund.database.models import Base
from hedge_fund.exchange.bingx_rest import BingXVSTClient, Candle
from hedge_fund.market_data.collector import MAX_BARS_PER_CALL, collect
from hedge_fund.market_data.freshness import check_freshness
from hedge_fund.market_data.normalizer import normalize_series
from hedge_fund.market_data.repository import CandleRepository
from hedge_fund.market_data.timeframes import interval_ms, validate_symbol

HOUR = 3_600_000
T0 = int(datetime(2026, 10, 1, tzinfo=UTC).timestamp() * 1000)


def bar(
    open_ms: int,
    close: str = "100",
    high: str = "101",
    low: str = "99",
    open_: str = "100",
    volume: str = "5",
) -> Candle:
    return Candle(
        open_time_ms=open_ms,
        open=Decimal(open_),
        high=Decimal(high),
        low=Decimal(low),
        close=Decimal(close),
        volume=Decimal(volume),
    )


# ----------------------------------------------------------------- timeframes / symbols
def test_interval_ms_and_unknown_interval() -> None:
    assert interval_ms("1h") == HOUR
    assert interval_ms("4h") == 4 * HOUR
    with pytest.raises(ValueError):
        interval_ms("3h")


@pytest.mark.parametrize(
    "bad", ["btc-usdt", "BTCUSDT", "BTC-USD", "BTC-USDT;DROP", "", "../x-USDT"]
)
def test_invalid_symbols_rejected(bad: str) -> None:
    with pytest.raises(ValueError):
        validate_symbol(bad)


# ----------------------------------------------------------------- normalizer
def test_clean_series_is_sorted_and_clean() -> None:
    s = normalize_series("BTC-USDT", "1h", [bar(T0 + HOUR), bar(T0), bar(T0 + 2 * HOUR)])
    assert [c.open_time_ms for c in s.candles] == [T0, T0 + HOUR, T0 + 2 * HOUR]
    assert s.is_clean


def test_identical_duplicates_are_collapsed() -> None:
    s = normalize_series("BTC-USDT", "1h", [bar(T0), bar(T0)])
    assert len(s.candles) == 1
    assert s.rejected == ()


def test_conflicting_duplicates_reject_all_rows_at_that_time() -> None:
    s = normalize_series(
        "BTC-USDT", "1h", [bar(T0, close="100"), bar(T0, close="101"), bar(T0 + HOUR)]
    )
    assert [c.open_time_ms for c in s.candles] == [T0 + HOUR]
    assert [r.reason for r in s.rejected] == ["conflicting duplicate rows"]


@pytest.mark.parametrize(
    ("kwargs", "reason"),
    [
        ({"high": "99"}, "high below open/close"),  # high below open
        ({"low": "101"}, "low above open/close"),  # low above open
        ({"volume": "-1"}, "negative volume"),
        ({"close": "0"}, "non-positive price"),
    ],
)
def test_inconsistent_ohlc_is_rejected_not_fixed(kwargs: dict[str, str], reason: str) -> None:
    s = normalize_series("BTC-USDT", "1h", [bar(T0, **kwargs)])
    assert s.candles == ()
    assert s.rejected[0].reason == reason


def test_misaligned_open_time_rejected() -> None:
    s = normalize_series("BTC-USDT", "1h", [bar(T0 + 60_000)])
    assert s.candles == ()
    assert "boundary" in s.rejected[0].reason


def test_gaps_are_reported_with_missing_count() -> None:
    s = normalize_series("BTC-USDT", "1h", [bar(T0), bar(T0 + 4 * HOUR)])
    assert len(s.gaps) == 1
    assert s.gaps[0].missing_bars == 3
    assert not s.is_clean


# ----------------------------------------------------------------- freshness
def test_freshness_states() -> None:
    now = T0 + 10 * HOUR
    assert check_freshness(None, "1h", now).ok is False
    assert check_freshness(T0 + 9 * HOUR, "1h", now).ok is True  # closed exactly at T0+10h
    stale = check_freshness(T0 + 5 * HOUR, "1h", now)
    assert stale.ok is False and "stale" in stale.reason
    future = check_freshness(T0 + 12 * HOUR, "1h", now)
    assert future.ok is False and "future" in future.reason


# ----------------------------------------------------------------- repository
@pytest.fixture
def repo(tmp_path: Path) -> CandleRepository:
    engine = create_db_engine(f"sqlite:///{(tmp_path / 'm.db').as_posix()}")
    Base.metadata.create_all(engine)
    return CandleRepository(create_session_factory(engine))


def test_upsert_is_idempotent(repo: CandleRepository) -> None:
    rows = [bar(T0), bar(T0 + HOUR)]
    repo.upsert("BTC-USDT", "1h", rows)
    repo.upsert("BTC-USDT", "1h", rows)
    loaded = repo.load("BTC-USDT", "1h")
    assert len(loaded) == 2


def test_upsert_overwrites_changed_bar_and_keeps_decimal(repo: CandleRepository) -> None:
    repo.upsert("BTC-USDT", "1h", [bar(T0, close="100.10")])
    repo.upsert("BTC-USDT", "1h", [bar(T0, close="100.20")])
    (only,) = repo.load("BTC-USDT", "1h")
    assert only.close == Decimal("100.20")
    assert isinstance(only.close, Decimal)


def test_latest_and_range_load(repo: CandleRepository) -> None:
    repo.upsert("BTC-USDT", "1h", [bar(T0 + i * HOUR) for i in range(5)])
    assert repo.latest_open_ms("BTC-USDT", "1h") == T0 + 4 * HOUR
    assert repo.latest_open_ms("ETH-USDT", "1h") is None
    window = repo.load("BTC-USDT", "1h", start_ms=T0 + HOUR, end_ms=T0 + 3 * HOUR)
    assert [c.open_time_ms for c in window] == [T0 + HOUR, T0 + 2 * HOUR]


def test_timeframes_do_not_mix(repo: CandleRepository) -> None:
    repo.upsert("BTC-USDT", "1h", [bar(T0)])
    repo.upsert("BTC-USDT", "4h", [bar(T0)])
    assert len(repo.load("BTC-USDT", "1h")) == 1
    assert len(repo.load("BTC-USDT", "4h")) == 1


# ----------------------------------------------------------------- collector (mock VST)
def _mock_vst(all_bars: list[Candle], calls: list[dict[str, str]]) -> httpx.MockTransport:
    def handler(request: httpx.Request) -> httpx.Response:
        params = dict(request.url.params)
        calls.append(params)
        start = int(params.get("startTime", 0))
        end = int(params.get("endTime", 10**15))
        limit = int(params["limit"])
        picked = [b for b in all_bars if start <= b.open_time_ms < end]
        picked = sorted(picked, key=lambda b: b.open_time_ms, reverse=True)[:limit]
        data = [
            {
                "open": str(b.open),
                "close": str(b.close),
                "high": str(b.high),
                "low": str(b.low),
                "volume": str(b.volume),
                "time": b.open_time_ms,
            }
            for b in picked
        ]
        return httpx.Response(200, json={"code": 0, "msg": "", "data": data})

    return httpx.MockTransport(handler)


def _series(count: int) -> list[Candle]:
    return [bar(T0 + i * HOUR) for i in range(count)]


def test_collect_pages_over_long_range_and_drops_in_progress(repo: CandleRepository) -> None:
    bars = _series(2500)
    calls: list[dict[str, str]] = []
    client = BingXVSTClient(_mock_vst(bars, calls))
    now = T0 + 2500 * HOUR + 10  # last bar (index 2499) closed; nothing in progress
    report = collect(client, repo, "BTC-USDT", "1h", now, start_ms=T0, end_ms=T0 + 2500 * HOUR)
    assert len(calls) == 3  # 1000 + 1000 + 500 bars
    assert report.accepted == 2500
    assert report.written == 2500
    assert report.rejected == () and report.gaps == ()
    assert report.freshness.ok is True


def test_in_progress_bar_is_not_stored(repo: CandleRepository) -> None:
    bars = _series(3)
    client = BingXVSTClient(_mock_vst(bars, []))
    now = T0 + 2 * HOUR + 1_000  # bar index 2 opened 1s ago, still open
    report = collect(client, repo, "BTC-USDT", "1h", now)
    assert report.in_progress_dropped == 1
    assert repo.latest_open_ms("BTC-USDT", "1h") == T0 + HOUR


def test_latest_window_uses_single_call_with_max_limit(repo: CandleRepository) -> None:
    calls: list[dict[str, str]] = []
    client = BingXVSTClient(_mock_vst(_series(10), calls))
    collect(client, repo, "BTC-USDT", "1h", now_ms=T0 + 20 * HOUR)
    assert len(calls) == 1
    assert calls[0]["limit"] == str(MAX_BARS_PER_CALL)
    assert "startTime" not in calls[0]


def test_collect_rejects_empty_range(repo: CandleRepository) -> None:
    client = BingXVSTClient(_mock_vst([], []))
    with pytest.raises(ValueError):
        collect(client, repo, "BTC-USDT", "1h", now_ms=T0, start_ms=T0, end_ms=T0)
