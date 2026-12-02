"""SQLAlchemy schema (plan section 9). UTC timestamps, Decimal-safe numerics."""

from __future__ import annotations

from datetime import datetime
from decimal import Decimal

from sqlalchemy import JSON, ForeignKey, Index, String, Text, UniqueConstraint
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column

from hedge_fund.database.types import DecimalString, UTCDateTime


class Base(DeclarativeBase):
    pass


class Strategy(Base):
    __tablename__ = "strategies"

    id: Mapped[int] = mapped_column(primary_key=True)
    strategy_id: Mapped[str] = mapped_column(String(64), unique=True)
    name: Mapped[str] = mapped_column(String(128))
    version: Mapped[str] = mapped_column(String(32))
    enabled: Mapped[bool] = mapped_column(default=False)


class VirtualAccount(Base):
    __tablename__ = "virtual_accounts"

    id: Mapped[int] = mapped_column(primary_key=True)
    virtual_account_id: Mapped[str] = mapped_column(String(32), unique=True)
    strategy_id: Mapped[str] = mapped_column(ForeignKey("strategies.strategy_id"))
    initial_equity: Mapped[Decimal] = mapped_column(DecimalString)
    current_equity: Mapped[Decimal] = mapped_column(DecimalString)
    created_at: Mapped[datetime] = mapped_column(UTCDateTime)


