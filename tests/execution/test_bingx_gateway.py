"""BingX adapter behaviour that the shared contract does not cover: request shapes, the write
allowlist, and how each kind of failure is classified (rejected versus unknown)."""

from __future__ import annotations

from collections.abc import Callable
from decimal import Decimal
from typing import Any

import httpx
import pytest

from hedge_fund.exchange.bingx_vst_trading import (
    ALLOWED_CALLS,
    BingXVSTTradingApi,
    TradingViolationError,
    plain,
)
from hedge_fund.exchange.signed_http import SignedHTTP
from hedge_fund.execution.bingx_gateway import BingXVSTGateway
from hedge_fund.execution.gateway import (
    GatewayRejectedError,
    GatewayTimeoutError,
    OrderRequest,
)
from hedge_fund.portfolio.netting import ExchangeStop
from tests.execution.fake_bingx import FakeBingX
from tests.execution.test_gateway_contract import make_fake_gateway

D = Decimal
S = "BTC-USDT"


def api_with(handler: Callable[[httpx.Request], httpx.Response], *, writes: bool = True) -> Any:
    http = SignedHTTP(
        "key",
        "secret",
        httpx.MockTransport(handler),
        clock_ms=lambda: 1000,
        min_interval_s=0.0,
        read_attempts=1,
    )
    return BingXVSTTradingApi("key", "secret", http=http, permit_writes=writes)


def api_error(code: int, msg: str = "x") -> httpx.Response:
    return httpx.Response(200, json={"code": code, "msg": msg, "data": None})


def order(
    cid: str = "hf-1", side: str = "BUY", qty: str = "1", reduce: bool = False
) -> OrderRequest:
    return OrderRequest(cid, S, side, D(qty), reduce)  # type: ignore[arg-type]


# --------------------------------------------------------------------------- the write boundary
def test_writes_are_off_unless_explicitly_permitted() -> None:
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return api_error(0)

    api = api_with(handler, writes=False)
    assert not api.writes_permitted
    with pytest.raises(TradingViolationError):
        api.place_market_order(S, "BUY", D(1), "hf-1", reduce_only=False)
    with pytest.raises(TradingViolationError):
        api.cancel_order(S, client_order_id="hf-1")
    assert seen == []  # nothing left the process


def test_the_allowlist_is_exactly_orders_stop_replace_open_orders_and_positions() -> None:
    assert {(m, p.rsplit("/", 1)[-1]) for m, p in ALLOWED_CALLS} == {
        ("POST", "order"),
        ("POST", "cancelReplace"),
        ("DELETE", "order"),
        ("GET", "order"),
        ("GET", "openOrders"),
        ("GET", "positions"),
    }


def test_only_market_and_close_position_stop_orders_can_be_built() -> None:
    fake = FakeBingX()
    fake.set_price(S, D(100))
    gateway = make_fake_gateway(fake)
    gateway.submit_market_order(order(qty="2"))
    gateway.place_stop(ExchangeStop(S, "LONG", D(95)))
    sent = [params for method, _, params in fake.requests if method == "POST"]
    assert {p["type"] for p in sent} == {"MARKET", "STOP_MARKET"}
    assert all(p["positionSide"] == "BOTH" for p in sent)  # One-way (D-2)
    forbidden = {"leverage", "marginType", "stopLoss", "takeProfit", "price", "timeInForce"}
    assert all(not forbidden & p.keys() for p in sent)
    market, stop = sent
    assert "reduceOnly" not in market  # only sent when it is true
    assert stop["closePosition"] == "true" and "reduceOnly" not in stop


def test_reduce_only_is_sent_only_when_requested() -> None:
    fake = FakeBingX()
    fake.set_price(S, D(100))
    gateway = make_fake_gateway(fake)
    gateway.submit_market_order(order("hf-1", "BUY", "2"))
    gateway.submit_market_order(order("hf-2", "SELL", "2", reduce=True))
    posts = [p for method, _, p in fake.requests if method == "POST"]
    assert "reduceOnly" not in posts[0] and posts[1]["reduceOnly"] == "true"


@pytest.mark.parametrize("symbol", ["btc-usdt", "BTCUSDT", "BTC-USDT-X", "", "BTC-USDT&x=1"])
def test_odd_symbols_are_refused_before_sending(symbol: str) -> None:
    api = api_with(lambda r: api_error(0))
    with pytest.raises(TradingViolationError):
        api.place_market_order(symbol, "BUY", D(1), "hf-1", reduce_only=False)


