import re
from decimal import Decimal
from pathlib import Path

import pytest

from hedge_fund.backtesting.engine import run_backtest
from hedge_fund.backtesting.models import BacktestConfig, InstrumentRules, OpenPosition
from hedge_fund.bots.trend_rider import TrendRider, TrendRiderParams
from hedge_fund.exchange.bingx_rest import Candle
from hedge_fund.research.indicators import atr

STEP = 14_400_000  # 4h
T0 = 1_700_000_000_000 - (1_700_000_000_000 % STEP)
D = Decimal


SPREAD = D("0.2")


def bar(i: int, close: Decimal, *, spread: Decimal = SPREAD) -> Candle:
    return Candle(T0 + i * STEP, close, close + spread, close - spread, close, D(1))


def ramp(n: int, start: Decimal, step: Decimal) -> list[Candle]:
    return [bar(i, start + step * i) for i in range(n)]


def with_last_close(candles: list[Candle], close: Decimal) -> list[Candle]:
    """Replace the final bar by one closing at ``close`` with a range covering the move."""
    i = len(candles) - 1
    prev = candles[-2].close
    return [
        *candles[:-1],
        Candle(
            T0 + i * STEP,
            prev,
            max(prev, close),
            min(prev, close) - D("0.2"),
            close,
            D(1),
        ),
    ]


def position(side: str, bars_ago: int, last_index: int) -> OpenPosition:
    return OpenPosition(
        side=side,  # type: ignore[arg-type]
        quantity=D(1),
        entry_price=D(100),
        stop_price=D(90),
        entry_time_ms=T0 + (last_index - bars_ago) * STEP,
        entry_fee=D(0),
    )


UP = ramp(260, D(100), D("0.1"))
DOWN = ramp(260, D(200), D("-0.1"))


def test_params_validation_and_min_history() -> None:
    assert TrendRiderParams().min_history == 220
    with pytest.raises(ValueError, match="trend_fast"):
        TrendRiderParams(trend_fast=200, trend_slow=200)
    with pytest.raises(ValueError, match="max_stop_distance"):
        TrendRiderParams(max_stop_distance=D("1.5"))
    with pytest.raises(ValueError, match="entry_n"):
        TrendRiderParams(entry_n=0)


def test_no_action_before_min_history() -> None:
    short = with_last_close(UP[:200], UP[199].close + 20)
    assert TrendRider().on_bar(short, None) is None


def test_long_entry_on_confirmed_breakout_with_atr_stop() -> None:
    history = with_last_close(UP, UP[-1].close + 5)
    intent = TrendRider().on_bar(history, None)
    assert intent is not None and intent.action == "enter_long"
    atr14 = atr(
        [c.high for c in history], [c.low for c in history], [c.close for c in history], 14
    )[-1]
    assert atr14 is not None
    assert intent.stop_price == history[-1].close - 3 * atr14


def test_no_long_when_close_does_not_break_the_55_bar_high() -> None:
    history = with_last_close(UP, UP[-1].close + D("0.05"))  # inside the prior range
    assert TrendRider().on_bar(history, None) is None


def test_no_long_breakout_against_a_downtrend() -> None:
    history = with_last_close(DOWN, DOWN[-1].close + 12)  # breaks 55-bar high, trend is down
    assert TrendRider().on_bar(history, None) is None


def test_short_entry_is_the_mirror() -> None:
    history = with_last_close(DOWN, DOWN[-1].close - 5)
    intent = TrendRider().on_bar(history, None)
    assert intent is not None and intent.action == "enter_short"
    assert intent.stop_price is not None and intent.stop_price > history[-1].close


def test_stop_distance_above_ten_percent_prohibits_entry() -> None:
    history = with_last_close(UP, UP[-1].close + 200)  # huge bar, huge ATR
    assert TrendRider().on_bar(history, None) is None


def test_channel_exit_for_long() -> None:
    history = with_last_close(UP, UP[-1].close - 3)  # closes below the lowest low of 20 bars
    intent = TrendRider().on_bar(history, position("LONG", 5, len(history) - 1))
    assert intent is not None and intent.action == "exit"


