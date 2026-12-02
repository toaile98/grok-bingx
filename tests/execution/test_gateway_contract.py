"""The same behaviour checks run against the simulator and against the BingX adapter.

The BingX side talks to ``FakeBingX`` through the real signing and HTTP code. The fake follows
BingX's documented shapes, not observed VST behaviour (see tests/execution/fake_bingx.py), so a
pass here proves the adapter honours the gateway contract, not that VST behaves like the fake.
"""

from __future__ import annotations

import contextlib
from decimal import Decimal
from typing import Any

import httpx
import pytest

from hedge_fund.exchange.bingx_vst_trading import BingXVSTTradingApi
from hedge_fund.exchange.signed_http import SignedHTTP
from hedge_fund.execution.bingx_gateway import BingXVSTGateway
from hedge_fund.execution.gateway import (
    ExchangeGateway,
    GatewayRejectedError,
    GatewayTimeoutError,
    OrderRequest,
)
from hedge_fund.execution.simulator import SimulatedExchange
from hedge_fund.portfolio.netting import ExchangeStop
from tests.execution.fake_bingx import FakeBingX

D = Decimal
S = "BTC-USDT"


class Backend:
    """A gateway plus the controls both implementations share."""

    def __init__(self, gateway: ExchangeGateway, controls: Any) -> None:
        self.gateway = gateway
        self.controls = controls


def make_fake_gateway(fake: FakeBingX, **options: Any) -> BingXVSTGateway:
    http = SignedHTTP(
        "key",
        "secret",
        httpx.MockTransport(fake),
        clock_ms=lambda: fake.now_ms,
        min_interval_s=0.0,
        read_attempts=1,  # read retries are covered in test_signed_http; here a timeout is final
    )
    api = BingXVSTTradingApi("key", "secret", http=http, permit_writes=True)
    return BingXVSTGateway(api, clock_ms=lambda: fake.now_ms, **options)


@pytest.fixture(params=["simulator", "bingx_adapter"])
def backend(request: pytest.FixtureRequest) -> Backend:
    if request.param == "simulator":
        sim = SimulatedExchange()
        sim.set_price(S, D(100))
        return Backend(sim, sim)
    fake = FakeBingX()
    fake.set_price(S, D(100))
    return Backend(make_fake_gateway(fake), fake)


def order(cid: str, side: str, qty: str, reduce_only: bool = False) -> OrderRequest:
    return OrderRequest(cid, S, side, D(qty), reduce_only)  # type: ignore[arg-type]


def test_a_market_order_fills_and_reports_cumulative_state(backend: Backend) -> None:
    result = backend.gateway.submit_market_order(order("hf-1", "BUY", "2"))
    assert result.status == "FILLED"
    assert result.filled_quantity == D(2)
    assert result.avg_price > D(100)  # adverse slippage on a buy
    assert result.fee > 0
    assert result.client_order_id == "hf-1"
    assert backend.gateway.net_position(S) == D(2)
    again = backend.gateway.query_order(S, "hf-1")
    assert again is not None
    assert (again.status, again.filled_quantity, again.avg_price, again.fee) == (
        result.status,
        result.filled_quantity,
        result.avg_price,
        result.fee,
    )


def test_a_sell_opens_a_short_with_a_negative_position(backend: Backend) -> None:
    backend.gateway.submit_market_order(order("hf-1", "SELL", "3"))
    assert backend.gateway.net_position(S) == D(-3)


def test_a_rejected_order_leaves_nothing_behind(backend: Backend) -> None:
    backend.controls.submit_script = ["reject"]
    with pytest.raises(GatewayRejectedError):
        backend.gateway.submit_market_order(order("hf-1", "BUY", "1"))
    assert backend.gateway.net_position(S) == 0


def test_a_lost_order_is_unknown_and_a_later_query_finds_nothing(backend: Backend) -> None:
    backend.controls.submit_script = ["lost"]
    with pytest.raises(GatewayTimeoutError):
        backend.gateway.submit_market_order(order("hf-1", "BUY", "1"))
    assert backend.gateway.query_order(S, "hf-1") is None
    assert backend.gateway.net_position(S) == 0


def test_an_executed_order_with_a_lost_reply_is_found_by_query(backend: Backend) -> None:
    backend.controls.submit_script = ["executed_but_lost"]
    with pytest.raises(GatewayTimeoutError):
        backend.gateway.submit_market_order(order("hf-1", "BUY", "1"))
    found = backend.gateway.query_order(S, "hf-1")
    assert found is not None and found.status == "FILLED" and found.filled_quantity == D(1)
    assert backend.gateway.net_position(S) == D(1)


def test_a_query_timeout_is_unknown_not_missing(backend: Backend) -> None:
    backend.gateway.submit_market_order(order("hf-1", "BUY", "1"))
    backend.controls.query_timeouts = 1
    with pytest.raises(GatewayTimeoutError):
        backend.gateway.query_order(S, "hf-1")