@pytest.mark.parametrize("client_id", ["", "HF-1", "x" * 41, "hf 1", "hf&1"])
def test_odd_client_order_ids_are_refused_before_sending(client_id: str) -> None:
    api = api_with(lambda r: api_error(0))
    with pytest.raises(TradingViolationError):
        api.place_market_order(S, "BUY", D(1), client_id, reduce_only=False)


def test_quantities_are_sent_in_plain_notation() -> None:
    assert plain(D("0.0001")) == "0.0001"
    assert plain(D("1E-4")) == "0.0001"
    assert plain(D("5.3180")) == "5.318"
    assert plain(D("1E+2")) == "100"
    with pytest.raises(TradingViolationError):
        plain(D("NaN"))


def test_no_credentials_means_no_client() -> None:
    with pytest.raises(ValueError, match="API key and secret"):
        BingXVSTTradingApi("", "secret")


# ------------------------------------------------------------------------- failure classification
@pytest.mark.parametrize("code", [100500, 101481, 109500, 110500])
def test_codes_that_may_have_executed_make_the_order_unknown(code: int) -> None:
    gateway = BingXVSTGateway(api_with(lambda r: api_error(code)))
    with pytest.raises(GatewayTimeoutError):
        gateway.submit_market_order(order())


@pytest.mark.parametrize("code", [101204, 101400, 101415, 109400, 110400, 100004])
def test_codes_that_mean_not_accepted_are_rejections(code: int) -> None:
    gateway = BingXVSTGateway(api_with(lambda r: api_error(code)))
    with pytest.raises(GatewayRejectedError):
        gateway.submit_market_order(order())


def test_a_transport_failure_after_sending_is_unknown_and_is_not_retried() -> None:
    calls: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(request.method)
        raise httpx.ReadTimeout("slow", request=request)

    gateway = BingXVSTGateway(api_with(handler))
    with pytest.raises(GatewayTimeoutError):
        gateway.submit_market_order(order())
    assert calls == ["POST"]


@pytest.mark.parametrize(
    ("status", "expected"), [(502, GatewayTimeoutError), (400, GatewayRejectedError)]
)
def test_http_errors_are_classified_by_status(status: int, expected: type[Exception]) -> None:
    gateway = BingXVSTGateway(api_with(lambda r: httpx.Response(status)))
    with pytest.raises(expected):
        gateway.submit_market_order(order())


def test_an_order_that_was_accepted_but_cannot_be_read_back_is_unknown_not_filled() -> None:
    fake = FakeBingX()
    fake.set_price(S, D(100))
    gateway = make_fake_gateway(fake)
    fake.query_timeouts = 1
    with pytest.raises(GatewayTimeoutError):
        gateway.submit_market_order(order(qty="2"))
    assert fake.positions[S] == D(2)  # it did execute; the manager must find that by query
    found = gateway.query_order(S, "hf-1")
    assert found is not None and found.filled_quantity == D(2)


def test_an_unrecognised_lookup_error_is_unknown_never_not_found() -> None:
    gateway = BingXVSTGateway(api_with(lambda r: api_error(999999, "who knows")))
    with pytest.raises(GatewayTimeoutError):
        gateway.query_order(S, "hf-1")
    # 109421 is also documented as "this endpoint cannot show the order in its state": only the
    # observed message "order not exist" means not found
    ambiguous = BingXVSTGateway(api_with(lambda r: api_error(109421, "status is not PENDING")))
    with pytest.raises(GatewayTimeoutError):
        ambiguous.query_order(S, "hf-1")
    fake = FakeBingX()
    assert make_fake_gateway(fake).query_order(S, "hf-nope") is None  # observed wording
    unconfigured = make_fake_gateway(fake, not_found_codes=frozenset())
    with pytest.raises(GatewayTimeoutError):
        unconfigured.query_order(S, "hf-nope")


def test_a_filled_order_without_a_fee_or_price_is_unknown_not_guessed() -> None:
    def handler_for(row: dict[str, object]) -> Callable[[httpx.Request], httpx.Response]:
        def handler(request: httpx.Request) -> httpx.Response:
            return httpx.Response(200, json={"code": 0, "msg": "", "data": {"order": row}})

        return handler

    base = {"clientOrderId": "hf-1", "status": "FILLED", "executedQty": "1", "avgPrice": "100"}
    no_fee = BingXVSTGateway(api_with(handler_for(base)))
    with pytest.raises(GatewayTimeoutError, match="fee"):
        no_fee.query_order(S, "hf-1")
    no_price = BingXVSTGateway(
        api_with(handler_for({**base, "avgPrice": "0", "commission": "-0.05"}))
    )
    with pytest.raises(GatewayTimeoutError, match="price"):
        no_price.query_order(S, "hf-1")
    other = BingXVSTGateway(
        api_with(handler_for({**base, "clientOrderId": "hf-9", "commission": "-0.05"}))
    )
    with pytest.raises(GatewayTimeoutError, match="different order"):
        other.query_order(S, "hf-1")


