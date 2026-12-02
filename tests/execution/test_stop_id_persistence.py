"""A stop that fired while the app was down is still found after a restart (Sprint 10)."""

from __future__ import annotations

from decimal import Decimal
from pathlib import Path

from hedge_fund.database.connection import create_db_engine, create_session_factory
from hedge_fund.database.models import Base
from hedge_fund.execution.gateway import OrderRequest
from hedge_fund.execution.store import OrderStore, PersistentStopIds
from hedge_fund.portfolio.netting import ExchangeStop
from tests.execution.fake_bingx import FakeBingX
from tests.execution.test_gateway_contract import make_fake_gateway

D = Decimal
S = "BTC-USDT"


def store_at(path: Path) -> OrderStore:
    engine = create_db_engine(f"sqlite:///{path.as_posix()}")
    Base.metadata.create_all(engine)
    return OrderStore(create_session_factory(engine))


def test_a_fired_stop_is_reported_after_the_process_restarts(tmp_path: Path) -> None:
    fake = FakeBingX()
    fake.set_price(S, D(100))
    db = tmp_path / "state.db"

    first = make_fake_gateway(fake, stop_ids=PersistentStopIds(store_at(db), lambda: 1))
    first.submit_market_order(OrderRequest("hf-1", S, "BUY", D(2), False))
    first.place_stop(ExchangeStop(S, "LONG", D(95), D(2)))

    fake.set_price(S, D(90))  # the stop fires while "the app is down"

    second = make_fake_gateway(fake, stop_ids=PersistentStopIds(store_at(db), lambda: 2))
    assert second.net_position(S) == 0
    fill = second.pop_stop_fill(S)
    assert fill is not None and fill.quantity == D(2) and fill.price == D(90)
    assert second.pop_stop_fill(S) is None  # consumed once


def test_without_a_persistent_mapping_a_restart_forgets_the_stop(tmp_path: Path) -> None:
    fake = FakeBingX()
    fake.set_price(S, D(100))
    first = make_fake_gateway(fake)
    first.submit_market_order(OrderRequest("hf-1", S, "BUY", D(2), False))
    first.place_stop(ExchangeStop(S, "LONG", D(95), D(2)))
    fake.set_price(S, D(90))
    assert make_fake_gateway(fake).pop_stop_fill(S) is None
