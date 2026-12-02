"""Squeeze Breaker unit tests (spec docs/strategies/squeeze_breaker.md v0.1.0, approved).

Synthetic series only. Performance is measured once, by scripts/run_squeeze_breaker_eval.py.
"""

from __future__ import annotations

from decimal import Decimal

import pytest

from hedge_fund.backtesting.models import Intent, OpenPosition
from hedge_fund.bots.squeeze_breaker import SqueezeBreaker, SqueezeBreakerParams
from hedge_fund.bots.squeeze_breaker.strategy import HOUR_MS
from hedge_fund.exchange.bingx_rest import Candle

D = Decimal
START = 1_700_000_000_000 - (1_700_000_000_000 % (4 * HOUR_MS))


def candles_from(closes: list[Decimal]) -> list[Candle]:
    return [
        Candle(START + i * HOUR_MS, c, c + D("0.5"), c - D("0.5"), c, D(1))
        for i, c in enumerate(closes)
    ]


def wide_then_tight(tight: str = "0.005", tight_bars: int = 30) -> list[Decimal]:
    """Steady volatility (+/-1 each bar), then a very tight range: a squeeze at the end."""
    closes = [D(100) + (D(1) if k % 2 else D(-1)) for k in range(300)]
    closes += [D(100) + (D(tight) if k % 2 else -D(tight)) for k in range(tight_bars)]
    return closes


def breakout_series(up: bool = True) -> list[Candle]:
    closes = wide_then_tight()
    closes.append(D(103) if up else D(97))
    return candles_from(closes)


def flat_position(candles: list[Candle], held_from: int, side: str = "LONG") -> OpenPosition:
    return OpenPosition(
        side=side,  # type: ignore[arg-type]
        quantity=D("0.001"),
        entry_price=candles[held_from].close,
        stop_price=D(1),
        entry_time_ms=candles[held_from].open_time_ms,
        entry_fee=D(0),
    )


def test_code_defaults_are_the_approved_spec_values() -> None:
    p = SqueezeBreakerParams()
    assert (p.bb_period, p.bb_std, p.width_lookback) == (20, D(2), 120)
    assert (p.squeeze_pctl, p.squeeze_window, p.atr_period) == (D("0.10"), 10, 14)
    assert (p.stop_atr_mult, p.max_hold_bars, p.cooldown_bars) == (D(2), 36, 6)
    assert (p.max_stop_distance, p.min_history) == (D("0.05"), 300)


def test_a_fresh_break_out_of_a_squeeze_is_a_long_entry() -> None:
    candles = breakout_series(up=True)
    intent = SqueezeBreaker().on_bar(candles, None)
    assert isinstance(intent, Intent) and intent.action == "enter_long"
    assert intent.stop_price is not None and intent.stop_price < candles[-1].close


def test_a_break_down_is_a_short_entry() -> None:
    candles = breakout_series(up=False)
    intent = SqueezeBreaker().on_bar(candles, None)
    assert isinstance(intent, Intent) and intent.action == "enter_short"
    assert intent.stop_price is not None and intent.stop_price > candles[-1].close


def test_no_entry_without_a_squeeze() -> None:
    # same breakout, but the volatility never compressed: the bands are not in the bottom 10%
    closes = [D(100) + (D(1) if k % 2 else D(-1)) for k in range(330)]
    closes.append(D(103))
    assert SqueezeBreaker().on_bar(candles_from(closes), None) is None


def test_no_entry_when_the_break_is_not_fresh() -> None:
    closes = wide_then_tight()
    closes.append(D(103))
    closes.append(D(104))  # the previous bar was already outside the band: not a fresh break
    assert SqueezeBreaker().on_bar(candles_from(closes), None) is None


def test_exit_when_the_close_returns_to_the_mid_band() -> None:
    closes = wide_then_tight()
    closes += [D(103), D(99)]  # break up, then back below the mid band
    candles = candles_from(closes)
    intent = SqueezeBreaker().on_bar(candles, flat_position(candles, len(candles) - 2))
    assert intent == Intent("exit")


def test_no_entry_inside_the_cooldown_after_an_exit() -> None:
    candles = breakout_series(up=True)
    assert SqueezeBreaker().on_bar(candles, None) is not None  # would enter without cooldown
    bot = SqueezeBreaker()
    bot.on_bar(candles[:-1], flat_position(candles, len(candles) - 3))  # in position
    assert bot.on_bar(candles, None) is None  # exit observed on this bar: cooldown


def test_no_decision_until_the_history_is_long_enough() -> None:
    assert SqueezeBreaker().on_bar(breakout_series()[:250], None) is None


@pytest.mark.parametrize("bad", [{"squeeze_pctl": D(0)}, {"min_history": 100}])
def test_invalid_parameters_are_refused(bad: dict[str, Decimal | int]) -> None:
    with pytest.raises(ValueError):
        SqueezeBreakerParams(**bad)  # type: ignore[arg-type]
