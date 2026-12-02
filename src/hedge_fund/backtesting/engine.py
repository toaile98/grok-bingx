"""Bar-by-bar backtest engine. Conservative by construction (plan section 12).

Timing rules (no look-ahead):
* A strategy sees only bars that have already CLOSED, i.e. ``history[-1]`` is the current bar and
  its close is known at its close time.
* An intent produced at bar ``i`` close executes at bar ``i+1`` open, with adverse slippage.
* Funding events inside a bar are applied at the bar open, before stop checks.
* Stops are checked against each bar's high/low after the open. A gap through the stop fills at
  the open (worse price), never at the stop. If a bar could hit either side, the stop is assumed
  to fire (conservative for the position being held).

Accounting: fees are taker fees on entry and exit notional. Funding is paid by longs and received
by shorts when the rate is positive (reverse when negative). Equity = realized equity plus
mark-to-market at bar close.
"""

from __future__ import annotations

from collections.abc import Sequence
from decimal import Decimal
from typing import Protocol

from hedge_fund.backtesting.models import (
    BacktestConfig,
    BacktestResult,
    EquityPoint,
    ExitReason,
    FundingEvent,
    InstrumentRules,
    Intent,
    OpenPosition,
    RejectedEntry,
    Side,
    Trade,
)
from hedge_fund.exchange.bingx_rest import Candle
from hedge_fund.risk.position_sizing import size_position


class Strategy(Protocol):
    name: str

    def on_bar(self, history: Sequence[Candle], position: OpenPosition | None) -> Intent | None:
        """Return an intent for the next bar's open, or None to do nothing.

        ``history`` ends with the bar that just closed. Do not mutate it.
        """
        ...


def _side_for(action: str) -> Side:
    return "LONG" if action == "enter_long" else "SHORT"


def run_backtest(
    candles: Sequence[Candle],
    strategy: Strategy,
    config: BacktestConfig,
    rules: InstrumentRules,
    *,
    funding: Sequence[FundingEvent] = (),
    evaluate_from_index: int = 0,
    symbol: str | None = None,
    interval: str = "1h",
) -> BacktestResult:
    """Run one strategy over ``candles``.

    Trades and equity are recorded from ``evaluate_from_index``.

    Bars before ``evaluate_from_index`` are warm-up: the strategy sees them but nothing trades.
    """
    if sorted(c.open_time_ms for c in candles) != [c.open_time_ms for c in candles]:
        raise ValueError("candles must be sorted ascending by open time")
    if any(
        b.open_time_ms - a.open_time_ms != config.interval_ms
        for a, b in zip(candles, candles[1:], strict=False)
    ):
        raise ValueError("candles must be contiguous (no gaps); repair or split the series first")

    result = BacktestResult(
        config=config,
        symbol=symbol or rules.symbol,
        interval=interval,
    )
    realized = config.initial_equity  # cash including realized PnL, fees and funding
    position: OpenPosition | None = None
    pending: Intent | None = None
    funding_by_bar = _bucket_funding(funding, candles, config.interval_ms)

    for i, bar in enumerate(candles):
        trading = i >= evaluate_from_index

        # 1. Execute the intent produced at the previous close, at this bar's open.
        if pending is not None and trading:
            position, realized = _execute_intent(
                pending, bar, position, realized, config, rules, result
            )
        pending = None

        # 2. Funding for this bar, paid/received at the open while the position is held.
        if position is not None and trading:
            for event in funding_by_bar.get(i, ()):
                payment = -position.sign * event.rate * position.quantity * event.mark_price
                position.funding_paid += payment
                realized += payment
                result.funding_total += payment

        # 3. Stop check against the bar range (conservative, see module docstring).
        if position is not None and trading:
            stop_fill = _stop_fill(position, bar, config.slippage_rate)
            if stop_fill is not None:
                realized = _close(
                    position, stop_fill, bar.open_time_ms, "stop", realized, rules, result
                )
                position = None

        # 4. Mark to market at close and record equity.
        if trading:
            equity = realized
            if position is not None:
                equity += position.sign * (bar.close - position.entry_price) * position.quantity
                result.bars_in_position += 1
            result.equity_curve.append(EquityPoint(bar.open_time_ms, equity))
            result.bars_evaluated += 1

        # 5. Strategy decision at close, using only closed bars (history ends at this bar).
        intent = strategy.on_bar(candles[: i + 1], position)
        if intent is not None and trading:
            pending = intent

    # Close any position still open at the end of the data at the last close.
    if position is not None and candles:
        last = candles[-1]
        realized = _close(
            position,
            last.close * (1 - config.slippage_rate * position.sign),
            last.open_time_ms,
            "end_of_data",
            realized,
            rules,
            result,
        )
        position = None
        if result.equity_curve:
            result.equity_curve[-1] = EquityPoint(last.open_time_ms, realized)

    result.final_equity = realized
    return result


