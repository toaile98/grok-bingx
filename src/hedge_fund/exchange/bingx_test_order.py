"""Signed POST to the VST TEST order endpoint only.

BingX documents `/openApi/swap/v2/trade/order/test` as validation that creates no order and
fills nothing. This module is the only place the application sends a POST, and it can reach
exactly one path. It has no method for the real `/trade/order` endpoint, so a real order cannot
be sent through it by mistake.

The documented endpoint does not validate everything the real endpoint validates, so a
successful test is evidence about the request shape, not a guarantee that a real order passes.
The POST is never retried (see ``SignedHTTP``).
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from typing import Any

import httpx

from hedge_fund.exchange.environment_guard import VST_PRIMARY_BASE_URL
from hedge_fund.exchange.signed_http import SignedHTTP

TEST_ORDER_PATH = "/openApi/swap/v2/trade/order/test"


class BingXVSTTestOrderValidator:
    """Validates an order payload against the VST test endpoint. Never places an order."""

    base_url: str = VST_PRIMARY_BASE_URL

    def __init__(
        self,
        api_key: str,
        secret: str,
        transport: httpx.BaseTransport | None = None,
        clock_ms: Callable[[], int] | None = None,
        *,
        http: SignedHTTP | None = None,
    ) -> None:
        if not api_key or not secret:
            raise ValueError("test-order validation needs both API key and secret")
        self._http = http or SignedHTTP(api_key, secret, transport, clock_ms=clock_ms)

    def close(self) -> None:
        self._http.close()

    def __enter__(self) -> BingXVSTTestOrderValidator:
        return self

    def __exit__(self, *exc: object) -> None:
        self.close()

    def sync_server_time(self) -> int:
        return self._http.sync_server_time()

    def validate(self, order: Mapping[str, str]) -> Any:
        """POST the order fields to the test endpoint, signed, parameters in the query string."""
        return self._http.request("POST", TEST_ORDER_PATH, order)
