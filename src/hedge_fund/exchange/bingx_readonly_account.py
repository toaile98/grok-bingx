"""Signed, READ-ONLY account client for the BingX VST host.

Scope (Sprint 2): balance, positions and position mode only. Every call is a GET. The set of
allowed paths is a hardcoded allowlist, so an order, leverage, transfer or VST-funding endpoint
cannot be reached through this class even by mistake. Requests go through the same guarded
httpx client as the public client, so only the VST allowlisted host is reachable.

Credentials are passed in by the caller and are never logged or echoed. Error messages contain
only the BingX code and message.
"""

from __future__ import annotations

import time
from collections.abc import Callable, Mapping
from typing import Any

import httpx

from hedge_fund.exchange.bingx_rest import _unwrap
from hedge_fund.exchange.environment_guard import VST_PRIMARY_BASE_URL, build_guarded_client
from hedge_fund.exchange.signing import build_query, sign_query

BALANCE_PATH = "/openApi/swap/v3/user/balance"
POSITIONS_PATH = "/openApi/swap/v2/user/positions"
POSITION_MODE_PATH = "/openApi/swap/v1/positionSide/dual"
OPEN_ORDERS_PATH = "/openApi/swap/v2/trade/openOrders"

# Hardcoded on purpose. Adding a path is a safety-boundary change and needs review.
READ_ONLY_PATHS: frozenset[str] = frozenset(
    {BALANCE_PATH, POSITIONS_PATH, POSITION_MODE_PATH, OPEN_ORDERS_PATH}
)

API_KEY_HEADER = "X-BX-APIKEY"


class ReadOnlyViolationError(RuntimeError):
    """Raised when a caller asks for a path that is not on the read-only allowlist."""


class BingXVSTReadOnlyAccount:
    """Signed GET-only client for VST account state. No write methods exist here."""

    base_url: str = VST_PRIMARY_BASE_URL

    def __init__(
        self,
        api_key: str,
        secret: str,
        transport: httpx.BaseTransport | None = None,
        clock_ms: Callable[[], int] | None = None,
    ) -> None:
        self._api_key = api_key
        self._secret = secret
        self._http = build_guarded_client(transport)
        self._clock_ms = clock_ms or (lambda: int(time.time() * 1000))

    def close(self) -> None:
        self._http.close()

    def __enter__(self) -> BingXVSTReadOnlyAccount:
        return self

    def __exit__(self, *exc: object) -> None:
        self.close()

    def _signed_get(self, path: str, params: Mapping[str, str] | None = None) -> Any:
        if path not in READ_ONLY_PATHS:
            raise ReadOnlyViolationError(f"path {path!r} is not on the read-only allowlist")
        all_params = dict(params or {})
        all_params["timestamp"] = str(self._clock_ms())
        query = build_query(all_params)
        signature = sign_query(self._secret, query)
        url = f"{self.base_url}{path}?{query}&signature={signature}"
        headers = {API_KEY_HEADER: self._api_key} if self._api_key else {}
        response = self._http.get(url, headers=headers)
        response.raise_for_status()
        return _unwrap(response.json(), path)

    def balance(self) -> Any:
        return self._signed_get(BALANCE_PATH)

    def positions(self) -> Any:
        return self._signed_get(POSITIONS_PATH)

    def position_mode(self) -> Any:
        return self._signed_get(POSITION_MODE_PATH)

    def open_orders(self, symbol: str | None = None) -> Any:
        """Open orders as a list. VST returns ``{"orders": [...]}``, docs say a bare array."""
        data = self._signed_get(OPEN_ORDERS_PATH, {"symbol": symbol} if symbol else None)
        if isinstance(data, dict) and isinstance(data.get("orders"), list):
            return data["orders"]
        return data