def test_documented_status_spellings_are_understood() -> None:
    def handler_for(status: str) -> Callable[[httpx.Request], httpx.Response]:
        row = {"clientOrderId": "hf-1", "status": status, "executedQty": "0", "avgPrice": "0"}
        return lambda r: httpx.Response(200, json={"code": 0, "msg": "", "data": {"order": row}})

    expected = {
        "NEW": "OPEN",
        "PENDING": "OPEN",
        "CANCELLED": "TERMINAL",
        "FAILED": "TERMINAL",
        "SOMETHING": "UNKNOWN",
    }
    for status, kind in expected.items():
        result = BingXVSTGateway(api_with(handler_for(status))).query_order(S, "hf-1")
        assert result is not None and result.status == kind


# --------------------------------------------------------------------------------------- stops
def long_position_gateway() -> tuple[FakeBingX, BingXVSTGateway]:
    fake = FakeBingX()
    fake.set_price(S, D(100))
    gateway = make_fake_gateway(fake)
    gateway.submit_market_order(order(qty="2"))
    return fake, gateway


def test_a_stop_needs_a_position_on_the_matching_side() -> None:
    fake = FakeBingX()
    fake.set_price(S, D(100))
    gateway = make_fake_gateway(fake)
    with pytest.raises(GatewayRejectedError):
        gateway.place_stop(ExchangeStop(S, "LONG", D(95)))  # flat
    gateway.submit_market_order(order(qty="2"))
    with pytest.raises(GatewayRejectedError):
        gateway.place_stop(ExchangeStop(S, "SHORT", D(105)))  # wrong side
    assert not [p for m, _, p in fake.requests if m == "POST" and p["type"] == "STOP_MARKET"]


def test_the_stop_covers_the_whole_net_position() -> None:
    fake, gateway = long_position_gateway()
    gateway.place_stop(ExchangeStop(S, "LONG", D(95)))
    stop = next(p for m, _, p in fake.requests if m == "POST" and p["type"] == "STOP_MARKET")
    assert stop["side"] == "SELL" and stop["quantity"] == "2" and stop["stopPrice"] == "95"


def test_a_second_stop_is_refused_and_two_stops_are_never_guessed_between() -> None:
    fake, gateway = long_position_gateway()
    gateway.place_stop(ExchangeStop(S, "LONG", D(95)))
    with pytest.raises(GatewayRejectedError):
        gateway.place_stop(ExchangeStop(S, "LONG", D(96)))
    # someone (or a half-failed operation) leaves two stops on the exchange
    fake._new_order("", S, "SELL", "STOP_MARKET", D(2)).stop_price = D(90)
    with pytest.raises(GatewayRejectedError, match="2 stop orders"):
        gateway.get_stop(S)
    with pytest.raises(GatewayRejectedError):
        gateway.replace_stop(ExchangeStop(S, "LONG", D(95)), ExchangeStop(S, "LONG", D(96)))


def test_vst_allows_one_stop_per_position_so_replace_uses_cancel_and_replace() -> None:
    fake, gateway = long_position_gateway()
    old, new = ExchangeStop(S, "LONG", D(95)), ExchangeStop(S, "LONG", D(96))
    gateway.place_stop(old)
    gateway.replace_stop(old, new)
    routes = [(m, p.rsplit("/", 1)[-1]) for m, p, _ in fake.requests if m in ("POST", "DELETE")]
    assert ("POST", "cancelReplace") in routes and ("DELETE", "order") not in routes
    sent = next(p for _, path, p in fake.requests if path.endswith("cancelReplace"))
    assert sent["cancelReplaceMode"] == "STOP_ON_FAILURE" and sent["closePosition"] == "true"
    assert sent["type"] == "STOP_MARKET" and sent["stopPrice"] == "96" and sent["quantity"] == "2"
    assert gateway.get_stop(S) == new


@pytest.mark.parametrize("script", ["reject", "lost"])
def test_a_replace_that_did_not_happen_is_reported_and_the_old_stop_stays(script: str) -> None:
    fake, gateway = long_position_gateway()
    old = ExchangeStop(S, "LONG", D(95))
    gateway.place_stop(old)
    fake.replace_script = [script]
    with pytest.raises(GatewayRejectedError, match="did not happen"):
        gateway.replace_stop(old, ExchangeStop(S, "LONG", D(96)))
    assert gateway.get_stop(S) == old


