"""Funding Hunter v0.1.0: every rule of docs/strategies/funding_hunter.md on built series."""

from __future__ import annotations

from decimal import Decimal

import pytest

from hedge_fund.backtesting.models import OpenPosition
from hedge_fund.bots.funding_hunter import FundingHunter
from hedge_fund.bots.funding_hunter.strategy import FundingHunterParams
from hedge_fund.exchange.bingx_rest import Candle

D = Decimal
HOUR = 3_600_000
SETTLE = 8 * HOUR
# The last bar opens at LAST_OPEN, so it closes at CLOSE; settlements sit 2h before the close.
CLOSE = 1_700_000_000_000 - (1_700_000_000_000 % SETTLE) + SETTLE + 2 * HOUR
LAST_OPEN = CLOSE - HOUR
LATEST = CLOSE - 2 * HOUR


def bars(
    n: int = 120, *, start: str = "200", step: str = "-0.02", wiggle: str = "0.05"
) -> list[Candle]:
    """A steady drift with a tiny range, so the ATR is small and the net-benefit gate is easy."""
    out: list[Candle] = []
    price = D(start)
    for i in range(n):
        nxt = price + D(step)
        out.append(
            Candle(
                LAST_OPEN - (n - 1 - i) * HOUR,
                price,
                max(price, nxt) + D(wiggle),
                min(price, nxt) - D(wiggle),
                nxt,
                D(1000),
            )
        )
        price = nxt
    return out


def settlements(rate: str | list[str], *, latest: int = LATEST) -> list[tuple[int, Decimal]]:
    rates = rate if isinstance(rate, list) else [rate] * 3
    return [(latest - (2 - i) * SETTLE, D(r)) for i, r in enumerate(rates)]


def bot_with(funding: list[tuple[int, Decimal]]) -> FundingHunter:
    bot = FundingHunter()
    bot.set_funding(funding)
    return bot


def position(side: str = "SHORT", entry_time_ms: int = LAST_OPEN - 5 * HOUR) -> OpenPosition:
    return OpenPosition(
        side=side,  # type: ignore[arg-type]
        quantity=D("1"),
        entry_price=D(150),
        stop_price=D(160) if side == "SHORT" else D(140),
        entry_time_ms=entry_time_ms,
        entry_fee=D(0),
    )


# ---------------------------------------------------------------------------------- entries
def test_short_entry_when_longs_pay_persistently_below_the_trend() -> None:
    history = bars()
    intent = bot_with(settlements("0.002")).on_bar(history, None)
    assert intent is not None and intent.action == "enter_short"
    assert intent.stop_price is not None and intent.stop_price > history[-1].close


def test_long_entry_is_the_mirror_in_an_uptrend() -> None:
    history = bars(start="100", step="0.02")
    intent = bot_with(settlements("-0.002")).on_bar(history, None)
    assert intent is not None and intent.action == "enter_long"
    assert intent.stop_price is not None and intent.stop_price < history[-1].close


def test_stop_is_two_and_a_half_atr_from_the_close() -> None:
    history = bars()
    intent = bot_with(settlements("0.002")).on_bar(history, None)
    assert intent is not None and intent.stop_price is not None
    trs = [
        max(c.high - c.low, abs(c.high - p.close), abs(c.low - p.close))
        for p, c in zip(history[-15:-1], history[-14:], strict=True)
    ]
    atr = sum(trs, D(0)) / 14
    assert intent.stop_price == history[-1].close + D("2.5") * atr


def test_no_entry_if_any_of_the_three_rates_is_below_the_minimum() -> None:
    history = bars()
    assert bot_with(settlements(["0.002", "0.0004", "0.002"])).on_bar(history, None) is None


def test_no_entry_when_the_net_benefit_gate_fails() -> None:
    # 3 x 0.0006 = 0.0018 does not cover the 0.002 round-trip cost
    assert bot_with(settlements("0.0006")).on_bar(bars(), None) is None


def test_no_short_against_the_trend() -> None:
    assert bot_with(settlements("0.002")).on_bar(bars(start="100", step="0.02"), None) is None


def test_no_long_against_the_trend() -> None:
    assert bot_with(settlements("-0.002")).on_bar(bars(), None) is None


def test_a_missing_settlement_between_the_last_three_blocks_entry() -> None:
    gap = [(LATEST - 3 * SETTLE, D("0.002")), (LATEST - SETTLE, D("0.002")), (LATEST, D("0.002"))]
    assert bot_with(gap).on_bar(bars(), None) is None


