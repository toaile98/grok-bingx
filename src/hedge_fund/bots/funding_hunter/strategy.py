"""Funding Hunter SKELETON. Spec: docs/strategies/funding_hunter.md v0.1.0 (DRAFT, BLOCKED).

No trading logic yet. The spec is blocked on the perp-only versus delta-neutral decision and on
funding history coverage. This class never emits an intent.
"""

from __future__ import annotations

from collections.abc import Sequence

from hedge_fund.backtesting.models import Intent, OpenPosition
from hedge_fund.exchange.bingx_rest import Candle


class FundingHunter:
    def __init__(self) -> None:
        self.name = "funding_hunter_skeleton"

    def on_bar(self, history: Sequence[Candle], position: OpenPosition | None) -> Intent | None:
        return None
