"""Wiring that makes the risk state survive a restart (Sprint 10)."""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from hedge_fund.execution.store import OrderStore
from hedge_fund.risk.state import RiskEvent, RiskState

RISK_STATE_KEY = "risk_state"


def attach_risk_persistence(
    state: RiskState, store: OrderStore, clock_ms: Callable[[], int]
) -> bool:
    """Load the saved risk state (if any) and keep saving it. True when something was restored.

    A restored kill switch, pause or daily halt stays on: only an operator turns them off.
    ``exchange_state_known`` is never restored, so a fresh process still has to reconcile.
    """
    saved = store.get_state(RISK_STATE_KEY)
    if saved is not None:
        state.restore(saved)

    def persist(snapshot: dict[str, Any]) -> None:
        store.set_state(RISK_STATE_KEY, snapshot, clock_ms())

    def sink(event: RiskEvent) -> None:
        store.record_risk_event(event.kind, event.strategy_id, event.detail, event.time_ms)

    state.attach_storage(persist, sink)
    return saved is not None
