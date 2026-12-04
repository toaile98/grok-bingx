"""An in-memory BingX VST, served through ``httpx.MockTransport``.

Behaviour marked OBSERVED was seen on the real VST on 2026-12-02 (docs/evidence/orders.json).
Behaviour marked ASSUMED follows BingX's reference or is a guess; ``ASSUMPTIONS`` lists it, and
docs/vst_integration.md says which of these still need a live check. It exists to run the gateway
contract tests through the real signing and HTTP code, offline.

Controls mirror ``SimulatedExchange`` so the same contract tests drive both.
"""

from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal
from urllib.parse import parse_qsl, urlsplit

import httpx

ZERO = Decimal(0)

NOT_FOUND_CODE = 109421  # OBSERVED, message "order not exist"
DUPLICATE_STOP_CODE = 110406  # OBSERVED, "Position SL order already exists"
OBSERVED = (
    "lookup of an unknown client order id: code 109421, message 'order not exist'",
    "a second closePosition STOP_MARKET is refused with 110406",
    "a market order response already carries status, executedQty and avgPrice, but no commission",
    "a repeated client order id returns the ORIGINAL order with code 0 and creates nothing",
    "a reduce-only order larger than the position is clipped to the position, not rejected",
    "the order query reports commission as a negative number (fee paid)",
    "one-way positions are listed with positionSide LONG or SHORT and a positive positionAmt",
    "an open stop row has positionSide LONG for a SELL stop",
    "cancelReplace replaces a stop: the old orderId is cancelled and a new stop exists",
    "cancelReplace with a stale order id is refused (109400, 'order not exist'), places nothing",
    "a SELL stop at or above the current price is refused: 110411",
)
ASSUMPTIONS = (
    "a reduce-only order with no position is rejected",
    "cancelReplace could cancel the old stop yet fail to place the new one (never seen)",
    "whether a closePosition stop follows the position size when the position grows",
    "how a fired stop is reported by the order query (never observed)",
)


def plain(value: Decimal) -> str:
    return format(value.normalize(), "f")


@dataclass
class _Order:
    order_id: str
    client_id: str
    symbol: str
    side: str
    type: str
    quantity: Decimal
    stop_price: Decimal = ZERO
    filled: Decimal = ZERO
    value: Decimal = ZERO
    fee: Decimal = ZERO
    canceled: bool = False
    done: bool = False  # a clipped reduce-only order is FILLED although executedQty < origQty
    update_time: int = 0

    @property
    def status(self) -> str:
        if self.done or (self.filled >= self.quantity and self.quantity > 0):
            return "FILLED"
        if self.canceled:
            return "CANCELLED"
        if self.filled > 0:
            return "PARTIALLYFILLED"
        return "NEW"

    def row(self) -> dict[str, object]:
        average = self.value / self.filled if self.filled else ZERO
        return {
            "orderId": int(self.order_id),
            "orderID": self.order_id,
            "symbol": self.symbol,
            "side": self.side,
            "positionSide": (
                "BOTH" if self.type == "MARKET" else "LONG" if self.side == "SELL" else "SHORT"
            ),
            "type": self.type,
            "origQty": plain(self.quantity),
            "executedQty": plain(self.filled),
            "avgPrice": plain(average),
            "stopPrice": plain(self.stop_price),
            "status": self.status,
            "clientOrderId": self.client_id,
            "commission": "-" + plain(self.fee) if self.fee else "0",
            "updateTime": self.update_time,
        }


