"""Normalisation of BingX order status names.

REST and WebSocket spell some states differently (``PARTIALLYFILLED`` vs ``PARTIALLY_FILLED``,
``CANCELLED`` vs ``CANCELED``), and a reference project saw VST return both spellings. Anything
not recognised maps to ``UNKNOWN``. ``UNKNOWN`` must never be treated as filled or as terminal:
the caller reconciles against the exchange instead of guessing.
"""

from __future__ import annotations

from typing import Literal

OrderStatusClass = Literal["OPEN", "PARTIAL", "FILLED", "TERMINAL", "UNKNOWN"]

_OPEN = frozenset({"PENDING", "NEW"})
_PARTIAL = frozenset({"PARTIALLY_FILLED", "PARTIALLYFILLED", "PARTIAL_FILLED", "PARTIALFILLED"})
_FILLED = frozenset({"FILLED"})
_TERMINAL = frozenset({"CANCELED", "CANCELLED", "EXPIRED", "REJECTED", "FAILED"})


def classify_order_status(value: object) -> OrderStatusClass:
    status = str(value or "").strip().upper()
    if status in _OPEN:
        return "OPEN"
    if status in _PARTIAL:
        return "PARTIAL"
    if status in _FILLED:
        return "FILLED"
    if status in _TERMINAL:
        return "TERMINAL"
    return "UNKNOWN"
