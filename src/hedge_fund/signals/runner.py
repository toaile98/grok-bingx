"""Bot runner: feeds closed bars to an existing strategy and passes its decisions to the pipeline.

It reuses the strategies exactly as the backtest engine does (``on_bar(history, position)`` returns
an ``Intent`` or nothing); only the execution side differs. The position a strategy sees is built
from the portfolio ledger, so cooldowns and exits behave as they did in the backtest.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from decimal import Decimal

from hedge_fund.backtesting.engine import Strategy
from hedge_fund.backtesting.models import OpenPosition
from hedge_fund.exchange.bingx_rest import Candle
from hedge_fund.portfolio.ledger import PortfolioLedger
from hedge_fund.signals.models import Signal
from hedge_fund.signals.pipeline import PipelineResult, SignalPipeline


def open_position_view(ledger: PortfolioLedger, bot_id: str, symbol: str) -> OpenPosition | None:
    account = ledger.accounts.get(bot_id)
    position = None if account is None else account.positions.get(symbol)
    if position is None:
        return None
    return OpenPosition(
        side=position.side,
        quantity=position.quantity,
        entry_price=position.entry_price,
        stop_price=position.stop_price,
        entry_time_ms=position.opened_ms,
        entry_fee=position.fees_paid,
        funding_paid=position.funding_paid,
    )


class BotRunner:
    def __init__(
        self,
        *,
        bot_id: str,
        symbol: str,
        strategy: Strategy,
        pipeline: SignalPipeline,
        ledger: PortfolioLedger,
        interval_ms: int,
        clock_ms: Callable[[], int],
    ) -> None:
        self._bot_id = bot_id
        self._symbol = symbol
        self._strategy = strategy
        self._pipeline = pipeline
        self._ledger = ledger
        self._interval_ms = interval_ms
        self._clock = clock_ms

    def on_bar_close(
        self, history: Sequence[Candle], marks: Mapping[str, Decimal]
    ) -> PipelineResult | None:
        """``history`` must end with the bar that just closed (closed bars only)."""
        last = history[-1]
        position = open_position_view(self._ledger, self._bot_id, self._symbol)
        intent = self._strategy.on_bar(history, position)
        if intent is None:
            return None
        signal = Signal(
            bot_id=self._bot_id,
            symbol=self._symbol,
            action=intent.action,
            bar_close_ms=last.open_time_ms + self._interval_ms,
            reference_price=last.close,
            stop_price=intent.stop_price,
            created_ms=self._clock(),
        )
        return self._pipeline.process(signal, marks)