def test_a_replace_refused_inside_a_code_zero_reply_is_a_rejection_that_keeps_the_reason() -> None:
    """Regression for the BTC stop replace of 2026-12-03: no exception, the old stop stayed, and
    the reason was lost because the reply's result fields were never read."""
    fake, gateway = long_position_gateway()
    old = ExchangeStop(S, "LONG", D(95))
    gateway.place_stop(old)
    fake.replace_script = ["refused_in_body"]
    with pytest.raises(GatewayRejectedError, match="did not happen") as info:
        gateway.replace_stop(old, ExchangeStop(S, "LONG", D(96)))
    assert "scripted replace refusal" in str(info.value)
    assert gateway.get_stop(S) == old


def test_a_replace_that_cancelled_but_did_not_place_is_never_called_success() -> None:
    fake, gateway = long_position_gateway()
    old = ExchangeStop(S, "LONG", D(95))
    gateway.place_stop(old)
    fake.replace_script = ["cancel_only"]  # the worst case: the position is left without a stop
    with pytest.raises(GatewayRejectedError, match="0 stop orders"):
        gateway.replace_stop(old, ExchangeStop(S, "LONG", D(96)))
    assert gateway.get_stop(S) is None  # the manager sees no stop and blocks entries until placed
    gateway.place_stop(ExchangeStop(S, "LONG", D(96)))
    assert gateway.get_stop(S) == ExchangeStop(S, "LONG", D(96))


def test_a_replace_whose_result_cannot_be_read_back_is_unknown() -> None:
    fake, gateway = long_position_gateway()
    old = ExchangeStop(S, "LONG", D(95))
    gateway.place_stop(old)
    calls = {"open_orders": 0}

    def flaky(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("openOrders"):
            calls["open_orders"] += 1
            if calls["open_orders"] == 2:  # the read-back after the replace
                raise httpx.ReadTimeout("slow", request=request)
        return fake(request)

    http = SignedHTTP(
        "key",
        "secret",
        httpx.MockTransport(flaky),
        clock_ms=lambda: fake.now_ms,
        min_interval_s=0.0,
        read_attempts=1,
    )
    guarded = BingXVSTGateway(BingXVSTTradingApi("key", "secret", http=http, permit_writes=True))
    with pytest.raises(GatewayTimeoutError):
        guarded.replace_stop(old, ExchangeStop(S, "LONG", D(96)))


def test_stop_fill_is_not_reported_while_the_stop_is_still_waiting() -> None:
    fake, gateway = long_position_gateway()
    gateway.place_stop(ExchangeStop(S, "LONG", D(95)))
    fake.set_price(S, D(97))
    assert gateway.pop_stop_fill(S) is None
    assert gateway.get_stop(S) == ExchangeStop(S, "LONG", D(95))


def test_a_stop_fill_is_unknown_after_a_restart_because_the_stop_id_is_in_memory_only() -> None:
    fake, gateway = long_position_gateway()
    gateway.place_stop(ExchangeStop(S, "LONG", D(95)))
    fake.set_price(S, D(94))
    restarted = make_fake_gateway(fake)
    assert restarted.net_position(S) == 0
    assert restarted.pop_stop_fill(S) is None  # Sprint 10 persists the id; until then: block


def test_position_rows_are_read_in_both_documented_styles() -> None:
    def positions(rows: list[dict[str, str]]) -> BingXVSTGateway:
        return BingXVSTGateway(
            api_with(lambda r: httpx.Response(200, json={"code": 0, "msg": "", "data": rows}))
        )

    row = {"symbol": S}
    assert positions([{**row, "positionSide": "LONG", "positionAmt": "2"}]).net_position(S) == D(2)
    assert positions([{**row, "positionSide": "SHORT", "positionAmt": "2"}]).net_position(S) == D(
        -2
    )
    assert positions([{**row, "positionSide": "BOTH", "positionAmt": "-3"}]).net_position(S) == D(
        -3
    )
    assert positions([]).net_position(S) == 0
    with pytest.raises(GatewayTimeoutError):
        positions([{**row, "positionSide": "???", "positionAmt": "1"}]).net_position(S)


def test_other_symbols_in_the_response_are_ignored() -> None:
    rows = [
        {"symbol": "ETH-USDT", "positionSide": "LONG", "positionAmt": "5.318"},
        {"symbol": S, "positionSide": "SHORT", "positionAmt": "1"},
    ]
    gateway = BingXVSTGateway(
        api_with(lambda r: httpx.Response(200, json={"code": 0, "msg": "", "data": rows}))
    )
    assert gateway.net_position(S) == D(-1)
