"""The bots that still have no approved logic are skeletons: present, disabled, never trading.

Trend Rider, Dip Buyer and Squeeze Breaker have their own tests. A skeleton is replaced when its
spec is approved and its logic is written.
"""

from __future__ import annotations

from decimal import Decimal
from pathlib import Path

import pytest

from hedge_fund.backtesting.models import OpenPosition
from hedge_fund.bots.dip_buyer import DipBuyer
from hedge_fund.bots.funding_hunter import FundingHunter
from hedge_fund.bots.rotator import Rotator
from hedge_fund.bots.squeeze_breaker import SqueezeBreaker
from hedge_fund.bots.trend_rider import TrendRider
from hedge_fund.config.loader import load_config
from hedge_fund.exchange.bingx_rest import Candle

ROOT = Path(__file__).resolve().parents[2]
SKELETONS = [FundingHunter, Rotator]
ONE = Decimal(1)


def bar(i: int) -> Candle:
    return Candle(i * 3_600_000, ONE, ONE, ONE, ONE, ONE)


@pytest.mark.parametrize("bot_class", SKELETONS)
def test_skeleton_emits_no_intent_with_or_without_history_and_position(bot_class: type) -> None:
    bot = bot_class()
    history = [bar(i) for i in range(500)]
    position = OpenPosition(
        side="LONG",
        quantity=Decimal("0.001"),
        entry_price=ONE,
        stop_price=Decimal("0.5"),
        entry_time_ms=0,
        entry_fee=Decimal(0),
    )
    assert bot.on_bar([], None) is None
    assert bot.on_bar(history, None) is None
    assert bot.on_bar(history, position) is None


def test_the_five_bots_are_all_present_in_the_code_base() -> None:
    names = {
        TrendRider.__name__,
        DipBuyer.__name__,
        SqueezeBreaker.__name__,
        *(c.__name__ for c in SKELETONS),
    }
    assert names == {"TrendRider", "DipBuyer", "SqueezeBreaker", "FundingHunter", "Rotator"}


def test_every_bot_is_disabled_in_config() -> None:
    config = load_config(ROOT / "config")
    assert set(config.bots) == {
        "trend_rider",
        "dip_buyer",
        "funding_hunter",
        "squeeze_breaker",
        "rotator",
    }
    assert not any(bot.enabled for bot in config.bots.values())
