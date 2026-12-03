"""The run settings cannot be loosened beyond what the owner approved (D-M9)."""

from __future__ import annotations

from decimal import Decimal
from pathlib import Path

import pytest
import yaml
from pydantic import ValidationError

from hedge_fund.vstrun import load_run_settings
from hedge_fund.vstrun.settings import RunSettings

ROOT = Path(__file__).resolve().parents[2]
RAW = yaml.safe_load((ROOT / "config" / "vst_run.yaml").read_text(encoding="utf-8"))["vst_run"]


def build(**changes: object) -> RunSettings:
    return RunSettings.model_validate({**RAW, **changes})


def test_the_repository_file_is_valid_and_strict() -> None:
    s = load_run_settings(ROOT / "config" / "vst_run.yaml")
    assert s.run_days == 7
    assert s.portfolio_loss_stop == Decimal("0.05")
    assert set(s.symbols) == {"BTC-USDT", "ETH-USDT"}
    assert s.max_auto_resumes_per_24h <= 3


@pytest.mark.parametrize(
    "change",
    [
        {"run_days": 8},
        {"run_days": 0},
        {"portfolio_loss_stop": "0.06"},
        {"symbols": ["BTC-USDT", "SOL-USDT"]},
        {"symbols": ["BTC-USDT", "BTC-USDT"]},
        {"symbols": []},
        {"max_auto_resumes_per_24h": 4},
        {"approved_by_owner": False},
        {"approval_reference": ""},
        {"unknown_key": 1},
    ],
)
def test_loosened_settings_are_refused(change: dict[str, object]) -> None:
    with pytest.raises(ValidationError):
        build(**change)