def _execute_intent(
    intent: Intent,
    bar: Candle,
    position: OpenPosition | None,
    realized: Decimal,
    config: BacktestConfig,
    rules: InstrumentRules,
    result: BacktestResult,
) -> tuple[OpenPosition | None, Decimal]:
    if intent.action == "exit":
        if position is None:
            return None, realized
        fill = bar.open * (1 - config.slippage_rate * position.sign)
        realized = _close(position, fill, bar.open_time_ms, "signal", realized, rules, result)
        return None, realized

    if position is not None:
        result.rejected_entries.append(RejectedEntry(bar.open_time_ms, "position already open"))
        return position, realized

    side = _side_for(intent.action)
    fill = bar.open * (1 + config.slippage_rate * (1 if side == "LONG" else -1))
    if intent.stop_price is None:  # Intent validation guarantees this; fail loudly if not.
        raise ValueError("entry intent without stop_price")
    sizing = size_position(
        side=side,
        account_equity=realized,
        entry_price=fill,
        stop_price=intent.stop_price,
        risk_per_trade=config.risk_per_trade,
        max_loss_multiple=config.max_loss_multiple,
        max_leverage=config.max_leverage,
        slippage_rate=config.slippage_rate,
        rules=rules,
    )
    if not sizing.accepted:
        result.rejected_entries.append(RejectedEntry(bar.open_time_ms, sizing.reason))
        return None, realized

    entry_fee = sizing.notional * rules.taker_fee_rate
    result.fees_total += entry_fee
    result.traded_notional += sizing.notional
    realized -= entry_fee
    opened = OpenPosition(
        side=side,
        quantity=sizing.quantity,
        entry_price=fill,
        stop_price=intent.stop_price,
        entry_time_ms=bar.open_time_ms,
        entry_fee=entry_fee,
    )
    return opened, realized


def _stop_fill(position: OpenPosition, bar: Candle, slippage: Decimal) -> Decimal | None:
    if position.side == "LONG":
        if bar.low <= position.stop_price:
            # Gap-down through the stop fills at the open; otherwise at the stop. Adverse slippage.
            return min(bar.open, position.stop_price) * (1 - slippage)
        return None
    if bar.high >= position.stop_price:
        return max(bar.open, position.stop_price) * (1 + slippage)
    return None


def _close(
    position: OpenPosition,
    fill: Decimal,
    time_ms: int,
    reason: ExitReason,
    realized: Decimal,
    rules: InstrumentRules,
    result: BacktestResult,
) -> Decimal:
    """Close the position at ``fill``. Entry fee was already charged at entry."""
    gross = position.sign * (fill - position.entry_price) * position.quantity
    exit_notional = fill * position.quantity
    exit_fee = exit_notional * rules.taker_fee_rate
    result.fees_total += exit_fee
    result.traded_notional += exit_notional
    realized += gross - exit_fee
    result.trades.append(
        Trade(
            side=position.side,
            entry_time_ms=position.entry_time_ms,
            exit_time_ms=time_ms,
            quantity=position.quantity,
            entry_price=position.entry_price,
            exit_price=fill,
            gross_pnl=gross,
            fees=position.entry_fee + exit_fee,
            funding=position.funding_paid,
            exit_reason=reason,
        )
    )
    return realized


def _bucket_funding(
    funding: Sequence[FundingEvent], candles: Sequence[Candle], step_ms: int
) -> dict[int, list[FundingEvent]]:
    """Assign each funding event to the bar whose [open, open+step) window contains it."""
    if not candles:
        return {}
    first = candles[0].open_time_ms
    buckets: dict[int, list[FundingEvent]] = {}
    for event in funding:
        if event.time_ms < first:
            continue
        index = (event.time_ms - first) // step_ms
        if index < len(candles):
            buckets.setdefault(int(index), []).append(event)
    return buckets
