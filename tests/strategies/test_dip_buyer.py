"""Dip Buyer (spec docs/strategies/dip_buyer.md v0.1.0, approved 2026-12-02): unit tests.

These check the code against the spec on small synthetic series. They do not measure performance.
That is the acceptance run (scripts/run_dip_buyer_eval.py), done once on the pre-registered
settings.
"""

from __future__ import annotations

from decimal import Decimal

import pytest

from hedge_fund.backtesting.models import Intent, OpenPosition
from hedge_fund.bots.dip_buyer import DipBuyer, DipBuyerParams
from hedge_fund.bots.dip_buyer.strategy import HOUR_MS, _complete_htf_closes
from hedge_fund.exchange.bingx_rest import Candle

D = Decimal
START = 1_700_000_000_000 - (1_700_000_000_000 % (4 * HOUR_MS))  # aligned to a 4h boundary
N = 1000


def candles_from(closes: list[Decimal]) -> list[Candle]:
    return [
        Candle(START + i * HOUR_MS, c, c + D("0.5"), c - D("0.5"), c, D(1))
        for i, c in enumerate(closes)
    ]


def base(slope: str = "0.05", n: int = N) -> list[Decimal]:
    return [D(100) + D(slope) * k for k in range(n)]


def dip_series(slope: str = "0.05", dip: str = "4", bounce: str = "3") -> list[Candle]:
    """Uptrend, then bars i-7..i-2 sit ``dip`` below trend, bar i-1 is the low, bar i bounces."""
    closes = base(slope)
    n = len(closes)
    for j in range(n - 7, n - 1):
        closes[j] = closes[j] - D(dip)
    closes[n - 1] = closes[n - 1] - D(bounce)
    return candles_from(closes)


def flat_position(candles: list[Candle], held_from: int) -> OpenPosition:
    return OpenPosition(
        side="LONG",
        quantity=D("0.001"),
        entry_price=candles[held_from].close,
        stop_price=D(1),
        entry_time_ms=candles[held_from].open_time_ms,
        entry_fee=D(0),
    )


def test_code_defaults_are_the_approved_spec_values() -> None:
    p = DipBuyerParams()
    assert (p.pullback_bars, p.sma_period, p.dip_atr, p.atr_period) == (6, 20, D("1.5"), 14)
    assert (p.stop_atr_mult, p.cooldown_bars, p.max_hold_bars) == (D(2), 4, 48)
    assert (p.htf_fast, p.htf_slow, p.max_stop_distance) == (50, 200, D("0.05"))
    assert (p.min_history_1h, p.min_history_4h) == (800, 200)


def test_a_dip_and_bounce_in_an_uptrend_is_a_long_entry_with_a_stop_below() -> None:
    candles = dip_series()
    intent = DipBuyer().on_bar(candles, None)
    assert isinstance(intent, Intent) and intent.action == "enter_long"
    assert intent.stop_price is not None and intent.stop_price < candles[-1].close


def test_no_entry_when_the_4h_trend_is_down() -> None:
    assert DipBuyer().on_bar(dip_series(slope="-0.05"), None) is None


def test_no_entry_without_a_real_dip() -> None:
    assert DipBuyer().on_bar(dip_series(dip="0.1", bounce="0.05"), None) is None


def test_no_entry_without_a_bounce() -> None:
    candles = dip_series()
    last = candles[-1]
    candles[-1] = Candle(last.open_time_ms, D(1), D(1), D(1), candles[-2].close, D(1))
    assert DipBuyer().on_bar(candles, None) is None


def test_no_entry_inside_the_cooldown_after_an_exit() -> None:
    candles = dip_series()
    bot = DipBuyer()
    assert bot.on_bar(candles, None) is not None  # would enter without the cooldown
    fresh = DipBuyer()
    fresh.on_bar(candles[:-1], flat_position(candles, len(candles) - 3))  # in position
    assert fresh.on_bar(candles, None) is None  # exit observed on this bar: cooldown


def test_exit_when_price_reaches_the_mean() -> None:
    closes = base()
    closes[-1] = closes[-1] + D(5)  # a jump takes close above SMA20
    candles = candles_from(closes)
    bot = DipBuyer()
    intent = bot.on_bar(candles, flat_position(candles, len(candles) - 2))
    assert intent == Intent("exit")


def test_no_decision_until_the_history_is_long_enough() -> None:
    short = dip_series()[:700]
    assert DipBuyer().on_bar(short, None) is None


def test_partial_4h_bars_at_the_edges_are_never_used() -> None:
    candles = candles_from(base(n=12))  # buckets: 0-3, 4-7, 8-11 (index 0 is a 4h boundary)
    # starts 1h into bucket 0-3: that partial bucket is dropped, 4-7 and 8-11 are complete
    closes = _complete_htf_closes(candles[1:12])
    assert closes == [candles[7].close, candles[11].close]
    # ends inside bucket 8-11: that partial bucket is dropped too, only 4-7 is complete
    assert _complete_htf_closes(candles[1:11]) == [candles[7].close]


@pytest.mark.parametrize("bad", [{"pullback_bars": 0}, {"htf_fast": 200}, {"window_bars": 500}])
def test_invalid_parameters_are_refused(bad: dict[str, int]) -> None:
    with pytest.raises(ValueError):
        DipBuyerParams(**bad)  # type: ignore[arg-type]
