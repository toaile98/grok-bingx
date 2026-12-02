import json
import os
from decimal import Decimal
from pathlib import Path

import httpx
import pytest

from hedge_fund.exchange.bingx_rest import BingXAPIError, BingXVSTClient

FIXTURES = Path(__file__).resolve().parents[1] / "fixtures" / "bingx_vst"


def _fixture(name: str) -> dict[str, object]:
    return json.loads((FIXTURES / name).read_text(encoding="utf-8"))  # type: ignore[no-any-return]


def _client_for(
    responses: dict[str, dict[str, object]],
) -> tuple[BingXVSTClient, list[httpx.Request]]:
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        for key, body in responses.items():
            if request.url.path == key:
                return httpx.Response(200, json=body)
        return httpx.Response(404, json={"code": 404, "msg": "no fixture", "data": {}})

    return BingXVSTClient(httpx.MockTransport(handler)), seen


def test_server_time_parses_fixture() -> None:
    client, seen = _client_for({"/openApi/swap/v2/server/time": _fixture("server_time.json")})
    assert client.server_time_ms() > 1_700_000_000_000
    assert seen[0].url.host == "open-api-vst.bingx.com"
    assert seen[0].method == "GET"


def test_contract_spec_parses_with_decimal_precision() -> None:
    client, _ = _client_for(
        {"/openApi/swap/v2/quote/contracts": _fixture("contracts_btc_usdt.json")}
    )
    (btc,) = client.contracts("BTC-USDT")
    assert btc.symbol == "BTC-USDT"
    assert btc.min_quantity == Decimal("0.0001")
    assert btc.min_notional_usdt == Decimal("2")
    assert btc.taker_fee_rate == Decimal("0.0005")
    assert btc.maker_fee_rate == Decimal("0.0002")
    assert btc.api_open_allowed is True and btc.api_close_allowed is True
    assert btc.status == 1
    assert isinstance(btc.min_quantity, Decimal)


def test_klines_are_decimal_and_ordered_fields() -> None:
    client, seen = _client_for(
        {"/openApi/swap/v3/quote/klines": _fixture("klines_btc_usdt_1h.json")}
    )
    candles = client.klines("BTC-USDT", "1h", limit=2)
    assert len(candles) == 2
    assert all(isinstance(c.close, Decimal) for c in candles)
    assert seen[0].url.params["interval"] == "1h"
    assert candles[0].high >= candles[0].low


def test_funding_and_ticker_parse() -> None:
    client, _ = _client_for(
        {
            "/openApi/swap/v2/quote/fundingRate": _fixture("funding_rate_btc_usdt.json"),
            "/openApi/swap/v2/quote/ticker": _fixture("ticker_btc_usdt.json"),
        }
    )
    rates = client.funding_rates("BTC-USDT", limit=2)
    assert rates[0].funding_rate == Decimal("0.000049")
    ticker = client.ticker("BTC-USDT")
    assert ticker.last_price > 0


def test_nonzero_envelope_code_raises() -> None:
    client, _ = _client_for(
        {"/openApi/swap/v2/server/time": {"code": 109400, "msg": "Invalid parameters", "data": {}}}
    )
    with pytest.raises(BingXAPIError) as exc:
        client.server_time_ms()
    assert exc.value.code == 109400


def test_malformed_envelope_raises() -> None:
    client, _ = _client_for({"/openApi/swap/v2/server/time": {"unexpected": True}})
    with pytest.raises(BingXAPIError):
        client.server_time_ms()


def test_client_has_no_base_url_parameter() -> None:
    import inspect

    assert "base_url" not in inspect.signature(BingXVSTClient.__init__).parameters


@pytest.mark.skipif(
    os.environ.get("HEDGE_FUND_LIVE_VST_TESTS") != "1",
    reason="live network test; set HEDGE_FUND_LIVE_VST_TESTS=1 to run (public endpoints only)",
)
def test_live_vst_public_endpoints() -> None:
    with BingXVSTClient() as client:
        assert client.server_time_ms() > 0
        (btc,) = client.contracts("BTC-USDT")
        assert btc.currency == "USDT"
        assert client.klines("BTC-USDT", "1h", limit=2)


def test_empty_window_null_data_is_empty_list_not_crash() -> None:
    # Observed on VST 2026-12-02: a window with no settlements returns {"code":0,"data":null}.
    null_body = {"code": 0, "msg": "", "data": None}
    client, _ = _client_for({"/openApi/swap/v2/quote/fundingRate": null_body})
    assert client.funding_rates_range("BTC-USDT", 1, 2) == []
    assert client.funding_history("BTC-USDT", 0, 3600_000) == []
