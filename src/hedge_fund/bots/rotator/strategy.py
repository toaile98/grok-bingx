"""Rotator SKELETON. Spec: docs/strategies/rotator.md v0.1.0 (DRAFT, BLOCKED).

No trading logic yet. The spec is blocked on a multi-symbol backtest engine and on universe data
with survivorship limits. Rotator is portfolio-level, so its real interface is not the single-symbol
``on_bar`` below; that changes with the spec. This class never emits an intent.
"""

from __future__ import annotations

from collections.abc import Sequence

from hedge_fund.backtesting.models import Intent, OpenPosition
from hedge_fund.exchange.bingx_rest import Candle


class Rotator:
    def __init__(self) -> None:
        self.name = "rotator_skeleton"

    def on_bar(self, history: Sequence[Candle], position: OpenPosition | None) -> Intent | None:
        return None
