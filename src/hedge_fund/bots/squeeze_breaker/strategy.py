"""Squeeze Breaker SKELETON. Spec: docs/strategies/squeeze_breaker.md v0.1.0 (DRAFT, not approved).

No trading logic yet, by design: the spec must be reviewed and approved first. This class never
emits an intent, so the bot cannot trade even if it is enabled by mistake.
"""

from __future__ import annotations

from collections.abc import Sequence

from hedge_fund.backtesting.models import Intent, OpenPosition
from hedge_fund.exchange.bingx_rest import Candle


class SqueezeBreaker:
    def __init__(self) -> None:
        self.name = "squeeze_breaker_skeleton"

    def on_bar(self, history: Sequence[Candle], position: OpenPosition | None) -> Intent | None:
        return None