def test_reusing_a_client_order_id_never_creates_a_second_order(backend: Backend) -> None:
    # The simulator refuses a repeated id; VST (observed) hands back the original order. Either is
    # safe. What must never happen is a second execution.
    backend.gateway.submit_market_order(order("hf-1", "BUY", "1"))
    with contextlib.suppress(GatewayRejectedError, GatewayTimeoutError):
        again = backend.gateway.submit_market_order(order("hf-1", "BUY", "1"))
        assert again.exchange_order_id == backend.gateway.query_order(S, "hf-1").exchange_order_id  # type: ignore[union-attr]
    assert backend.gateway.net_position(S) == D(1)


def test_a_reduce_only_order_can_never_open_or_flip_a_position(backend: Backend) -> None:
    # With no position the simulator and VST may say no differently; the position must stay 0.
    with contextlib.suppress(GatewayRejectedError):
        backend.gateway.submit_market_order(order("hf-1", "SELL", "1", reduce_only=True))
    assert backend.gateway.net_position(S) == 0
    backend.gateway.submit_market_order(order("hf-2", "BUY", "2"))
    # Too large: the simulator rejects, VST (observed) clips it to the position. Both are safe.
    with contextlib.suppress(GatewayRejectedError):
        backend.gateway.submit_market_order(order("hf-3", "SELL", "5", reduce_only=True))
    assert backend.gateway.net_position(S) in (D(0), D(2))
    if backend.gateway.net_position(S) == D(2):
        closing = backend.gateway.submit_market_order(order("hf-4", "SELL", "2", reduce_only=True))
        assert closing.status == "FILLED" and backend.gateway.net_position(S) == 0


def test_partial_fills_are_cumulative_and_cancel_keeps_what_was_filled(backend: Backend) -> None:
    backend.controls.submit_script = ["partial:0.5"]
    first = backend.gateway.submit_market_order(order("hf-1", "BUY", "4"))
    assert first.status == "PARTIAL" and first.filled_quantity == D(2)
    backend.controls.fill_rest("hf-1")
    done = backend.gateway.query_order(S, "hf-1")
    assert done is not None and done.status == "FILLED" and done.filled_quantity == D(4)

    backend.controls.submit_script = ["partial:0.25"]
    second = backend.gateway.submit_market_order(order("hf-2", "BUY", "4"))
    assert second.filled_quantity == D(1)
    canceled = backend.gateway.cancel_order(S, "hf-2")
    assert canceled.status == "TERMINAL" and canceled.filled_quantity == D(1)
    assert backend.gateway.net_position(S) == D(5)


def test_the_exchange_stop_can_be_placed_read_replaced_and_cancelled(backend: Backend) -> None:
    backend.gateway.submit_market_order(order("hf-1", "BUY", "2"))
    assert backend.gateway.get_stop(S) is None
    first = ExchangeStop(S, "LONG", D(95))
    backend.gateway.place_stop(first)
    assert backend.gateway.get_stop(S) == first
    second = ExchangeStop(S, "LONG", D(96))
    backend.gateway.replace_stop(first, second)
    assert backend.gateway.get_stop(S) == second
    backend.gateway.cancel_stop(S)
    assert backend.gateway.get_stop(S) is None


def test_a_failed_replace_leaves_the_old_stop_in_force(backend: Backend) -> None:
    backend.gateway.submit_market_order(order("hf-1", "BUY", "2"))
    old = ExchangeStop(S, "LONG", D(95))
    backend.gateway.place_stop(old)
    backend.controls.stop_place_failures = 1
    with pytest.raises(GatewayRejectedError):
        backend.gateway.replace_stop(old, ExchangeStop(S, "LONG", D(96)))
    assert backend.gateway.get_stop(S) == old


def test_replacing_a_stop_that_is_not_in_force_is_refused(backend: Backend) -> None:
    backend.gateway.submit_market_order(order("hf-1", "BUY", "2"))
    backend.gateway.place_stop(ExchangeStop(S, "LONG", D(95)))
    with pytest.raises(GatewayRejectedError):
        backend.gateway.replace_stop(ExchangeStop(S, "LONG", D(90)), ExchangeStop(S, "LONG", D(96)))
    assert backend.gateway.get_stop(S) == ExchangeStop(S, "LONG", D(95))


def test_a_short_position_gets_a_short_stop(backend: Backend) -> None:
    backend.gateway.submit_market_order(order("hf-1", "SELL", "2"))
    stop = ExchangeStop(S, "SHORT", D(105))
    backend.gateway.place_stop(stop)
    assert backend.gateway.get_stop(S) == stop


def test_a_stop_that_fires_flattens_the_position_and_is_reported_once(backend: Backend) -> None:
    backend.gateway.submit_market_order(order("hf-1", "BUY", "2"))
    backend.gateway.place_stop(ExchangeStop(S, "LONG", D(95)))
    assert backend.gateway.pop_stop_fill(S) is None
    backend.controls.set_price(S, D(94), time_ms=1_700_000_005_000)
    assert backend.gateway.net_position(S) == 0
    fill = backend.gateway.pop_stop_fill(S)
    assert fill is not None
    assert fill.symbol == S and fill.quantity == D(2) and fill.fee > 0
    assert fill.price == D(94)
    assert backend.gateway.pop_stop_fill(S) is None
