"""The gateway reads the responses recorded from the real VST (docs/evidence/*.json).

These are the only tests here whose inputs are not invented: they replay what the exchange
actually returned on 2026-12-02 during scripts/verify_vst_orders.py runs.
"""

from __future__ import annotations

import json
from decimal import Decimal
from pathlib import Path
from typing import Any

import httpx
import pytest

from hedge_fund.exchange.bingx_vst_trading import BingXVSTTradingApi
from hedge_fund.exchange.signed_http import SignedHTTP
from hedge_fund.execution.bingx_gateway import BingXVSTGateway
from hedge_fund.execution.gateway import GatewayRejectedError, OrderRequest
from hedge_fund.portfolio.netting import ExchangeStop

D = Decimal
S = "BTC-USDT"
EVIDENCE = Path(__file__).resolve().parents[2] / "docs" / "evidence"


def recorded(name: str) -> dict[str, Any]:
    for file in sorted(EVIDENCE.glob("orders*.json")):
        for step in json.loads(file.read_text(encoding="utf-8"))["steps"]:
            if step["step"] == name:
                return dict(step)
    raise AssertionError(f"no recorded step {name!r}")


def replaying(*answers: dict[str, Any]) -> BingXVSTGateway:
    """A gateway whose HTTP layer answers with the recorded steps, in order."""
    queue = list(answers)

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/server/time"):  # 109400 triggers one clock re-sync
            return httpx.Response(200, json={"code": 0, "msg": "", "data": {"serverTime": 1000}})
        step = queue.pop(0)
        if "error" in step:
            error = step["error"]
            body = {"code": error["code"], "msg": error["msg"], "data": None}
        else:
            body = {"code": 0, "msg": "", "data": step["response"]}
        return httpx.Response(200, json=body)

    http = SignedHTTP(
        "key",
        "secret",
        httpx.MockTransport(handler),
        clock_ms=lambda: 1000,
        min_interval_s=0.0,
        read_attempts=1,
    )
    api = BingXVSTTradingApi("key", "secret", http=http, permit_writes=True)
    return BingXVSTGateway(api)


def client_id_of(step: dict[str, Any]) -> str:
    return str(step["response"]["order"]["clientOrderId"])


def test_a_recorded_filled_market_order_is_read_correctly() -> None:
    step = recorded("rt.query_buy.1")
    result = replaying(step).query_order(S, client_id_of(step))
    assert result is not None
    assert result.status == "FILLED"
    assert result.filled_quantity == D("0.0001")
    assert result.avg_price == D("59850.5")
    assert result.fee == D("0.002993")  # reported as -0.002993 (paid)
    assert result.exchange_order_id == "2128112757325697024"


def test_the_recorded_market_order_is_submitted_and_read_back() -> None:
    placed, queried = recorded("rt.market_buy"), recorded("rt.query_buy.1")
    cid = client_id_of(queried)
    request = OrderRequest(cid, S, "BUY", D("0.0001"), False)
    result = replaying(placed, queried).submit_market_order(request)
    assert (result.status, result.filled_quantity, result.avg_price) == (
        "FILLED",
        D("0.0001"),
        D("59850.5"),
    )


def test_a_repeated_client_id_returned_the_original_order_and_is_read_as_that_order() -> None:
    placed_again, queried = recorded("rt.duplicate_client_id"), recorded("rt.query_buy.1")
    original = recorded("rt.market_buy")["response"]["order"]
    assert placed_again["response"]["order"]["orderId"] == original["orderId"]
    cid = client_id_of(queried)
    request = OrderRequest(cid, S, "BUY", D("0.0001"), False)
    result = replaying(placed_again, queried).submit_market_order(request)
    assert result.exchange_order_id == str(original["orderId"])
    assert result.filled_quantity == D("0.0001")  # one order, not two


def test_an_unknown_client_id_is_recognised_as_not_found() -> None:
    step = recorded("not_found_lookup")
    assert step["error"] == {"code": 109421, "msg": "order not exist"}
    assert replaying(step).query_order(S, "vstv-nothing") is None


def test_a_recorded_stop_row_is_read_as_the_exchange_stop() -> None:
    step = recorded("rt.open_orders_after_stop_1")
    assert replaying(step).get_stop(S) == ExchangeStop(S, "LONG", D("47888.6"))


def test_a_recorded_position_is_read_as_a_signed_net_quantity() -> None:
    assert replaying(recorded("rt.positions")).net_position(S) == D("0.0001")
    assert replaying(recorded("final.positions")).net_position(S) == 0


def test_a_recorded_second_stop_refusal_is_a_rejection() -> None:
    refused = recorded("rt.stop_2_beside_stop_1")
    assert refused["error"]["code"] == 110406
    gateway = replaying(recorded("final.open_orders"), recorded("rt.positions"), refused)
    with pytest.raises(GatewayRejectedError):
        gateway.place_stop(ExchangeStop(S, "LONG", D("47000")))


def test_a_stop_on_the_wrong_side_of_the_market_is_a_rejection_not_an_unknown() -> None:
    refused = recorded("firing.stop_above_market_qty_1_lot")
    assert refused["error"]["code"] == 110411
    gateway = replaying(recorded("final.open_orders"), recorded("firing.positions.1"), refused)
    with pytest.raises(GatewayRejectedError):
        gateway.place_stop(ExchangeStop(S, "LONG", D("61000")))


def test_the_recorded_cancel_replace_is_confirmed_by_reading_the_open_orders() -> None:
    before = recorded("replace.open_orders_before")
    stops = [r for r in before["response"] if r["type"] == "STOP_MARKET"]
    assert len(stops) == 1
    old = ExchangeStop(S, "LONG", D(str(stops[0]["stopPrice"])))
    after = recorded("replace.open_orders_after_1")
    new = ExchangeStop(S, "LONG", D(str(after["response"][0]["stopPrice"])))
    gateway = replaying(
        before, recorded("rt.positions"), recorded("replace.cancel_replace_1"), after
    )
    gateway.replace_stop(old, new)
    assert gateway._stop_ids[S] == str(after["response"][0]["orderId"])  # the new stop's id


def test_a_recorded_stale_replace_is_a_rejection_and_leaves_the_stop_alone() -> None:
    stale = recorded("replace.cancel_replace_with_stale_id")
    assert "order not exist" in stale["error"]["msg"]
    still = recorded("replace.open_orders_after_stale")
    old = ExchangeStop(S, "LONG", D(str(still["response"][0]["stopPrice"])))
    # code 109400 also makes the HTTP layer re-sync the clock and try once more, so it is seen twice
    gateway = replaying(still, recorded("rt.positions"), stale, stale, still)
    with pytest.raises(GatewayRejectedError, match="did not happen"):
        gateway.replace_stop(old, ExchangeStop(S, "LONG", D("40000")))


def test_the_evidence_files_contain_no_credentials() -> None:
    files = list(EVIDENCE.glob("*.json"))
    assert files
    for file in files:
        text = file.read_text(encoding="utf-8").lower()
        assert "signature" not in text and "x-bx-apikey" not in text
