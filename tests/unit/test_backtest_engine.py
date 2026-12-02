from collections.abc import Sequence
from decimal import Decimal

import pytest

from hedge_fund.backtesting.engine import run_backtest
from hedge_fund.backtesting.models import (
    BacktestConfig,
    FundingEvent,
    InstrumentRules,
    Intent,
    OpenPosition,
)
from hedge_fund.exchange.bingx_rest import Candle
from hedge_fund.research.indicators import atr, sma

HOUR = 3_600_000
T0 = 1_780_000_000_000 - (1_780_000_000_000 % HOUR)
SLIP = Decimal("0.0005")
TAKER = Decimal("0.0005")


def rules() -> InstrumentRules:
    return InstrumentRules(
        symbol="BTC-USDT",
        quantity_precision=4,
        min_quantity=Decimal("0.0001"),
        min_notional_usdt=Decimal("2"),
        maker_fee_rate=Decimal("0.0002"),
        taker_fee_rate=TAKER,
    )


def config(equity: str = "2000") -> BacktestConfig:
    return BacktestConfig(initial_equity=Decimal(equity), interval_ms=HOUR, slippage_rate=SLIP)


def b(
    i: int, open_: str, high: str | None = None, low: str | None = None, close: str | None = None
) -> Candle:
    o = Decimal(open_)
    c = Decimal(close) if close is not None else o
    h = Decimal(high) if high is not None else max(o, c) + Decimal("1")
    lo = Decimal(low) if low is not None else min(o, c) - Decimal("1")
    return Candle(open_time_ms=T0 + i * HOUR, open=o, high=h, low=lo, close=c, volume=Decimal(10))


class Scripted:
    """Emits intents by bar index and records how much history it was shown."""

    name = "scripted"

    def __init__(self, plan: dict[int, Intent]) -> None:
        self.plan = plan
        self.history_lengths: list[int] = []
        self.last_bars: list[int] = []

    def on_bar(self, history: Sequence[Candle], position: OpenPosition | None) -> Intent | None:
        self.history_lengths.append(len(history))
        self.last_bars.append(history[-1].open_time_ms)
        return self.plan.get(len(history) - 1)


# ----------------------------------------------------------------- timing and look-ahead
def test_intent_fills_at_next_bar_open_with_slippage() -> None:
    candles = [b(0, "100"), b(1, "100"), b(2, "100"), b(3, "105"), b(4, "106"), b(5, "107")]
    strat = Scripted({2: Intent("enter_long", stop_price=Decimal("90"))})
    result = run_backtest(candles, strat, config(), rules())
    (trade,) = result.trades
    assert (
        trade.entry_time_ms == candles[3].open_time_ms
    )  # decided at bar 2 close, filled at bar 3 open
    assert trade.entry_price == Decimal("105") * (1 + SLIP)


def test_strategy_only_sees_closed_bars_up_to_current() -> None:
    candles = [b(i, "100") for i in range(6)]
    strat = Scripted({})
    run_backtest(candles, strat, config(), rules())
    assert strat.history_lengths == [1, 2, 3, 4, 5, 6]
    assert strat.last_bars == [c.open_time_ms for c in candles]


def test_intent_on_last_bar_never_executes() -> None:
    candles = [b(i, "100") for i in range(4)]
    result = run_backtest(
        candles, Scripted({3: Intent("enter_long", stop_price=Decimal("90"))}), config(), rules()
    )
    assert result.trades == []
    assert result.final_equity == Decimal("2000")


def test_warmup_bars_never_trade() -> None:
    candles = [b(i, "100") for i in range(8)]
    plan = {1: Intent("enter_long", stop_price=Decimal("90")), 5: Intent("exit")}
    result = run_backtest(candles, Scripted(plan), config(), rules(), evaluate_from_index=4)
    assert result.trades == []
    assert result.equity_curve[0].time_ms == candles[4].open_time_ms


def test_entry_intent_requires_stop() -> None:
    with pytest.raises(ValueError):
        Intent("enter_long")


def test_gapped_candles_are_refused() -> None:
    candles = [b(0, "100"), b(2, "100")]
    with pytest.raises(ValueError):
        run_backtest(candles, Scripted({}), config(), rules())


# ----------------------------------------------------------------- stops and gaps
def test_stop_fills_at_stop_with_adverse_slippage() -> None:
    candles = [
        b(0, "100"),
        b(1, "100"),
        b(2, "100", low="94"),  # entry at bar 2 open; bar 2 range pierces the 95 stop
        b(3, "100"),
    ]
    result = run_backtest(
        candles, Scripted({1: Intent("enter_long", stop_price=Decimal("95"))}), config(), rules()
    )
    (trade,) = result.trades
    assert trade.exit_reason == "stop"
    assert trade.exit_price == Decimal("95") * (1 - SLIP)


