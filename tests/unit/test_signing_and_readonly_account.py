import hashlib
import hmac
import inspect
from urllib.parse import parse_qsl, urlsplit

import httpx
import pytest

from hedge_fund.exchange.bingx_readonly_account import (
    READ_ONLY_PATHS,
    BingXVSTReadOnlyAccount,
    ReadOnlyViolationError,
)
from hedge_fund.exchange.bingx_rest import BingXAPIError
from hedge_fund.exchange.signing import SigningError, build_query, sign_query


def test_build_query_sorts_keys_and_joins() -> None:
    assert build_query({"timestamp": "1", "b": "2", "a": "x"}) == "a=x&b=2&timestamp=1"


@pytest.mark.parametrize("bad", ["a&b", "a=b", "a?b", "a#b", "a\nb", "a\rb"])
def test_build_query_rejects_ambiguous_characters(bad: str) -> None:
    with pytest.raises(SigningError):
        build_query({"k": bad})
    with pytest.raises(SigningError):
        build_query({bad: "v"})


def test_sign_query_is_lowercase_hmac_sha256_hex() -> None:
    expected = hmac.new(b"secret", b"a=1&b=2", hashlib.sha256).hexdigest()
    assert sign_query("secret", "a=1&b=2") == expected
    assert expected == expected.lower() and len(expected) == 64


def test_sign_query_refuses_empty_secret() -> None:
    with pytest.raises(SigningError):
        sign_query("", "a=1")


def test_read_only_allowlist_is_exactly_four_gets() -> None:
    assert {
        "/openApi/swap/v3/user/balance",
        "/openApi/swap/v2/user/positions",
        "/openApi/swap/v1/positionSide/dual",
        "/openApi/swap/v2/trade/openOrders",
    } == READ_ONLY_PATHS


def test_account_class_has_no_write_methods() -> None:
    public = {
        name
        for name, member in inspect.getmembers(BingXVSTReadOnlyAccount, inspect.isfunction)
        if not name.startswith("_")
    }
    assert public == {
        "close",
        "sync_server_time",
        "balance",
        "positions",
        "position_mode",
        "open_orders",
    }


def test_off_allowlist_path_is_refused_before_any_request() -> None:
    calls: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(request)
        return httpx.Response(200, json={"code": 0, "data": {}})

    account = BingXVSTReadOnlyAccount("key", "secret", httpx.MockTransport(handler), lambda: 1)
    with pytest.raises(ReadOnlyViolationError):
        account._signed_get("/openApi/swap/v2/trade/order", {"symbol": "BTC-USDT"})
    assert calls == []


def test_signed_request_carries_key_header_and_matching_signature() -> None:
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(200, json={"code": 0, "data": {"ok": True}})

    account = BingXVSTReadOnlyAccount(
        "the-key", "the-secret", httpx.MockTransport(handler), lambda: 1234
    )
    assert account.balance() == {"ok": True}

    request = seen[0]
    assert request.headers["X-BX-APIKEY"] == "the-key"
    params = dict(parse_qsl(urlsplit(str(request.url)).query, keep_blank_values=True))
    signature = params.pop("signature")
    assert params == {"timestamp": "1234", "recvWindow": "5000"}
    unsigned_query = build_query(params)
    assert signature == sign_query("the-secret", unsigned_query)


def test_empty_key_sends_no_header() -> None:
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(200, json={"code": 100413, "msg": "missing key", "data": None})

    account = BingXVSTReadOnlyAccount("", "the-secret", httpx.MockTransport(handler), lambda: 1)
    with pytest.raises(BingXAPIError, match="100413"):
        account.balance()
    assert "X-BX-APIKEY" not in seen[0].headers
