"""All five bots exist, and the repository's enable flags match the owner's approval (D-M9).

Every bot has its own test file. The five bots are enabled in ``config/bots/*.yaml`` only because
the owner approved the one-week VST run in chat on 2026-12-03; that approval is recorded in
``config/vst_run.yaml``. A bot flag may not be on without an approved run file.
"""

from __future__ import annotations

from pathlib import Path

from hedge_fund.bots.dip_buyer import DipBuyer
from hedge_fund.bots.funding_hunter import FundingHunter
from hedge_fund.bots.rotator import Rotator
from hedge_fund.bots.squeeze_breaker import SqueezeBreaker
from hedge_fund.bots.trend_rider import TrendRider
from hedge_fund.config.loader import load_config
from hedge_fund.vstrun import load_run_settings

ROOT = Path(__file__).resolve().parents[2]


def test_the_five_bots_are_all_present_in_the_code_base() -> None:
    names = {
        TrendRider.__name__,
        DipBuyer.__name__,
        SqueezeBreaker.__name__,
        FundingHunter.__name__,
        Rotator.__name__,
    }
    assert names == {"TrendRider", "DipBuyer", "SqueezeBreaker", "FundingHunter", "Rotator"}


def test_the_configured_bots_are_the_five() -> None:
    config = load_config(ROOT / "config")
    assert set(config.bots) == {
        "trend_rider",
        "dip_buyer",
        "funding_hunter",
        "squeeze_breaker",
        "rotator",
    }


def test_a_bot_can_only_be_enabled_together_with_an_owner_approved_run_file() -> None:
    config = load_config(ROOT / "config")
    if any(bot.enabled for bot in config.bots.values()):
        settings = load_run_settings(ROOT / "config" / "vst_run.yaml")
        assert settings.approved_by_owner is True
        assert settings.approval_reference
