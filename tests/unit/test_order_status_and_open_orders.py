import httpx
import pytest

from hedge_fund.exchange.bingx_readonly_account import BingXVSTReadOnlyAccount
from hedge_fund.exchange.order_status import classify_order_status


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        ("NEW", "OPEN"),
        ("pending", "OPEN"),
        ("PARTIALLY_FILLED", "PARTIAL"),
        ("PARTIALLYFILLED", "PARTIAL"),
        ("FILLED", "FILLED"),
        ("CANCELED", "TERMINAL"),
        ("CANCELLED", "TERMINAL"),
        ("EXPIRED", "TERMINAL"),
        ("REJECTED", "TERMINAL"),
        ("SOMETHING_NEW", "UNKNOWN"),
        ("", "UNKNOWN"),
        (None, "UNKNOWN"),
    ],
)
def test_classify_order_status(value: object, expected: str) -> None:
    assert classify_order_status(value) == expected


def test_unknown_status_is_never_filled_or_terminal() -> None:
    assert classify_order_status("WEIRD") not in {"FILLED", "TERMINAL"}


def test_open_orders_filters_other_symbols_when_symbol_given() -> None:
    body = {
        "code": 0,
        "data": {
            "orders": [
                {"symbol": "BTC-USDT", "orderId": "1"},
                {"symbol": "ETH-USDT", "orderId": "2"},
            ]
        },
    }

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json=body)

    account = BingXVSTReadOnlyAccount("k", "s", httpx.MockTransport(handler), lambda: 1)
    assert account.open_orders("btc-usdt") == [{"symbol": "BTC-USDT", "orderId": "1"}]
    assert len(account.open_orders()) == 2  # no symbol: everything is returned
