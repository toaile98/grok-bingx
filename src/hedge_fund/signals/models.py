"""The signal: one strategy decision, taken at the close of a bar."""

from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal

from hedge_fund.backtesting.models import IntentAction


@dataclass(frozen=True)
class Signal:
    bot_id: str
    symbol: str
    action: IntentAction
    bar_close_ms: int  # close time of the bar that produced the decision
    reference_price: Decimal  # last close; the Risk Engine sizes from it
    stop_price: Decimal | None = None
    created_ms: int = 0

    @property
    def signal_id(self) -> str:
        """Deterministic: the same bot, symbol, bar and action always give the same id.

        That makes it the idempotency key of the signal path: a repeated decision for the same bar
        is recognised and never turns into a second order.
        """
        return f"{self.bot_id}|{self.symbol}|{self.bar_close_ms}|{self.action}"
