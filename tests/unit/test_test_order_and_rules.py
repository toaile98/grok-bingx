from urllib.parse import parse_qsl, urlsplit

import httpx

from hedge_fund.exchange.bingx_readonly_account import BingXVSTReadOnlyAccount
from hedge_fund.exchange.bingx_rest import BingXVSTClient
from hedge_fund.exchange.bingx_test_order import TEST_ORDER_PATH, BingXVSTTestOrderValidator
from hedge_fund.exchange.signing import build_query, sign_query


def test_open_orders_unwraps_orders_key() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"code": 0, "data": {"orders": [{"orderId": "1"}]}})

    account = BingXVSTReadOnlyAccount("k", "s", httpx.MockTransport(handler), lambda: 1)
    assert account.open_orders() == [{"orderId": "1"}]


def test_open_orders_accepts_bare_array() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"code": 0, "data": []})

    account = BingXVSTReadOnlyAccount("k", "s", httpx.MockTransport(handler), lambda: 1)
    assert account.open_orders() == []


def test_trading_rules_sends_timestamp_and_no_signature() -> None:
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(200, json={"code": 0, "data": {"minSizeUsd": "2.0"}})

    client = BingXVSTClient(httpx.MockTransport(handler))
    assert client.trading_rules("BTC-USDT", 1234) == {"minSizeUsd": "2.0"}
    params = dict(parse_qsl(urlsplit(str(seen[0].url)).query))
    assert params == {"symbol": "BTC-USDT", "timestamp": "1234"}
    assert "X-BX-APIKEY" not in seen[0].headers


def test_test_order_posts_only_to_test_path_with_valid_signature() -> None:
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(200, json={"code": 0, "data": {"ok": True}})

    order = {"symbol": "BTC-USDT", "side": "BUY", "type": "LIMIT", "quantity": "0.0001"}
    validator = BingXVSTTestOrderValidator(
        "the-key", "the-secret", httpx.MockTransport(handler), lambda: 77
    )
    assert validator.validate(order) == {"ok": True}

    request = seen[0]
    assert request.method == "POST"
    assert urlsplit(str(request.url)).path == TEST_ORDER_PATH
    assert TEST_ORDER_PATH.endswith("/trade/order/test")
    assert request.headers["X-BX-APIKEY"] == "the-key"
    params = dict(parse_qsl(urlsplit(str(request.url)).query))
    signature = params.pop("signature")
    assert params == {**order, "timestamp": "77", "recvWindow": "5000"}
    assert signature == sign_query("the-secret", build_query(params))


def test_test_order_validator_refuses_empty_credentials() -> None:
    try:
        BingXVSTTestOrderValidator("", "secret")
    except ValueError:
        return
    raise AssertionError("empty API key must be refused")
