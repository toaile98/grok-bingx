import subprocess
import sys
from datetime import UTC, datetime, timedelta, timezone
from decimal import Decimal
from pathlib import Path

import pytest
from sqlalchemy import select

from hedge_fund.database.connection import create_db_engine, create_session_factory
from hedge_fund.database.models import Base, MarketCandle, Strategy, VirtualAccount

ROOT = Path(__file__).resolve().parents[2]


def _session(tmp_path: Path):  # type: ignore[no-untyped-def]
    engine = create_db_engine(f"sqlite:///{(tmp_path / 't.db').as_posix()}")
    Base.metadata.create_all(engine)
    return engine, create_session_factory(engine)


def test_decimal_round_trips_exactly(tmp_path: Path) -> None:
    engine, factory = _session(tmp_path)
    value = Decimal("0.1234567890123456789")
    now = datetime(2026, 1, 1, tzinfo=UTC)
    with factory() as s:
        s.add(Strategy(strategy_id="trend_rider", name="Trend Rider", version="0.0.0"))
        s.add(
            VirtualAccount(
                virtual_account_id="VA-TR",
                strategy_id="trend_rider",
                initial_equity=value,
                current_equity=value,
                created_at=now,
            )
        )
        s.commit()
    with factory() as s:
        row = s.scalars(select(VirtualAccount)).one()
        assert row.initial_equity == value
        assert isinstance(row.initial_equity, Decimal)
    engine.dispose()


def test_float_money_is_rejected(tmp_path: Path) -> None:
    engine, factory = _session(tmp_path)
    with factory() as s:
        s.add(Strategy(strategy_id="x", name="x", version="0"))
        s.add(
            VirtualAccount(
                virtual_account_id="VA-X",
                strategy_id="x",
                initial_equity=1.5,
                current_equity=Decimal(1),  # type: ignore[arg-type]
                created_at=datetime.now(UTC),
            )
        )
        with pytest.raises(Exception, match="floats are not allowed"):
            s.commit()
    engine.dispose()


def test_naive_datetime_rejected_and_utc_normalized(tmp_path: Path) -> None:
    engine, factory = _session(tmp_path)
    with factory() as s:
        s.add(
            MarketCandle(
                symbol="BTC-USDT",
                timeframe="1h",
                open_time=datetime(2026, 1, 1),
                open=Decimal(1),
                high=Decimal(1),
                low=Decimal(1),
                close=Decimal(1),
                volume=Decimal(1),
            )
        )
        with pytest.raises(Exception, match="naive datetime"):
            s.commit()
    vn = timezone(timedelta(hours=7))
    with factory() as s:
        s.add(
            MarketCandle(
                symbol="BTC-USDT",
                timeframe="1h",
                open_time=datetime(2026, 1, 1, 7, tzinfo=vn),
                open=Decimal(1),
                high=Decimal(1),
                low=Decimal(1),
                close=Decimal(1),
                volume=Decimal(1),
            )
        )
        s.commit()
    with factory() as s:
        got = s.scalars(select(MarketCandle)).one().open_time
        assert got == datetime(2026, 1, 1, 0, tzinfo=UTC)
        assert got.utcoffset() == timedelta(0)
    engine.dispose()


def test_foreign_keys_enforced(tmp_path: Path) -> None:
    engine, factory = _session(tmp_path)
    with factory() as s:
        s.add(
            VirtualAccount(
                virtual_account_id="VA-N",
                strategy_id="missing",
                initial_equity=Decimal(1),
                current_equity=Decimal(1),
                created_at=datetime.now(UTC),
            )
        )
        with pytest.raises(Exception, match="FOREIGN KEY"):
            s.commit()
    engine.dispose()


def test_migrations_match_models() -> None:
    """Alembic head must create exactly the tables defined by the models."""
    result = subprocess.run(  # noqa: S603
        [sys.executable, str(ROOT / "scripts" / "check_migration.py")],
        capture_output=True,
        text=True,
        cwd=ROOT,
        check=True,
    )
    tables = eval(result.stdout.strip().splitlines()[-1])  # noqa: S307
    assert set(tables) - {"alembic_version"} == set(Base.metadata.tables)