def test_stale_funding_blocks_entry() -> None:
    stale = settlements("0.002", latest=CLOSE - SETTLE)  # newest is exactly one period old
    assert bot_with(stale).on_bar(bars(), None) is None


def test_settlements_after_the_bar_close_are_never_used() -> None:
    future = settlements("0.002", latest=CLOSE + SETTLE)
    assert bot_with(future).on_bar(bars(), None) is None


def test_no_funding_data_means_no_entry() -> None:
    assert FundingHunter().on_bar(bars(), None) is None


def test_no_entry_with_fewer_than_51_bars() -> None:
    assert bot_with(settlements("0.002")).on_bar(bars(50), None) is None


def test_no_entry_when_the_stop_would_be_more_than_eight_percent_away() -> None:
    wild = bars(wiggle="8")
    assert bot_with(settlements("0.05")).on_bar(wild, None) is None


# ------------------------------------------------------------------------------------ exits
def test_exit_when_funding_faded_for_a_short() -> None:
    intent = bot_with(settlements("0.00005")).on_bar(bars(), position("SHORT"))
    assert intent is not None and intent.action == "exit"


def test_hold_while_funding_is_still_paid_and_trend_agrees() -> None:
    assert bot_with(settlements("0.002")).on_bar(bars(), position("SHORT")) is None


def test_exit_for_a_long_when_funding_turns_positive() -> None:
    history = bars(start="100", step="0.02")
    intent = bot_with(settlements("0.0005")).on_bar(history, position("LONG"))
    assert intent is not None and intent.action == "exit"


def test_exit_when_the_trend_turns_against_a_short() -> None:
    intent = bot_with(settlements("0.002")).on_bar(
        bars(start="100", step="0.02"), position("SHORT")
    )
    assert intent is not None and intent.action == "exit"


def test_exit_after_72_bars() -> None:
    old = position("SHORT", entry_time_ms=LAST_OPEN - 71 * HOUR)  # this is the 72nd bar held
    intent = bot_with(settlements("0.002")).on_bar(bars(), old)
    assert intent is not None and intent.action == "exit"
    young = position("SHORT", entry_time_ms=LAST_OPEN - 70 * HOUR)
    assert bot_with(settlements("0.002")).on_bar(bars(), young) is None


def test_time_and_trend_exits_still_work_without_funding_data() -> None:
    old = position("SHORT", entry_time_ms=LAST_OPEN - 80 * HOUR)
    intent = FundingHunter().on_bar(bars(), old)
    assert intent is not None and intent.action == "exit"


# --------------------------------------------------------------------------------- cooldown
def test_cooldown_of_eight_bars_after_an_exit() -> None:
    history = bars()
    bot = bot_with(settlements("0.002"))
    bot.on_bar(history[:-1], position("SHORT"))  # in a position on the previous bar
    assert bot.on_bar(history, None) is None  # flat now: the exit was just seen
    far_future = history[-1].open_time_ms + 8 * HOUR
    shifted = [
        Candle(c.open_time_ms + 8 * HOUR, c.open, c.high, c.low, c.close, c.volume) for c in history
    ]
    bot.set_funding(settlements("0.002", latest=LATEST + 8 * HOUR))
    assert shifted[-1].open_time_ms == far_future
    intent = bot.on_bar(shifted, None)
    assert intent is not None and intent.action == "enter_short"


# --------------------------------------------------------------------------------- params
def test_the_defaults_are_the_specs_values() -> None:
    p = FundingHunterParams()
    assert (p.funding_min, p.persist, p.horizon_settlements) == (D("0.0005"), 3, 3)
    assert (p.round_trip_cost, p.k_adverse, p.sma_period, p.atr_period) == (
        D("0.002"),
        D("0.5"),
        50,
        14,
    )
    assert (p.exit_funding, p.max_hold_bars, p.stop_atr_mult) == (D("0.0001"), 72, D("2.5"))
    assert (p.cooldown_bars, p.max_stop_distance) == (8, D("0.08"))


@pytest.mark.parametrize(
    "kwargs",
    [{"persist": 0}, {"funding_min": D(0)}, {"max_stop_distance": D(1)}, {"min_history": 10}],
)
def test_bad_params_are_refused(kwargs: dict[str, object]) -> None:
    with pytest.raises(ValueError):
        FundingHunterParams(**kwargs)  # type: ignore[arg-type]