def test_no_exit_while_inside_channel_and_trend_intact() -> None:
    assert TrendRider().on_bar(UP, position("LONG", 5, len(UP) - 1)) is None


def test_trend_invalidation_exits_long_without_channel_break() -> None:
    # Falling 0.1 per bar: the close stays inside the 20-bar low, but SMA50 < SMA200.
    intent = TrendRider().on_bar(DOWN, position("LONG", 5, len(DOWN) - 1))
    assert intent is not None and intent.action == "exit"


def test_short_exits_on_channel_break_up() -> None:
    history = with_last_close(DOWN, DOWN[-1].close + 3)
    intent = TrendRider().on_bar(history, position("SHORT", 5, len(history) - 1))
    assert intent is not None and intent.action == "exit"


def test_time_exit_at_180_bars_but_not_at_179() -> None:
    last = len(UP) - 1
    assert TrendRider().on_bar(UP, position("LONG", 178, last)) is None  # 179 bars held
    exit_intent = TrendRider().on_bar(UP, position("LONG", 179, last))  # 180 bars held
    assert exit_intent is not None and exit_intent.action == "exit"


def test_cooldown_blocks_entry_for_six_bars_after_an_exit() -> None:
    strategy = TrendRider()
    strategy.on_bar(UP[:250], position("LONG", 3, 249))  # in a position
    strategy.on_bar(UP[:251], None)  # flat now: exit seen at bar 250

    def breakout(length: int) -> list[Candle]:
        return with_last_close(UP[:length], UP[length - 1].close + 5)

    assert strategy.on_bar(breakout(255), None) is None  # bar 254: 4 bars after the exit
    assert strategy.on_bar(breakout(256), None) is None  # bar 255: 5 bars
    allowed = strategy.on_bar(breakout(257), None)  # bar 256: 6 bars
    assert allowed is not None and allowed.action == "enter_long"


def test_no_cooldown_if_there_was_never_a_position() -> None:
    history = with_last_close(UP, UP[-1].close + 5)
    intent = TrendRider().on_bar(history, None)
    assert intent is not None


def test_runs_inside_the_backtest_engine_and_trades_the_breakout() -> None:
    rules = InstrumentRules("BTC-USDT", 4, D("0.0001"), D(2), D("0.0002"), D("0.0005"))
    config = BacktestConfig(initial_equity=D(2000), interval_ms=STEP)
    # Slow rise (no breakout: each high sits above the next close), then acceleration that
    # breaks the 55-bar high, then a sharp fall.
    closes: list[Decimal] = []
    price = D(100)
    for i in range(290):
        price += D("0.1") if i < 230 else (D(1) if i < 250 else D(-2))
        closes.append(price)
    candles = [bar(i, c) for i, c in enumerate(closes)]
    result = run_backtest(candles, TrendRider(), config, rules, evaluate_from_index=0)
    assert result.trades, "a long ramp followed by a fall must produce at least one trade"
    assert result.trades[0].side == "LONG"
    assert result.trades[0].entry_time_ms > candles[219].open_time_ms  # not before min_history


def test_spec_document_and_code_defaults_agree() -> None:
    doc = Path("docs/strategies/trend_rider.md").read_text(encoding="utf-8")
    p = TrendRiderParams()
    expected = {
        "ENTRY_N": p.entry_n,
        "EXIT_N": p.exit_n,
        "TREND_FAST": p.trend_fast,
        "TREND_SLOW": p.trend_slow,
        "SLOPE_LOOKBACK": p.slope_lookback,
        "ATR_PERIOD": p.atr_period,
        "STOP_ATR_MULT": int(p.stop_atr_mult),
        "COOLDOWN_BARS": p.cooldown_bars,
        "MAX_HOLD_BARS": p.max_hold_bars,
    }
    for name, value in expected.items():
        found = re.findall(rf"`{name} = (\d+)`", doc)
        assert found, f"{name} missing from the spec"
        assert {int(v) for v in found} == {value}, f"{name} differs between spec and code"
    assert "10%" in doc and p.max_stop_distance == D("0.10")
