"""config/risk.yaml may be tightened but never loosened without the owner changing this test.

Ceilings approved by the owner on 2026-12-03 (decision D-M6 in docs/manager/DECISIONS.md):
leverage 2x, risk per trade 0.5% with a 1% configuration ceiling and a 2% hard guard.
Lower values pass; any higher value fails here, so an automatic change cannot loosen the risk.
"""

from __future__ import annotations

from decimal import Decimal
from pathlib import Path

from hedge_fund.config.loader import load_config

CONFIG = Path(__file__).resolve().parents[2] / "config"


def test_risk_settings_do_not_exceed_the_owner_approved_ceilings() -> None:
    risk = load_config(CONFIG).risk.risk
    assert risk.max_leverage <= Decimal(2)
    assert risk.risk_per_trade <= Decimal("0.005")
    assert risk.risk_per_trade_config_max <= Decimal("0.01")
    assert risk.hard_max_risk_per_trade <= Decimal("0.02")


def test_the_bots_never_use_more_than_half_of_the_capital() -> None:
    """Owner decision D-M7 (2026-12-03): 50% of the total, split equally among the bots."""
    portfolio = load_config(CONFIG).system.portfolio
    assert portfolio.capital_fraction <= Decimal("0.5")
    shares = set(portfolio.allocation.values())
    assert len(shares) == 1, "bots must share the usable capital equally"


def test_the_fixed_safety_switches_are_still_fixed() -> None:
    risk = load_config(CONFIG).risk.risk
    assert risk.require_stop_loss is True
    assert risk.allow_martingale is False
    assert risk.allow_averaging_down is False
    assert risk.allow_widening_stop is False
    assert risk.max_loss_multiple <= Decimal(2)
