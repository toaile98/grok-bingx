"""What the Order Manager needs from an exchange, as a protocol.

Sprint 7 ships a simulated exchange only. The BingX VST adapter is Sprint 9, and it must pass the
same contract tests. The protocol deliberately has no transfer or withdrawal method, no leverage,
margin-mode or position-mode setter (architecture rule 11), and a single order type: market.
"""

from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal
from typing import Literal, Protocol

from hedge_fund.exchange.order_status import OrderStatusClass
from hedge_fund.portfolio.netting import ExchangeStop

OrderSide = Literal["BUY", "SELL"]


class GatewayTimeoutError(Exception):
    """The outcome is unknown: the order may or may not exist. Never retry blindly."""


class GatewayRejectedError(Exception):
    """The exchange definitely did not accept the request."""


@dataclass(frozen=True)
class OrderRequest:
    client_order_id: str  # max 40 characters
    symbol: str
    side: OrderSide
    quantity: Decimal
    reduce_only: bool

    def __post_init__(self) -> None:
        if not 0 < len(self.client_order_id) <= 40:
            raise ValueError("client order id must be 1-40 characters")
        if self.quantity <= 0:
            raise ValueError("order quantity must be positive")


@dataclass(frozen=True)
class ExchangeOrder:
    """Cumulative state of one order as the exchange reports it."""

    client_order_id: str
    exchange_order_id: str | None
    status: OrderStatusClass
    filled_quantity: Decimal
    avg_price: Decimal
    fee: Decimal  # cumulative, positive = cost


@dataclass(frozen=True)
class StopFill:
    """A protective stop that fired on the exchange."""

    symbol: str
    quantity: Decimal  # absolute
    price: Decimal
    fee: Decimal
    time_ms: int


class ExchangeGateway(Protocol):
    def submit_market_order(self, request: OrderRequest) -> ExchangeOrder: ...

    def query_order(self, symbol: str, client_order_id: str) -> ExchangeOrder | None:
        """None means the exchange says it has no such order."""
        ...

    def cancel_order(self, symbol: str, client_order_id: str) -> ExchangeOrder: ...

    def net_position(self, symbol: str) -> Decimal:
        """Signed quantity: positive long, negative short."""
        ...

    def get_stop(self, symbol: str) -> ExchangeStop | None: ...

    def place_stop(self, stop: ExchangeStop) -> None: ...

    def replace_stop(self, old: ExchangeStop, new: ExchangeStop) -> None:
        """Move the stop from ``old`` to ``new`` without a window in which none exists.

        If the move does not happen the old stop must still be in force, and the method raises.
        An implementation that cannot guarantee that must raise and leave the truth readable
        through ``get_stop`` (docs/account_model.md section 4).
        """
        ...

    def cancel_stop(self, symbol: str) -> None: ...

    def pop_stop_fill(self, symbol: str) -> StopFill | None:
        """Return and consume a triggered stop fill that has not been processed yet."""
        ...
