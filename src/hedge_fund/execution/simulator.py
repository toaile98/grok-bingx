"""In-memory exchange with scripted faults, used by tests and the paper mode.

It is not a market model: fills happen at the current price plus a fixed adverse slippage. Its job
is to make the failure cases of the Order Manager testable (timeouts with and without execution,
partial fills, duplicate ids, failed stop placement, a stop firing while the app is away).
"""

from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal

from hedge_fund.exchange.order_status import OrderStatusClass
from hedge_fund.execution.gateway import (
    ExchangeOrder,
    GatewayRejectedError,
    GatewayTimeoutError,
    OrderRequest,
    StopFill,
)
from hedge_fund.portfolio.netting import ExchangeStop

ZERO = Decimal(0)


@dataclass
class _SimOrder:
    request: OrderRequest
    exchange_id: str
    filled: Decimal = ZERO
    value: Decimal = ZERO  # sum of price * quantity
    fee: Decimal = ZERO
    canceled: bool = False

    def view(self) -> ExchangeOrder:
        status: OrderStatusClass
        if self.filled >= self.request.quantity:
            status = "FILLED"
        elif self.canceled:
            status = "TERMINAL"
        elif self.filled > 0:
            status = "PARTIAL"
        else:
            status = "OPEN"
        avg = self.value / self.filled if self.filled else ZERO
        return ExchangeOrder(
            self.request.client_order_id, self.exchange_id, status, self.filled, avg, self.fee
        )


class SimulatedExchange:
    def __init__(
        self, *, taker_fee_rate: Decimal = Decimal("0.0005"), slippage: Decimal = Decimal("0.0005")
    ) -> None:
        self.taker_fee_rate = taker_fee_rate
        self.slippage = slippage
        self.prices: dict[str, Decimal] = {}
        self.positions: dict[str, Decimal] = {}
        self.orders: dict[str, _SimOrder] = {}
        self.stops: dict[str, ExchangeStop] = {}
        self.stop_fills: dict[str, StopFill] = {}
        # fault scripting; each entry is consumed by one submit_market_order call
        self.submit_script: list[str] = []  # ok | reject | lost | executed_but_lost | partial:<f>
        self.unfindable: set[str] = set()  # executed, but the query by client id returns nothing
        self.query_timeouts = 0
        self.stop_place_failures = 0
        self.calls: list[str] = []
        self._seq = 0

    # --------------------------------------------------------------------- test controls
    def set_price(self, symbol: str, price: Decimal, time_ms: int = 0) -> None:
        self.prices[symbol] = price
        stop = self.stops.get(symbol)
        position = self.positions.get(symbol, ZERO)
        if stop is None or position == 0:
            return
        long_hit = stop.position_side == "LONG" and position > 0 and price <= stop.stop_price
        short_hit = stop.position_side == "SHORT" and position < 0 and price >= stop.stop_price
        if long_hit or short_hit:
            quantity = abs(position)
            fee = quantity * price * self.taker_fee_rate
            self.positions[symbol] = ZERO
            del self.stops[symbol]
            self.stop_fills[symbol] = StopFill(symbol, quantity, price, fee, time_ms)

    def fill_rest(self, client_order_id: str) -> None:
        order = self.orders[client_order_id]
        self._fill(order, order.request.quantity - order.filled)

    # ------------------------------------------------------------------------- gateway
    def submit_market_order(self, request: OrderRequest) -> ExchangeOrder:
        self.calls.append(f"submit:{request.client_order_id}")
        step = self.submit_script.pop(0) if self.submit_script else "ok"
        if request.client_order_id in self.orders:
            raise GatewayRejectedError("duplicate client order id")
        if request.symbol not in self.prices:
            raise GatewayRejectedError("no price for symbol")
        if request.reduce_only and not self._reduces(request):
            raise GatewayRejectedError("reduce-only order would not reduce the position")
        if step == "reject":
            raise GatewayRejectedError("scripted rejection")
        if step == "lost":
            raise GatewayTimeoutError("scripted timeout, order never reached the exchange")
        self._seq += 1
        order = _SimOrder(request, f"X{self._seq}")
        self.orders[request.client_order_id] = order
        if step.startswith("partial:"):
            self._fill(order, request.quantity * Decimal(step.split(":", 1)[1]))
        else:
            self._fill(order, request.quantity)
        if step == "executed_but_lost":
            raise GatewayTimeoutError("scripted timeout, order was executed")
        if step == "executed_but_unfindable":
            # Filled on the exchange, the reply is lost AND the query by client id finds nothing
            # (observed on VST on 2026-12-03 with ETH-USDT, order hf-1796299216456-00002).
            self.unfindable.add(request.client_order_id)
            raise GatewayTimeoutError("scripted timeout, order was executed but cannot be queried")
        return order.view()

    def query_order(self, symbol: str, client_order_id: str) -> ExchangeOrder | None:
        self.calls.append(f"query:{client_order_id}")
        if self.query_timeouts > 0:
            self.query_timeouts -= 1
            raise GatewayTimeoutError("scripted query timeout")
        if client_order_id in self.unfindable:
            return None
        order = self.orders.get(client_order_id)
        return None if order is None else order.view()

    def cancel_order(self, symbol: str, client_order_id: str) -> ExchangeOrder:
        self.calls.append(f"cancel:{client_order_id}")
        order = self.orders.get(client_order_id)
        if order is None:
            raise GatewayRejectedError("unknown order")
        if order.filled < order.request.quantity:
            order.canceled = True
        return order.view()

    def net_position(self, symbol: str) -> Decimal:
        return self.positions.get(symbol, ZERO)

    def get_stop(self, symbol: str) -> ExchangeStop | None:
        return self.stops.get(symbol)

    def place_stop(self, stop: ExchangeStop) -> None:
        self.calls.append(f"place_stop:{stop.symbol}:{stop.stop_price}")
        if self.stop_place_failures > 0:
            self.stop_place_failures -= 1
            raise GatewayRejectedError("scripted stop placement failure")
        self.stops[stop.symbol] = stop

    def replace_stop(self, old: ExchangeStop, new: ExchangeStop) -> None:
        self.calls.append(f"replace_stop:{new.symbol}:{old.stop_price}->{new.stop_price}")
        if self.stop_place_failures > 0:
            self.stop_place_failures -= 1
            raise GatewayRejectedError("scripted stop placement failure")
        if self.stops.get(old.symbol) != old:
            raise GatewayRejectedError("the stop to replace is not in force")
        self.stops[new.symbol] = new

    def cancel_stop(self, symbol: str) -> None:
        self.calls.append(f"cancel_stop:{symbol}")
        self.stops.pop(symbol, None)

    def pop_stop_fill(self, symbol: str) -> StopFill | None:
        return self.stop_fills.pop(symbol, None)

    # ------------------------------------------------------------------------ internals
    def _reduces(self, request: OrderRequest) -> bool:
        position = self.positions.get(request.symbol, ZERO)
        signed = request.quantity if request.side == "BUY" else -request.quantity
        return position != 0 and position * signed < 0 and abs(signed) <= abs(position)

    def _fill(self, order: _SimOrder, quantity: Decimal) -> None:
        if quantity <= 0:
            return
        base = self.prices[order.request.symbol]
        buy = order.request.side == "BUY"
        price = base * (1 + self.slippage if buy else 1 - self.slippage)
        order.filled += quantity
        order.value += price * quantity
        order.fee += price * quantity * self.taker_fee_rate
        symbol = order.request.symbol
        self.positions[symbol] = self.positions.get(symbol, ZERO) + (quantity if buy else -quantity)
