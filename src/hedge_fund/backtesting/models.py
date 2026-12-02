"""Data types for the backtesting engine.

Money, price and quantity are ``Decimal`` throughout. The engine trades one instrument at a time
for one virtual account (a bot), with at most one open position.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from decimal import ROUND_DOWN, Decimal
from typing import Literal

from hedge_fund.exchange.bingx_rest import ContractSpec

Side = Literal["LONG", "SHORT"]
IntentAction = Literal["enter_long", "enter_short", "exit"]
ExitReason = Literal["signal", "stop", "end_of_data"]


@dataclass(frozen=True)
class InstrumentRules:
    """Execution constraints for one contract (from the exchange contract spec)."""

    symbol: str
    quantity_precision: int
    min_quantity: Decimal
    min_notional_usdt: Decimal
    maker_fee_rate: Decimal
    taker_fee_rate: Decimal

    @property
    def quantity_step(self) -> Decimal:
        return Decimal(1).scaleb(-self.quantity_precision)

    def round_down_quantity(self, quantity: Decimal) -> Decimal:
        return quantity.quantize(self.quantity_step, rounding=ROUND_DOWN)

    @classmethod
    def from_contract(cls, spec: ContractSpec) -> InstrumentRules:
        return cls(
            symbol=spec.symbol,
            quantity_precision=spec.quantity_precision,
            min_quantity=spec.min_quantity,
            min_notional_usdt=spec.min_notional_usdt,
            maker_fee_rate=spec.maker_fee_rate,
            taker_fee_rate=spec.taker_fee_rate,
        )


@dataclass(frozen=True)
class Intent:
    """A strategy decision made at bar close. It executes at the NEXT bar's open."""

    action: IntentAction
    stop_price: Decimal | None = None  # required for entries (plan 6.3: require_stop_loss)

    def __post_init__(self) -> None:
        if self.action.startswith("enter") and self.stop_price is None:
            raise ValueError("entry intents must carry a stop_price")


@dataclass(frozen=True)
class FundingEvent:
    time_ms: int
    rate: Decimal
    mark_price: Decimal


@dataclass
class OpenPosition:
    side: Side
    quantity: Decimal
    entry_price: Decimal
    stop_price: Decimal
    entry_time_ms: int
    entry_fee: Decimal
    funding_paid: Decimal = Decimal(0)

    @property
    def sign(self) -> int:
        return 1 if self.side == "LONG" else -1


@dataclass(frozen=True)
class Trade:
    side: Side
    entry_time_ms: int
    exit_time_ms: int
    quantity: Decimal
    entry_price: Decimal
    exit_price: Decimal
    gross_pnl: Decimal
    fees: Decimal
    funding: Decimal
    exit_reason: ExitReason

    @property
    def net_pnl(self) -> Decimal:
        return self.gross_pnl - self.fees + self.funding


@dataclass(frozen=True)
class EquityPoint:
    time_ms: int
    equity: Decimal


@dataclass(frozen=True)
class BacktestConfig:
    initial_equity: Decimal
    risk_per_trade: Decimal = Decimal("0.01")  # plan 6.1: risk budget (1% default)
    max_loss_multiple: Decimal = Decimal("2")  # plan 6.3: 200% of risk budget
    max_leverage: Decimal = Decimal("10")
    slippage_rate: Decimal = Decimal("0.0005")  # adverse fill per side (5 bps), an assumption
    interval_ms: int = 3_600_000

    def __post_init__(self) -> None:
        if self.initial_equity <= 0:
            raise ValueError("initial_equity must be positive")
        if not (Decimal(0) < self.risk_per_trade <= Decimal("0.05")):
            raise ValueError("risk_per_trade must be in (0, 0.05] (plan 6.3 ceiling)")
        if self.max_loss_multiple < 1:
            raise ValueError("max_loss_multiple must be >= 1")
        if self.slippage_rate < 0:
            raise ValueError("slippage_rate cannot be negative")


@dataclass
class RejectedEntry:
    time_ms: int
    reason: str


@dataclass
class BacktestResult:
    config: BacktestConfig
    symbol: str
    interval: str
    trades: list[Trade] = field(default_factory=list)
    equity_curve: list[EquityPoint] = field(default_factory=list)
    rejected_entries: list[RejectedEntry] = field(default_factory=list)
    bars_in_position: int = 0
    bars_evaluated: int = 0
    traded_notional: Decimal = Decimal(0)
    fees_total: Decimal = Decimal(0)
    funding_total: Decimal = Decimal(0)
    final_equity: Decimal = Decimal(0)