class MarketCandle(Base):
    __tablename__ = "market_candles"
    __table_args__ = (UniqueConstraint("symbol", "timeframe", "open_time"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    symbol: Mapped[str] = mapped_column(String(32))
    timeframe: Mapped[str] = mapped_column(String(8))
    open_time: Mapped[datetime] = mapped_column(UTCDateTime)
    open: Mapped[Decimal] = mapped_column(DecimalString)
    high: Mapped[Decimal] = mapped_column(DecimalString)
    low: Mapped[Decimal] = mapped_column(DecimalString)
    close: Mapped[Decimal] = mapped_column(DecimalString)
    volume: Mapped[Decimal] = mapped_column(DecimalString)


class Signal(Base):
    __tablename__ = "signals"

    id: Mapped[int] = mapped_column(primary_key=True)
    strategy_id: Mapped[str] = mapped_column(ForeignKey("strategies.strategy_id"))
    symbol: Mapped[str] = mapped_column(String(32))
    direction: Mapped[str] = mapped_column(String(8))
    created_at: Mapped[datetime] = mapped_column(UTCDateTime)
    rationale: Mapped[str] = mapped_column(Text, default="")


class TradeIntent(Base):
    __tablename__ = "trade_intents"

    id: Mapped[int] = mapped_column(primary_key=True)
    intent_id: Mapped[str] = mapped_column(String(64), unique=True)
    virtual_account_id: Mapped[str] = mapped_column(
        ForeignKey("virtual_accounts.virtual_account_id")
    )
    symbol: Mapped[str] = mapped_column(String(32))
    side: Mapped[str] = mapped_column(String(8))
    target_quantity: Mapped[Decimal] = mapped_column(DecimalString)
    stop_price: Mapped[Decimal | None] = mapped_column(DecimalString, nullable=True)
    created_at: Mapped[datetime] = mapped_column(UTCDateTime)


class Order(Base):
    __tablename__ = "orders"

    id: Mapped[int] = mapped_column(primary_key=True)
    client_order_id: Mapped[str] = mapped_column(String(64), unique=True)  # idempotency key
    exchange_order_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    state: Mapped[str] = mapped_column(String(24))
    symbol: Mapped[str] = mapped_column(String(32))
    side: Mapped[str] = mapped_column(String(8))
    quantity: Mapped[Decimal] = mapped_column(DecimalString)
    created_at: Mapped[datetime] = mapped_column(UTCDateTime)
    updated_at: Mapped[datetime] = mapped_column(UTCDateTime)
    # Added in migration 0002 (Order Manager). ``quantity`` is the EXTERNAL quantity sent to the
    # exchange (0 for a batch that nets to zero); fee_total and avg_price are cumulative.
    filled_quantity: Mapped[Decimal] = mapped_column(
        DecimalString, default=Decimal(0), server_default="0"
    )
    avg_price: Mapped[Decimal] = mapped_column(
        DecimalString, default=Decimal(0), server_default="0"
    )
    fee_total: Mapped[Decimal] = mapped_column(
        DecimalString, default=Decimal(0), server_default="0"
    )
    reduce_only: Mapped[bool] = mapped_column(default=False, server_default="0")
    recon_attempts: Mapped[int] = mapped_column(default=0, server_default="0")


class OrderRequestRow(Base):
    """What each bot asked for in one batch. Persisted before anything is sent."""

    __tablename__ = "order_requests"

    id: Mapped[int] = mapped_column(primary_key=True)
    client_order_id: Mapped[str] = mapped_column(ForeignKey("orders.client_order_id"))
    strategy_id: Mapped[str] = mapped_column(String(64))
    signed_quantity: Mapped[Decimal] = mapped_column(DecimalString)
    kind: Mapped[str] = mapped_column(String(8))  # ENTRY | EXIT
    stop_price: Mapped[Decimal | None] = mapped_column(DecimalString, nullable=True)
    risk_budget: Mapped[Decimal | None] = mapped_column(DecimalString, nullable=True)
    external_capacity: Mapped[Decimal] = mapped_column(DecimalString)


class OrderAllocationRow(Base):
    """One fill applied to one bot's virtual account. Replaying these rebuilds the ledger fills."""

    __tablename__ = "order_allocations"

    id: Mapped[int] = mapped_column(primary_key=True)
    client_order_id: Mapped[str] = mapped_column(ForeignKey("orders.client_order_id"))
    strategy_id: Mapped[str] = mapped_column(String(64))
    symbol: Mapped[str] = mapped_column(String(32))
    signed_quantity: Mapped[Decimal] = mapped_column(DecimalString)
    price: Mapped[Decimal] = mapped_column(DecimalString)
    fee: Mapped[Decimal] = mapped_column(DecimalString)
    internal: Mapped[bool]
    stop_price: Mapped[Decimal | None] = mapped_column(DecimalString, nullable=True)
    risk_budget: Mapped[Decimal | None] = mapped_column(DecimalString, nullable=True)
    reason: Mapped[str] = mapped_column(String(24), default="signal")
    created_at: Mapped[datetime] = mapped_column(UTCDateTime)


class LedgerEventRow(Base):
    """A change to the virtual books that is not a fill: a stop move or a funding payment.

    ``after_allocation_id`` is the id of the last allocation applied when the event happened, so a
    replay can put the event back in its exact place between fills.
    """

    __tablename__ = "ledger_events"

    id: Mapped[int] = mapped_column(primary_key=True)
    kind: Mapped[str] = mapped_column(String(16))  # stop_move | funding
    strategy_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    symbol: Mapped[str] = mapped_column(String(32))
    value: Mapped[Decimal] = mapped_column(DecimalString)  # new stop price, or funding rate
    mark_price: Mapped[Decimal | None] = mapped_column(DecimalString, nullable=True)  # funding
    after_allocation_id: Mapped[int] = mapped_column(default=0, server_default="0")
    created_at: Mapped[datetime] = mapped_column(UTCDateTime)


class AppStateRow(Base):
    """Small durable key-value state: risk state snapshot, exchange stop ids, startup status."""

    __tablename__ = "app_state"

    key: Mapped[str] = mapped_column(String(64), primary_key=True)
    value: Mapped[dict[str, object]] = mapped_column(JSON, default=dict)
    updated_at: Mapped[datetime] = mapped_column(UTCDateTime)


class OrderEventRow(Base):
    """Audit trail: one row per state transition or notable event."""

    __tablename__ = "order_events"

    id: Mapped[int] = mapped_column(primary_key=True)
    client_order_id: Mapped[str] = mapped_column(ForeignKey("orders.client_order_id"))
    from_state: Mapped[str | None] = mapped_column(String(24), nullable=True)
    to_state: Mapped[str] = mapped_column(String(24))
    detail: Mapped[dict[str, object]] = mapped_column(JSON, default=dict)
    created_at: Mapped[datetime] = mapped_column(UTCDateTime)


class Fill(Base):
    __tablename__ = "fills"

    id: Mapped[int] = mapped_column(primary_key=True)
    order_id: Mapped[int] = mapped_column(ForeignKey("orders.id"))
    exchange_fill_id: Mapped[str] = mapped_column(String(64), unique=True)
    quantity: Mapped[Decimal] = mapped_column(DecimalString)
    price: Mapped[Decimal] = mapped_column(DecimalString)
    fee: Mapped[Decimal] = mapped_column(DecimalString)
    exchange_time: Mapped[datetime] = mapped_column(UTCDateTime)


class ExchangePosition(Base):
    __tablename__ = "positions_exchange"

    id: Mapped[int] = mapped_column(primary_key=True)
    symbol: Mapped[str] = mapped_column(String(32))
    position_side: Mapped[str] = mapped_column(String(8))
    quantity: Mapped[Decimal] = mapped_column(DecimalString)
    entry_price: Mapped[Decimal] = mapped_column(DecimalString)
    observed_at: Mapped[datetime] = mapped_column(UTCDateTime)


class VirtualPosition(Base):
    __tablename__ = "virtual_positions"
    __table_args__ = (UniqueConstraint("virtual_account_id", "symbol", "side"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    virtual_account_id: Mapped[str] = mapped_column(
        ForeignKey("virtual_accounts.virtual_account_id")
    )
    symbol: Mapped[str] = mapped_column(String(32))
    side: Mapped[str] = mapped_column(String(8))
    quantity: Mapped[Decimal] = mapped_column(DecimalString)
    avg_entry_price: Mapped[Decimal] = mapped_column(DecimalString)
    updated_at: Mapped[datetime] = mapped_column(UTCDateTime)


class LedgerEntry(Base):
    __tablename__ = "ledger_entries"
    __table_args__ = (Index("ix_ledger_account_time", "virtual_account_id", "created_at"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    virtual_account_id: Mapped[str] = mapped_column(
        ForeignKey("virtual_accounts.virtual_account_id")
    )
    entry_type: Mapped[str] = mapped_column(String(24))  # balance|fee|funding|realized_pnl
    amount: Mapped[Decimal] = mapped_column(DecimalString)
    fill_id: Mapped[int | None] = mapped_column(ForeignKey("fills.id"), nullable=True)
    created_at: Mapped[datetime] = mapped_column(UTCDateTime)


class EquitySnapshot(Base):
    __tablename__ = "equity_snapshots"

    id: Mapped[int] = mapped_column(primary_key=True)
    virtual_account_id: Mapped[str | None] = mapped_column(
        String(32), nullable=True
    )  # NULL = portfolio
    equity: Mapped[Decimal] = mapped_column(DecimalString)
    snapshot_at: Mapped[datetime] = mapped_column(UTCDateTime)


class RiskEvent(Base):
    __tablename__ = "risk_events"

    id: Mapped[int] = mapped_column(primary_key=True)
    event_type: Mapped[str] = mapped_column(String(32))  # approval|rejection|limit|kill_switch
    virtual_account_id: Mapped[str | None] = mapped_column(String(32), nullable=True)
    detail: Mapped[dict[str, object]] = mapped_column(JSON, default=dict)
    created_at: Mapped[datetime] = mapped_column(UTCDateTime)


class ReconciliationRun(Base):
    __tablename__ = "reconciliation_runs"

    id: Mapped[int] = mapped_column(primary_key=True)
    started_at: Mapped[datetime] = mapped_column(UTCDateTime)
    finished_at: Mapped[datetime | None] = mapped_column(UTCDateTime, nullable=True)
    status: Mapped[str] = mapped_column(String(16))
    differences: Mapped[dict[str, object]] = mapped_column(JSON, default=dict)


class SystemEvent(Base):
    __tablename__ = "system_events"

    id: Mapped[int] = mapped_column(primary_key=True)
    event_type: Mapped[str] = mapped_column(String(32))  # startup|shutdown|error|operator_action
    message: Mapped[str] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(UTCDateTime)


class BacktestRun(Base):
    __tablename__ = "backtest_runs"

    id: Mapped[int] = mapped_column(primary_key=True)
    strategy_id: Mapped[str] = mapped_column(String(64))
    strategy_version: Mapped[str] = mapped_column(String(32))
    data_start: Mapped[datetime] = mapped_column(UTCDateTime)
    data_end: Mapped[datetime] = mapped_column(UTCDateTime)
    parameters: Mapped[dict[str, object]] = mapped_column(JSON, default=dict)
    metrics: Mapped[dict[str, object]] = mapped_column(JSON, default=dict)
    created_at: Mapped[datetime] = mapped_column(UTCDateTime)