class FakeBingX:
    """Callable httpx handler plus test controls."""

    def __init__(
        self, *, taker_fee_rate: Decimal = Decimal("0.0005"), slippage: Decimal = Decimal("0.0005")
    ) -> None:
        self.taker_fee_rate = taker_fee_rate
        self.slippage = slippage
        self.prices: dict[str, Decimal] = {}
        self.positions: dict[str, Decimal] = {}
        self.orders: dict[str, _Order] = {}  # by order id
        self.by_client: dict[str, str] = {}
        self.now_ms = 1_700_000_000_000
        self.submit_script: list[str] = []
        self.query_timeouts = 0
        self.stop_place_failures = 0
        # ok | reject | cancel_only | lost | refused_in_body
        self.replace_script: list[str] = []
        self.requests: list[tuple[str, str, dict[str, str]]] = []
        self._seq = 1000

    # --------------------------------------------------------------------- test controls
    def set_price(self, symbol: str, price: Decimal, time_ms: int = 0) -> None:
        self.prices[symbol] = price
        if time_ms:
            self.now_ms = time_ms
        position = self.positions.get(symbol, ZERO)
        if position == 0:
            return
        for order in list(self.orders.values()):
            if order.type != "STOP_MARKET" or order.symbol != symbol or order.status != "NEW":
                continue
            long_hit = order.side == "SELL" and position > 0 and price <= order.stop_price
            short_hit = order.side == "BUY" and position < 0 and price >= order.stop_price
            if long_hit or short_hit:
                quantity = abs(position)
                order.filled = quantity
                order.value = price * quantity
                order.fee = price * quantity * self.taker_fee_rate
                order.update_time = self.now_ms
                self.positions[symbol] = ZERO
                for other in self.orders.values():  # the position is gone, other stops lapse
                    if other.type == "STOP_MARKET" and other is not order and other.status == "NEW":
                        other.canceled = True

    def fill_rest(self, client_order_id: str) -> None:
        order = self.orders[self.by_client[client_order_id]]
        self._fill(order, order.quantity - order.filled)

    # ------------------------------------------------------------------------------ server
    def __call__(self, request: httpx.Request) -> httpx.Response:
        url = urlsplit(str(request.url))
        params = dict(parse_qsl(url.query))
        assert request.headers.get("X-BX-APIKEY") or url.path.endswith("/server/time")
        if not url.path.endswith("/server/time"):
            assert {"timestamp", "signature", "recvWindow"} <= params.keys()
        self.requests.append((request.method, url.path, params))
        route = (request.method, url.path)
        if route == ("GET", "/openApi/swap/v2/server/time"):
            return self._ok({"serverTime": self.now_ms})
        if route == ("POST", "/openApi/swap/v2/trade/order"):
            return self._place(request, params)
        if route == ("POST", "/openApi/swap/v1/trade/cancelReplace"):
            return self._cancel_replace(request, params)
        if route == ("DELETE", "/openApi/swap/v2/trade/order"):
            return self._cancel(params)
        if route == ("GET", "/openApi/swap/v2/trade/order"):
            return self._query(request, params)
        if route == ("GET", "/openApi/swap/v2/trade/openOrders"):
            rows = [
                o.row()
                for o in self.orders.values()
                if o.status in ("NEW", "PARTIALLYFILLED") and o.symbol == params.get("symbol")
            ]
            return self._ok({"orders": rows})
        if route == ("GET", "/openApi/swap/v2/user/positions"):
            return self._ok(self._positions(params.get("symbol")))
        raise AssertionError(f"the fake does not serve {route}")

    # ------------------------------------------------------------------------- endpoints
    def _place(self, request: httpx.Request, params: dict[str, str]) -> httpx.Response:
        if params.get("type") == "STOP_MARKET":
            return self._place_stop(params)
        assert params["type"] == "MARKET" and params["positionSide"] == "BOTH"
        step = self.submit_script.pop(0) if self.submit_script else "ok"
        client_id = params["clientOrderId"]
        symbol = params["symbol"]
        quantity = Decimal(params["quantity"])
        assert "E" not in params["quantity"].upper(), "exponent notation is rejected by BingX"
        if client_id in self.by_client:  # OBSERVED: the original order comes back, nothing is new
            return self._ok({"order": self.orders[self.by_client[client_id]].row()})
        if symbol not in self.prices:
            return self._err(109425, "pair not found")
        reduce_only = params.get("reduceOnly") == "true"
        position = self.positions.get(symbol, ZERO)
        signed = quantity if params["side"] == "BUY" else -quantity
        if reduce_only and (position == 0 or position * signed > 0):
            return self._err(110400, "reduce only order would increase the position")
        if step == "reject":
            return self._err(101400, "scripted rejection")
        if step == "lost":
            raise httpx.ReadTimeout("scripted timeout", request=request)
        order = self._new_order(client_id, symbol, params["side"], "MARKET", quantity)
        if reduce_only and abs(signed) > abs(position):  # OBSERVED: clipped, reported as FILLED
            self._fill(order, abs(position))
            order.done = True
        elif step.startswith("partial:"):
            self._fill(order, quantity * Decimal(step.split(":", 1)[1]))
        else:
            self._fill(order, quantity)
        if step == "executed_but_lost":
            raise httpx.ReadTimeout("scripted timeout after execution", request=request)
        return self._ok({"order": order.row()})

    def _live_stops(self, symbol: str) -> list[_Order]:
        return [
            o
            for o in self.orders.values()
            if o.type == "STOP_MARKET" and o.symbol == symbol and o.status == "NEW"
        ]

    def _place_stop(self, params: dict[str, str]) -> httpx.Response:
        assert params["closePosition"] == "true" and "reduceOnly" not in params
        if self.stop_place_failures > 0:
            self.stop_place_failures -= 1
            return self._err(101400, "scripted stop placement failure")
        if self._live_stops(params["symbol"]):  # OBSERVED
            return self._err(DUPLICATE_STOP_CODE, "Position SL order already exists")
        wrong_side = self._stop_on_wrong_side(params)
        if wrong_side:
            return wrong_side
        order = self._new_order(
            "", params["symbol"], params["side"], "STOP_MARKET", Decimal(params["quantity"])
        )
        order.stop_price = Decimal(params["stopPrice"])
        return self._ok({"order": order.row()})

    def _stop_on_wrong_side(self, params: dict[str, str]) -> httpx.Response | None:
        """OBSERVED for SELL (110411); the BUY mirror is assumed."""
        price = self.prices.get(params["symbol"])
        stop = Decimal(params["stopPrice"])
        if price is None:
            return None
        if (params["side"] == "SELL" and stop >= price) or (
            params["side"] == "BUY" and stop <= price
        ):
            return self._err(110411, "Stop Loss price should be lower than the current price")
        return None

    def _cancel_replace(self, request: httpx.Request, params: dict[str, str]) -> httpx.Response:
        """OBSERVED: cancel the old stop and place the new one in a single request."""
        step = self.replace_script.pop(0) if self.replace_script else "ok"
        old = self.orders.get(params["cancelOrderId"])
        if old is None or old.status != "NEW":  # OBSERVED: a stale id changes nothing
            return self._err(109400, "symbol not exist, Code: 110405, Msg: order not exist")
        if step == "lost":
            raise httpx.ReadTimeout("scripted timeout", request=request)
        if step == "reject" or self.stop_place_failures > 0:
            self.stop_place_failures = max(0, self.stop_place_failures - 1)
            return self._err(101400, "scripted replace failure, nothing changed")
        wrong_side = self._stop_on_wrong_side(params)
        if wrong_side:
            return wrong_side
        if step == "refused_in_body":  # code 0, nothing done; the reply's result fields say so
            return self._ok(
                {
                    "cancelResult": "false",
                    "cancelMsg": "scripted cancel refusal",
                    "replaceResult": "false",
                    "replaceMsg": "scripted replace refusal",
                }
            )
        old.canceled = True
        if step == "cancel_only":  # the worst case: the cancel happened, the new stop did not
            return self._ok({"cancelResult": "true", "cancelMsg": "", "replaceResult": "false"})
        order = self._new_order(
            "", params["symbol"], params["side"], "STOP_MARKET", Decimal(params["quantity"])
        )
        order.stop_price = Decimal(params["stopPrice"])
        return self._ok({"cancelResult": "true", "cancelMsg": "", "replaceResult": "true"})

    def _cancel(self, params: dict[str, str]) -> httpx.Response:
        order = self._find(params)
        if order is None:
            return self._err(NOT_FOUND_CODE, "order not exist")
        if order.status in ("FILLED", "CANCELLED"):
            return self._err(109400, "order already finished")
        order.canceled = True
        return self._ok({"order": order.row()})

    def _query(self, request: httpx.Request, params: dict[str, str]) -> httpx.Response:
        if self.query_timeouts > 0:
            self.query_timeouts -= 1
            raise httpx.ReadTimeout("scripted query timeout", request=request)
        order = self._find(params)
        if order is None:
            return self._err(NOT_FOUND_CODE, "order not exist")
        return self._ok({"order": order.row()})

    # ------------------------------------------------------------------------- internals
    def _find(self, params: dict[str, str]) -> _Order | None:
        if "clientOrderId" in params:
            order_id = self.by_client.get(params["clientOrderId"])
            return self.orders.get(order_id) if order_id else None
        return self.orders.get(params.get("orderId", ""))

    def _new_order(
        self, client_id: str, symbol: str, side: str, order_type: str, quantity: Decimal
    ) -> _Order:
        self._seq += 1
        order = _Order(str(self._seq), client_id, symbol, side, order_type, quantity)
        self.orders[order.order_id] = order
        if client_id:
            self.by_client[client_id] = order.order_id
        return order

    def _fill(self, order: _Order, quantity: Decimal) -> None:
        if quantity <= 0:
            return
        buy = order.side == "BUY"
        base = self.prices[order.symbol]
        price = base * (1 + self.slippage if buy else 1 - self.slippage)
        order.filled += quantity
        order.value += price * quantity
        order.fee += price * quantity * self.taker_fee_rate
        order.update_time = self.now_ms
        self.positions[order.symbol] = self.positions.get(order.symbol, ZERO) + (
            quantity if buy else -quantity
        )

    def _positions(self, symbol: str | None) -> list[dict[str, str]]:
        rows = []
        for sym, amount in self.positions.items():
            if amount == 0 or (symbol and sym != symbol):
                continue
            rows.append(
                {
                    "symbol": sym,
                    "positionSide": "LONG" if amount > 0 else "SHORT",
                    "positionAmt": plain(abs(amount)),
                }
            )
        return rows

    @staticmethod
    def _ok(data: object) -> httpx.Response:
        return httpx.Response(200, json={"code": 0, "msg": "", "data": data})

    @staticmethod
    def _err(code: int, msg: str) -> httpx.Response:
        return httpx.Response(200, json={"code": code, "msg": msg, "data": None})
