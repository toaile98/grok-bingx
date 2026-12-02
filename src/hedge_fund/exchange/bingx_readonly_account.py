"""Signed, READ-ONLY account client for the BingX VST host.

Scope: balance, positions, position mode and open orders. Every call is a GET. The set of
allowed paths is a hardcoded allowlist, so an order, leverage, transfer or VST-funding endpoint
cannot be reached through this class even by mistake. Requests go through the guarded client,
so only the VST allowlisted host is reachable.

Credentials are passed in by the caller and are never logged or echoed. Error messages contain
only the BingX code and message. Signing, clock offset, retries and rate-limit cooldown are
handled by :class:`~hedge_fund.exchange.signed_http.SignedHTTP`.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from typing import Any

import httpx

from hedge_fund.exchange.environment_guard import VST_PRIMARY_BASE_URL
from hedge_fund.exchange.signed_http import SignedHTTP

BALANCE_PATH = "/openApi/swap/v3/user/balance"
POSITIONS_PATH = "/openApi/swap/v2/user/positions"
POSITION_MODE_PATH = "/openApi/swap/v1/positionSide/dual"
OPEN_ORDERS_PATH = "/openApi/swap/v2/trade/openOrders"

# Hardcoded on purpose. Adding a path is a safety-boundary change and needs review.
READ_ONLY_PATHS: frozenset[str] = frozenset(
    {BALANCE_PATH, POSITIONS_PATH, POSITION_MODE_PATH, OPEN_ORDERS_PATH}
)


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
        *,
        http: SignedHTTP | None = None,
    ) -> None:
        self._http = http or SignedHTTP(api_key, secret, transport, clock_ms=clock_ms)

    def close(self) -> None:
        self._http.close()

    def __enter__(self) -> BingXVSTReadOnlyAccount:
        return self

    def __exit__(self, *exc: object) -> None:
        self.close()

    def sync_server_time(self) -> int:
        """Measure the exchange clock offset; call once after creating the client."""
        return self._http.sync_server_time()

    @property
    def clock_offset_ms(self) -> int:
        """Exchange minus local clock, as last measured (0 until a sync happens)."""
        return self._http.offset_ms

    def _signed_get(self, path: str, params: Mapping[str, str] | None = None) -> Any:
        if path not in READ_ONLY_PATHS:
            raise ReadOnlyViolationError(f"path {path!r} is not on the read-only allowlist")
        return self._http.request("GET", path, params)

    def balance(self) -> Any:
        return self._signed_get(BALANCE_PATH)

    def positions(self) -> Any:
        return self._signed_get(POSITIONS_PATH)

    def position_mode(self) -> Any:
        return self._signed_get(POSITION_MODE_PATH)

    def open_orders(self, symbol: str | None = None) -> Any:
        """Open orders as a list.

        VST returns ``{"orders": [...]}`` (docs say a bare array), and a reference project saw VST
        ignore the ``symbol`` filter and return account-wide orders. So when ``symbol`` is given
        the result is filtered here as well; an order of another contract must never influence a
        symbol-scoped decision.
        """
        data = self._signed_get(OPEN_ORDERS_PATH, {"symbol": symbol} if symbol else None)
        if isinstance(data, dict) and isinstance(data.get("orders"), list):
            data = data["orders"]
        if symbol and isinstance(data, list):
            wanted = symbol.strip().upper()
            return [o for o in data if str(o.get("symbol", "")).strip().upper() == wanted]
        return data