def test_gap_through_stop_fills_at_open_not_at_stop() -> None:
    candles = [
        b(0, "100"),
        b(1, "100"),
        b(2, "100"),  # entry at this open
        b(3, "80", high="81", low="78"),  # gaps far below the 85 stop
    ]
    result = run_backtest(
        candles, Scripted({1: Intent("enter_long", stop_price=Decimal("85"))}), config(), rules()
    )
    (trade,) = result.trades
    assert trade.exit_reason == "stop"
    assert trade.exit_price == Decimal("80") * (1 - SLIP)


def test_long_stop_must_be_below_entry() -> None:
    candles = [b(0, "100"), b(1, "100"), b(2, "100"), b(3, "100")]
    result = run_backtest(
        candles, Scripted({1: Intent("enter_long", stop_price=Decimal("150"))}), config(), rules()
    )
    assert result.trades == []
    assert result.rejected_entries and "stop" in result.rejected_entries[0].reason


# ----------------------------------------------------------------- costs and accounting
def test_fees_and_pnl_reconcile_to_final_equity() -> None:
    candles = [b(0, "100"), b(1, "100"), b(2, "100"), b(3, "110"), b(4, "120"), b(5, "115")]
    plan = {1: Intent("enter_long", stop_price=Decimal("90")), 3: Intent("exit")}
    result = run_backtest(candles, Scripted(plan), config(), rules())
    (trade,) = result.trades
    assert trade.exit_reason == "signal"
    assert (
        trade.fees
        == trade.entry_price * trade.quantity * TAKER + trade.exit_price * trade.quantity * TAKER
    )
    assert result.final_equity == Decimal("2000") + sum(
        (t.net_pnl for t in result.trades), Decimal(0)
    )
    assert result.fees_total == trade.fees


def test_end_of_data_closes_open_position() -> None:
    candles = [b(0, "100"), b(1, "100"), b(2, "100"), b(3, "100", close="110")]
    result = run_backtest(
        candles, Scripted({1: Intent("enter_long", stop_price=Decimal("90"))}), config(), rules()
    )
    (trade,) = result.trades
    assert trade.exit_reason == "end_of_data"
    assert trade.exit_price == Decimal("110") * (1 - SLIP)
    assert result.equity_curve[-1].equity == result.final_equity


def test_long_funding_is_paid_when_rate_positive() -> None:
    candles = [b(i, "100") for i in range(6)]
    funding = [
        FundingEvent(
            time_ms=candles[3].open_time_ms, rate=Decimal("0.0001"), mark_price=Decimal("100")
        )
    ]
    result = run_backtest(
        candles,
        Scripted({1: Intent("enter_long", stop_price=Decimal("90"))}),
        config(),
        rules(),
        funding=funding,
    )
    (trade,) = result.trades
    assert trade.funding == -(Decimal("0.0001") * trade.quantity * Decimal("100"))
    assert trade.funding < 0


def test_short_receives_funding_when_rate_positive() -> None:
    candles = [b(i, "100") for i in range(6)]
    funding = [
        FundingEvent(
            time_ms=candles[3].open_time_ms, rate=Decimal("0.0001"), mark_price=Decimal("100")
        )
    ]
    result = run_backtest(
        candles,
        Scripted({1: Intent("enter_short", stop_price=Decimal("110"))}),
        config(),
        rules(),
        funding=funding,
    )
    (trade,) = result.trades
    assert trade.funding > 0


def test_rejected_when_minimum_notional_not_reached() -> None:
    candles = [b(0, "100"), b(1, "100"), b(2, "100"), b(3, "100")]
    # equity 2 -> risk budget 0.02 -> ~0.0167 BTC -> notional ~1.67 USDT, below the 2 USDT minimum
    result = run_backtest(
        candles, Scripted({1: Intent("enter_long", stop_price=Decimal("99"))}), config("2"), rules()
    )
    assert result.trades == []
    assert result.rejected_entries and "minimum" in result.rejected_entries[0].reason


def test_second_entry_while_open_is_rejected_not_stacked() -> None:
    candles = [b(i, "100") for i in range(6)]
    plan = {
        1: Intent("enter_long", stop_price=Decimal("90")),
        2: Intent("enter_long", stop_price=Decimal("90")),
    }
    result = run_backtest(candles, Scripted(plan), config(), rules())
    assert len(result.trades) == 1
    assert any("already open" in r.reason for r in result.rejected_entries)


# ----------------------------------------------------------------- indicators
def test_sma_is_causal_and_correct() -> None:
    values = [Decimal(x) for x in (1, 2, 3, 4)]
    assert sma(values, 2) == [None, Decimal("1.5"), Decimal("2.5"), Decimal("3.5")]


def test_atr_matches_manual_true_range_mean() -> None:
    highs = [Decimal(x) for x in (10, 12, 13)]
    lows = [Decimal(x) for x in (9, 10, 11)]
    closes = [Decimal(x) for x in (9.5, 11, 12)]
    values = atr(highs, lows, closes, 2)
    # TR0 = 1; TR1 = max(2, |12-9.5|, |10-9.5|) = 2.5; TR2 = max(2, |13-11|, |11-11|) = 2
    assert values[1] == Decimal("1.75")  # (1 + 2.5) / 2
    assert values[2] == Decimal("2.25")  # (2.5 + 2) / 2
