"""Order lifecycle (plan section 7.1). Every state change goes through ``assert_transition``."""

from __future__ import annotations

from enum import StrEnum


class OrderState(StrEnum):
    CREATED = "CREATED"
    VALIDATING = "VALIDATING"
    REJECTED = "REJECTED"
    APPROVED = "APPROVED"
    SUBMITTED = "SUBMITTED"
    ACKNOWLEDGED = "ACKNOWLEDGED"
    PARTIALLY_FILLED = "PARTIALLY_FILLED"
    FILLED = "FILLED"
    CANCELED = "CANCELED"
    UNKNOWN = "UNKNOWN"
    RECONCILING = "RECONCILING"


S = OrderState

TERMINAL_STATES = frozenset({S.REJECTED, S.FILLED, S.CANCELED})

_FROM_EXCHANGE = frozenset({S.ACKNOWLEDGED, S.PARTIALLY_FILLED, S.FILLED, S.CANCELED})

TRANSITIONS: dict[OrderState, frozenset[OrderState]] = {
    S.CREATED: frozenset({S.VALIDATING}),
    S.VALIDATING: frozenset({S.REJECTED, S.APPROVED}),
    # APPROVED -> FILLED covers a batch that nets to zero and never reaches the exchange.
    # APPROVED -> CANCELED is used only by recovery: nothing was persisted or sent for it.
    S.APPROVED: frozenset({S.SUBMITTED, S.FILLED, S.CANCELED}),
    S.SUBMITTED: _FROM_EXCHANGE | {S.REJECTED, S.UNKNOWN},
    S.ACKNOWLEDGED: _FROM_EXCHANGE | {S.UNKNOWN},
    S.PARTIALLY_FILLED: _FROM_EXCHANGE | {S.UNKNOWN},
    S.UNKNOWN: frozenset({S.RECONCILING}),
    S.RECONCILING: _FROM_EXCHANGE | {S.REJECTED, S.UNKNOWN},
    S.REJECTED: frozenset(),
    S.FILLED: frozenset(),
    S.CANCELED: frozenset(),
}


class InvalidTransitionError(ValueError):
    pass


def assert_transition(old: OrderState, new: OrderState) -> None:
    if new not in TRANSITIONS[old]:
        raise InvalidTransitionError(f"{old} -> {new} is not allowed")
