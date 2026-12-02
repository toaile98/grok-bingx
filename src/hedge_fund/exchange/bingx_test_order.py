"""Signed POST to the VST TEST order endpoint only.

BingX documents `/openApi/swap/v2/trade/order/test` as validation that creates no order and
fills nothing. This module is the only place the application sends a POST, and it can reach
exactly one path. It has no method for the real `/trade/order` endpoint, so a real order cannot
be sent through it by mistake.

The documented endpoint does not validate everything the real endpoint validates, so a
successful test is evidence about the request shape, not a guarantee that a real order passes.
"""

from __future__ import annotations

import time
from collections.abc import Callable, Mapping
from typing import Any

import httpx

from hedge_fund.exchange.bingx_rest import _unwrap
from hedge_fund.exchange.environment_guard import VST_PRIMARY_BASE_URL, build_guarded_client
from hedge_fund.exchange.signing import build_query, sign_query

TEST_ORDER_PATH = "/openApi/swap/v2/trade/order/test"
API_KEY_HEADER = "X-BX-APIKEY"


class BingXVSTTestOrderValidator:
    """Validates an order payload against the VST test endpoint. Never places an order."""

    base_url: str = VST_PRIMARY_BASE_URL

    def __init__(
        self,
        api_key: str,
        secret: str,
        transport: httpx.BaseTransport | None = None,
        clock_ms: Callable[[], int] | None = None,
    ) -> None:
        if not api_key or not secret:
            raise ValueError("test-order validation needs both API key and secret")
        self._api_key = api_key
        self._secret = secret
        self._http = build_guarded_client(transport)
        self._clock_ms = clock_ms or (lambda: int(time.time() * 1000))

    def close(self) -> None:
        self._http.close()

    def __enter__(self) -> BingXVSTTestOrderValidator:
        return self

    def __exit__(self, *exc: object) -> None:
        self.close()

    def validate(self, order: Mapping[str, str]) -> Any:
        """POST the order fields to the test endpoint, signed, parameters in the query string."""
        params = dict(order)
        params["timestamp"] = str(self._clock_ms())
        query = build_query(params)
        signature = sign_query(self._secret, query)
        url = f"{self.base_url}{TEST_ORDER_PATH}?{query}&signature={signature}"
        response = self._http.post(url, headers={API_KEY_HEADER: self._api_key})
        response.raise_for_status()
        return _unwrap(response.json(), TEST_ORDER_PATH)
