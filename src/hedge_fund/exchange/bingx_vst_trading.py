"""Signed trading client for the BingX VST host: the only code that can send a real order.

It is deliberately narrow. What it can do is fixed by two hardcoded allowlists:

* (method, path) pairs: place or cancel an order, query an order, list open orders, list positions;
* order shapes: a MARKET order, or a STOP_MARKET order that closes the position. There is no
  LIMIT order, no attached stop-loss or take-profit, no leverage, margin-mode or position-mode
  call, no close-all call, no transfer and no VST balance call.

Writes are off unless the caller turns on ``permit_writes``. Every request still goes through
the guarded transport, so only the VST host is reachable. Credentials are passed in and never
logged. Errors carry only the BingX code and message.

A POST or DELETE is never retried here (see ``SignedHTTP``). A request whose outcome is unknown
is the caller's problem: reconcile by client order id before doing anything else.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from decimal import Decimal
from typing import Any, Literal

import httpx

from hedge_fund.exchange.environment_guard import VST_PRIMARY_BASE_URL
from hedge_fund.exchange.signed_http import SignedHTTP

ORDER_PATH = "/openApi/swap/v2/trade/order"
OPEN_ORDERS_PATH = "/openApi/swap/v2/trade/openOrders"
POSITIONS_PATH = "/openApi/swap/v2/user/positions"
CANCEL_REPLACE_PATH = "/openApi/swap/v1/trade/cancelReplace"

# Hardcoded on purpose. Adding an entry is a safety-boundary change and needs review.
ALLOWED_CALLS: frozenset[tuple[str, str]] = frozenset(
    {
        ("POST", ORDER_PATH),
        ("POST", CANCEL_REPLACE_PATH),
        ("DELETE", ORDER_PATH),
        ("GET", ORDER_PATH),
        ("GET", OPEN_ORDERS_PATH),
        ("GET", POSITIONS_PATH),
    }
)
WRITE_METHODS: frozenset[str] = frozenset({"POST", "DELETE"})

Side = Literal["BUY", "SELL"]
MAX_CLIENT_ID_LENGTH = 40


class TradingViolationError(RuntimeError):
    """The request is outside what this client is allowed to send. Nothing was sent."""


def plain(value: Decimal) -> str:
    """Decimal as a plain string, never in exponent notation (BingX rejects ``1E-4``)."""
    if not value.is_finite():
        raise TradingViolationError(f"non-finite number: {value}")
    text = format(value.normalize(), "f")
    return text


class BingXVSTTradingApi:
    """Order placement, cancellation and queries on the VST host."""

    base_url: str = VST_PRIMARY_BASE_URL

    def __init__(
        self,
        api_key: str,
        secret: str,
        transport: httpx.BaseTransport | None = None,
        clock_ms: Callable[[], int] | None = None,
        *,
        permit_writes: bool = False,
        http: SignedHTTP | None = None,
    ) -> None:
        if not api_key or not secret:
            raise ValueError("trading needs both API key and secret")
        self._permit_writes = permit_writes
        self._http = http or SignedHTTP(api_key, secret, transport, clock_ms=clock_ms)

    def close(self) -> None:
        self._http.close()

    def __enter__(self) -> BingXVSTTradingApi:
        return self

    def __exit__(self, *exc: object) -> None:
        self.close()

    def sync_server_time(self) -> int:
        return self._http.sync_server_time()

    @property
    def writes_permitted(self) -> bool:
        return self._permit_writes

    def _call(self, method: str, path: str, params: Mapping[str, str] | None = None) -> Any:
        if (method, path) not in ALLOWED_CALLS:
            raise TradingViolationError(f"{method} {path} is not on the trading allowlist")
        if method in WRITE_METHODS and not self._permit_writes:
            raise TradingViolationError("order writes are not permitted for this client")
        return self._http.request(method, path, params)

    # ------------------------------------------------------------------------------ writes
    def place_market_order(
        self,
        symbol: str,
        side: Side,
        quantity: Decimal,
        client_order_id: str,
        *,
        reduce_only: bool,
    ) -> Any:
        _require_symbol(symbol)
        _require_side(side)
        _require_positive(quantity, "quantity")
        _require_client_id(client_order_id)
        params = {
            "symbol": symbol,
            "side": side,
            "positionSide": "BOTH",  # One-way mode (decision D-2)
            "type": "MARKET",
            "quantity": plain(quantity),
            "clientOrderId": client_order_id,
        }
        if reduce_only:
            params["reduceOnly"] = "true"
        return self._call("POST", ORDER_PATH, params)

    def place_close_position_stop(
        self, symbol: str, side: Side, stop_price: Decimal, quantity: Decimal
    ) -> Any:
        """STOP_MARKET with ``closePosition=true``; ``side`` is the closing side."""
        _require_symbol(symbol)
        _require_side(side)
        _require_positive(stop_price, "stop price")
        _require_positive(quantity, "quantity")
        params = {
            "symbol": symbol,
            "side": side,
            "positionSide": "BOTH",
            "type": "STOP_MARKET",
            "stopPrice": plain(stop_price),
            "quantity": plain(quantity),  # mandatory even with closePosition (BingX docs)
            "closePosition": "true",
            "workingType": "MARK_PRICE",
        }
        return self._call("POST", ORDER_PATH, params)

    def replace_close_position_stop(
        self,
        symbol: str,
        side: Side,
        cancel_order_id: str,
        stop_price: Decimal,
        quantity: Decimal,
    ) -> Any:
        """Cancel a stop and place its replacement in one request (``STOP_ON_FAILURE``).

        Needed because VST allows only one ``closePosition`` stop per position (code 110406), so a
        second stop cannot be placed beside the first. The caller must read the result back from
        the open orders instead of trusting this response.
        """
        _require_symbol(symbol)
        _require_side(side)
        _require_positive(stop_price, "stop price")
        _require_positive(quantity, "quantity")
        if not cancel_order_id.isdigit():
            raise TradingViolationError("order id must be numeric")
        params = {
            "symbol": symbol,
            "cancelOrderId": cancel_order_id,
            "cancelReplaceMode": "STOP_ON_FAILURE",
            "side": side,
            "positionSide": "BOTH",
            "type": "STOP_MARKET",
            "stopPrice": plain(stop_price),
            "quantity": plain(quantity),
            "closePosition": "true",
            "workingType": "MARK_PRICE",
        }
        return self._call("POST", CANCEL_REPLACE_PATH, params)

    def cancel_order(
        self, symbol: str, *, client_order_id: str | None = None, order_id: str | None = None
    ) -> Any:
        _require_symbol(symbol)
        params = {"symbol": symbol, **_order_ref(client_order_id, order_id)}
        return self._call("DELETE", ORDER_PATH, params)

    # ------------------------------------------------------------------------------- reads
    def order(
        self, symbol: str, *, client_order_id: str | None = None, order_id: str | None = None
    ) -> Any:
        _require_symbol(symbol)
        params = {"symbol": symbol, **_order_ref(client_order_id, order_id)}
        return self._call("GET", ORDER_PATH, params)

    def open_orders(self, symbol: str) -> list[dict[str, Any]]:
        """Open orders of one symbol. VST has been seen ignoring the filter, so filter again."""
        _require_symbol(symbol)
        data = self._call("GET", OPEN_ORDERS_PATH, {"symbol": symbol})
        if isinstance(data, dict) and isinstance(data.get("orders"), list):
            data = data["orders"]
        if data is None:
            return []
        if not isinstance(data, list):
            raise TradingViolationError(f"unexpected open orders payload: {type(data).__name__}")
        return [o for o in data if str(o.get("symbol", "")).strip().upper() == symbol.upper()]

    def positions(self, symbol: str) -> list[dict[str, Any]]:
        _require_symbol(symbol)
        data = self._call("GET", POSITIONS_PATH, {"symbol": symbol})
        if data is None:
            return []
        if not isinstance(data, list):
            raise TradingViolationError(f"unexpected positions payload: {type(data).__name__}")
        return [p for p in data if str(p.get("symbol", "")).strip().upper() == symbol.upper()]


def _require_symbol(symbol: str) -> None:
    parts = symbol.split("-")
    if len(parts) != 2 or not all(p.isascii() and p.isalnum() and p == p.upper() for p in parts):
        raise TradingViolationError(f"symbol must look like BTC-USDT, got {symbol!r}")


def _require_side(side: str) -> None:
    if side not in ("BUY", "SELL"):
        raise TradingViolationError(f"side must be BUY or SELL, got {side!r}")


def _require_positive(value: Decimal, name: str) -> None:
    if not value.is_finite() or value <= 0:
        raise TradingViolationError(f"{name} must be positive, got {value}")


def _require_client_id(client_order_id: str) -> None:
    if not 0 < len(client_order_id) <= MAX_CLIENT_ID_LENGTH:
        raise TradingViolationError("client order id must be 1-40 characters")
    if client_order_id != client_order_id.lower():
        # BingX lower-cases the id; a mixed-case id would not match on lookup.
        raise TradingViolationError("client order id must be lower case")
    if not all(c.isalnum() or c in "-_" for c in client_order_id):
        raise TradingViolationError("client order id may contain letters, digits, '-' and '_'")


def _order_ref(client_order_id: str | None, order_id: str | None) -> dict[str, str]:
    if (client_order_id is None) == (order_id is None):
        raise TradingViolationError("give exactly one of client_order_id or order_id")
    if client_order_id is not None:
        _require_client_id(client_order_id)
        return {"clientOrderId": client_order_id}
    if order_id is None or not order_id.isdigit():
        raise TradingViolationError("order id must be numeric")
    return {"orderId": order_id}
