"""Rotator v0.1.0: the rules of docs/strategies/rotator.md on built daily series."""

from __future__ import annotations

from decimal import Decimal

import pytest

from hedge_fund.bots.rotator import Rotator
from hedge_fund.bots.rotator.strategy import DAY_MS, RotatorParams
from hedge_fund.exchange.bingx_rest import Candle

D = Decimal
NOW = 7 * 2500 * DAY_MS  # a rebalance day at 00:00 UTC (day number divisible by 7)
GROWTH = {
    "BTC-USDT": "0.001",
    "ETH-USDT": "0.004",
    "SOL-USDT": "0.006",
    "XRP-USDT": "0.002",
    "ADA-USDT": "0.003",
}  # R90 ranking: SOL, ETH, ADA, XRP, BTC


def series(
    growth: str, n: int = 300, *, end_day: int | None = None, volume: str = "1000000"
) -> list[Candle]:
    last_day = (NOW // DAY_MS - 1) if end_day is None else end_day
    out: list[Candle] = []
    price = D(100)
    for i in range(n):
        price = price * (1 + D(growth))
        out.append(
            Candle(
                (last_day - (n - 1 - i)) * DAY_MS,
                price,
                price * D("1.01"),
                price * D("0.99"),
                price,
                D(volume),
            )
        )
    return out


def universe(**overrides: list[Candle]) -> dict[str, list[Candle]]:
    base = {s: series(g) for s, g in GROWTH.items()}
    base.update(overrides)
    return base


def test_the_top_three_by_ninety_day_return_are_entered_with_atr_stops() -> None:
    plan = Rotator().decide(universe(), [], NOW, {})
    assert plan.rebalance_day
    assert [e.symbol for e in plan.entries] == ["SOL-USDT", "ETH-USDT", "ADA-USDT"]
    for e in plan.entries:
        assert e.stop_price < e.reference_price
        assert (e.reference_price - e.stop_price) / e.reference_price < D("0.20")
    assert plan.exits == []


def test_the_stop_is_three_atr20_below_the_last_close() -> None:
    bars = universe()["SOL-USDT"]
    plan = Rotator().decide(universe(), [], NOW, {})
    trs = [
        max(c.high - c.low, abs(c.high - p.close), abs(c.low - p.close))
        for p, c in zip(bars[-21:-1], bars[-20:], strict=True)
    ]
    atr = sum(trs, D(0)) / 20
    sol = next(e for e in plan.entries if e.symbol == "SOL-USDT")
    assert sol.stop_price == bars[-1].close - 3 * atr


def test_nothing_is_entered_off_the_rebalance_day() -> None:
    day = NOW + DAY_MS  # one day later: not a multiple of 7
    shifted = {s: series(g, end_day=day // DAY_MS - 1) for s, g in GROWTH.items()}
    plan = Rotator().decide(shifted, [], day, {})
    assert not plan.rebalance_day and plan.entries == []


def test_held_symbols_are_not_bought_again() -> None:
    plan = Rotator().decide(universe(), ["SOL-USDT"], NOW, {})
    assert [e.symbol for e in plan.entries] == ["ETH-USDT", "ADA-USDT"]


def test_hysteresis_keeps_a_holding_that_is_still_in_the_top_six() -> None:
    plan = Rotator().decide(universe(), ["BTC-USDT"], NOW, {})  # BTC ranks fifth of five
    assert "BTC-USDT" not in plan.exits


def test_a_holding_outside_the_top_six_is_rotated_out() -> None:
    names = {f"C{i}-USDT": str(0.005 - i * 0.0004) for i in range(8)}
    data = {**{s: series(g) for s, g in GROWTH.items()}, **{s: series(g) for s, g in names.items()}}
    # C7 has the lowest positive growth of the thirteen symbols: it ranks last
    plan = Rotator().decide(data, ["C7-USDT"], NOW, {})
    assert "C7-USDT" in plan.exits


def test_a_holding_below_its_sma50_is_exited_on_any_day() -> None:
    falling = series("-0.01")
    day = NOW + 2 * DAY_MS
    data = {s: series(g, end_day=day // DAY_MS - 1) for s, g in GROWTH.items()}
    data["LUNA-USDT"] = [
        Candle(c.open_time_ms + 2 * DAY_MS, c.open, c.high, c.low, c.close, c.volume)
        for c in falling
    ]
    plan = Rotator().decide(data, ["LUNA-USDT"], day, {})
    assert not plan.rebalance_day
    assert plan.exits == ["LUNA-USDT"]


def test_the_risk_on_gate_blocks_new_entries_when_btc_is_below_its_sma200() -> None:
    plan = Rotator().decide(universe(**{"BTC-USDT": series("-0.002")}), [], NOW, {})
    assert plan.entries == []
    assert any("gate" in n for n in plan.notes)


def test_fewer_than_three_eligible_symbols_means_nothing_new_and_no_rotation_exits() -> None:
    two = {s: series(g) for s, g in GROWTH.items() if s in ("BTC-USDT", "ETH-USDT")}
    plan = Rotator().decide(two, ["BTC-USDT"], NOW, {})
    assert plan.entries == [] and plan.exits == []
    assert any("only 2 eligible" in n for n in plan.notes)


def test_a_symbol_with_a_gap_in_the_last_thirty_days_is_not_eligible() -> None:
    bars = series("0.006")
    del bars[-10]
    plan = Rotator().decide(universe(**{"SOL-USDT": bars}), [], NOW, {})
    assert "SOL-USDT" not in [e.symbol for e in plan.entries]


def test_a_stale_series_is_not_eligible() -> None:
    plan = Rotator().decide(
        universe(**{"SOL-USDT": series("0.006", end_day=NOW // DAY_MS - 3)}), [], NOW, {}
    )
    assert "SOL-USDT" not in [e.symbol for e in plan.entries]


def test_an_illiquid_symbol_is_not_eligible() -> None:
    plan = Rotator().decide(universe(**{"SOL-USDT": series("0.006", volume="1")}), [], NOW, {})
    assert "SOL-USDT" not in [e.symbol for e in plan.entries]


def test_a_symbol_that_exited_less_than_fourteen_days_ago_is_skipped() -> None:
    plan = Rotator().decide(universe(), [], NOW, {"SOL-USDT": NOW - 13 * DAY_MS})
    assert "SOL-USDT" not in [e.symbol for e in plan.entries]
    ok = Rotator().decide(universe(), [], NOW, {"SOL-USDT": NOW - 14 * DAY_MS})
    assert "SOL-USDT" in [e.symbol for e in ok.entries]


def test_a_stop_more_than_twenty_percent_away_is_skipped() -> None:
    bars = [
        Candle(c.open_time_ms, c.open, c.high * D("1.5"), c.low * D("0.5"), c.close, c.volume)
        for c in series("0.006")
    ]
    plan = Rotator().decide(universe(**{"SOL-USDT": bars}), [], NOW, {})
    assert "SOL-USDT" not in [e.symbol for e in plan.entries]


def test_on_bar_never_emits_an_intent() -> None:
    assert Rotator().on_bar(series("0.01"), None) is None


def test_the_defaults_are_the_specs_values() -> None:
    p = RotatorParams()
    assert (p.lookback, p.sma_period, p.top_n, p.hysteresis_n) == (90, 50, 3, 6)
    assert (p.rebalance_every_days, p.atr_period, p.market_sma) == (7, 20, 200)
    assert (p.stop_atr_mult, p.max_stop_distance) == (D(3), D("0.20"))
    assert (p.min_quote_volume, p.reentry_cooldown_days) == (D(50_000_000), 14)


@pytest.mark.parametrize("kwargs", [{"top_n": 0}, {"hysteresis_n": 2}, {"min_bars": 100}])
def test_bad_params_are_refused(kwargs: dict[str, int]) -> None:
    with pytest.raises(ValueError):
        RotatorParams(**kwargs)
