"""Persistence for orders, per-bot requests, applied allocations and the audit trail.

Every write is one transaction. ``create_order`` commits BEFORE the Order Manager touches the
network (idempotency key persisted first, plan 7.2). ``transition`` validates the state machine,
updates the order, appends allocations and writes the audit event atomically.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from decimal import Decimal
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session, sessionmaker

from hedge_fund.database.models import (
    Order,
    OrderAllocationRow,
    OrderEventRow,
    OrderRequestRow,
    ReconciliationRun,
    SystemEvent,
)
from hedge_fund.execution.states import TERMINAL_STATES, OrderState, assert_transition

_UPDATABLE = frozenset(
    {"exchange_order_id", "filled_quantity", "avg_price", "fee_total", "recon_attempts"}
)


def _dt(ms: int) -> datetime:
    return datetime.fromtimestamp(ms / 1000, tz=UTC)


@dataclass(frozen=True)
class OrderRecord:
    client_order_id: str
    state: OrderState
    symbol: str
    side: str  # BUY | SELL | NONE (a batch that nets to zero)
    quantity: Decimal  # external quantity
    filled_quantity: Decimal
    avg_price: Decimal
    fee_total: Decimal
    reduce_only: bool
    exchange_order_id: str | None
    recon_attempts: int


@dataclass(frozen=True)
class RequestRecord:
    strategy_id: str
    signed_quantity: Decimal
    kind: str
    stop_price: Decimal | None
    risk_budget: Decimal | None
    external_capacity: Decimal


@dataclass(frozen=True)
class AllocationRecord:
    client_order_id: str
    strategy_id: str
    symbol: str
    signed_quantity: Decimal
    price: Decimal
    fee: Decimal
    internal: bool
    stop_price: Decimal | None
    risk_budget: Decimal | None
    reason: str = "signal"
    time_ms: int = 0


def _record(row: Order) -> OrderRecord:
    return OrderRecord(
        client_order_id=row.client_order_id,
        state=OrderState(row.state),
        symbol=row.symbol,
        side=row.side,
        quantity=row.quantity,
        filled_quantity=row.filled_quantity,
        avg_price=row.avg_price,
        fee_total=row.fee_total,
        reduce_only=row.reduce_only,
        exchange_order_id=row.exchange_order_id,
        recon_attempts=row.recon_attempts,
    )


class OrderStore:
    def __init__(self, session_factory: sessionmaker[Session]) -> None:
        self._factory = session_factory

    # ------------------------------------------------------------------------------ writes
    def next_sequence(self) -> int:
        with self._factory() as session:
            last = session.scalar(select(Order.id).order_by(Order.id.desc()).limit(1))
            return (last or 0) + 1

    def create_order(
        self,
        *,
        client_order_id: str,
        symbol: str,
        side: str,
        quantity: Decimal,
        reduce_only: bool,
        requests: Sequence[RequestRecord],
        now_ms: int,
    ) -> None:
        with self._factory.begin() as session:
            session.add(
                Order(
                    client_order_id=client_order_id,
                    state=OrderState.CREATED.value,
                    symbol=symbol,
                    side=side,
                    quantity=quantity,
                    reduce_only=reduce_only,
                    created_at=_dt(now_ms),
                    updated_at=_dt(now_ms),
                )
            )
            session.flush()
            for r in requests:
                session.add(
                    OrderRequestRow(
                        client_order_id=client_order_id,
                        strategy_id=r.strategy_id,
                        signed_quantity=r.signed_quantity,
                        kind=r.kind,
                        stop_price=r.stop_price,
                        risk_budget=r.risk_budget,
                        external_capacity=r.external_capacity,
                    )
                )
            session.add(
                OrderEventRow(
                    client_order_id=client_order_id,
                    from_state=None,
                    to_state=OrderState.CREATED.value,
                    detail={},
                    created_at=_dt(now_ms),
                )
            )

    def transition(
        self,
        client_order_id: str,
        new_state: OrderState,
        now_ms: int,
        *,
        detail: Mapping[str, Any] | None = None,
        updates: Mapping[str, Any] | None = None,
        allocations: Sequence[AllocationRecord] = (),
    ) -> OrderRecord:
        """Validate and apply a state change, order updates and allocations in one transaction."""
        bad = set(updates or {}) - _UPDATABLE
        if bad:
            raise ValueError(f"fields cannot be updated this way: {sorted(bad)}")
        with self._factory.begin() as session:
            row = session.scalar(select(Order).where(Order.client_order_id == client_order_id))
            if row is None:
                raise KeyError(client_order_id)
            old = OrderState(row.state)
            assert_transition(old, new_state)
            row.state = new_state.value
            row.updated_at = _dt(now_ms)
            for key, value in (updates or {}).items():
                setattr(row, key, value)
            for a in allocations:
                session.add(
                    OrderAllocationRow(
                        client_order_id=client_order_id,
                        strategy_id=a.strategy_id,
                        symbol=a.symbol,
                        signed_quantity=a.signed_quantity,
                        price=a.price,
                        fee=a.fee,
                        internal=a.internal,
                        stop_price=a.stop_price,
                        risk_budget=a.risk_budget,
                        reason=a.reason,
                        created_at=_dt(a.time_ms or now_ms),
                    )
                )
            session.add(
                OrderEventRow(
                    client_order_id=client_order_id,
                    from_state=old.value,
                    to_state=new_state.value,
                    detail=dict(detail or {}),
                    created_at=_dt(now_ms),
                )
            )
            session.flush()
            return _record(row)

    def system_event(self, event_type: str, message: str, now_ms: int) -> None:
        with self._factory.begin() as session:
            session.add(SystemEvent(event_type=event_type, message=message, created_at=_dt(now_ms)))

    def record_reconciliation(
        self, started_ms: int, finished_ms: int, status: str, differences: Mapping[str, Any]
    ) -> None:
        with self._factory.begin() as session:
            session.add(
                ReconciliationRun(
                    started_at=_dt(started_ms),
                    finished_at=_dt(finished_ms),
                    status=status,
                    differences=dict(differences),
                )
            )

    # ------------------------------------------------------------------------------- reads
    def get(self, client_order_id: str) -> OrderRecord:
        with self._factory() as session:
            row = session.scalar(select(Order).where(Order.client_order_id == client_order_id))
            if row is None:
                raise KeyError(client_order_id)
            return _record(row)

    def active_orders(self) -> list[OrderRecord]:
        terminal = [s.value for s in TERMINAL_STATES]
        with self._factory() as session:
            rows = session.scalars(
                select(Order).where(Order.state.not_in(terminal)).order_by(Order.id)
            ).all()
            return [_record(r) for r in rows]

    def requests(self, client_order_id: str) -> list[RequestRecord]:
        with self._factory() as session:
            rows = session.scalars(
                select(OrderRequestRow)
                .where(OrderRequestRow.client_order_id == client_order_id)
                .order_by(OrderRequestRow.id)
            ).all()
            return [
                RequestRecord(
                    r.strategy_id,
                    r.signed_quantity,
                    r.kind,
                    r.stop_price,
                    r.risk_budget,
                    r.external_capacity,
                )
                for r in rows
            ]

    def allocations(self, client_order_id: str | None = None) -> list[AllocationRecord]:
        """Applied allocations in the order they were applied (for one order, or all of them)."""
        with self._factory() as session:
            query = select(OrderAllocationRow).order_by(OrderAllocationRow.id)
            if client_order_id is not None:
                query = query.where(OrderAllocationRow.client_order_id == client_order_id)
            return [
                AllocationRecord(
                    a.client_order_id,
                    a.strategy_id,
                    a.symbol,
                    a.signed_quantity,
                    a.price,
                    a.fee,
                    a.internal,
                    a.stop_price,
                    a.risk_budget,
                    a.reason,
                    round(a.created_at.timestamp() * 1000),
                )
                for a in session.scalars(query).all()
            ]

    def events(self, client_order_id: str) -> list[tuple[str | None, str, dict[str, Any]]]:
        with self._factory() as session:
            rows = session.scalars(
                select(OrderEventRow)
                .where(OrderEventRow.client_order_id == client_order_id)
                .order_by(OrderEventRow.id)
            ).all()
            return [(r.from_state, r.to_state, dict(r.detail)) for r in rows]
