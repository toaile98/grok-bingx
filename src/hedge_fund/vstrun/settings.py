"""Settings of the owner-authorised one-week VST run (decision D-M9).

The model is strict on purpose: the run cannot be configured outside the limits the owner approved
(two symbols, at most 7 days, at most a 5 % portfolio loss, at most three automatic resumes a
day). A file that asks for more fails validation instead of being clamped.
"""

from __future__ import annotations

from decimal import Decimal
from pathlib import Path
from typing import Literal

import yaml
from pydantic import BaseModel, ConfigDict, Field, field_validator

ALLOWED_SYMBOLS = frozenset({"BTC-USDT", "ETH-USDT"})
MAX_RUN_DAYS = 7
MAX_PORTFOLIO_LOSS_STOP = Decimal("0.05")
MAX_AUTO_RESUMES_PER_24H = 3


class RunSettings(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    approved_by_owner: Literal[True]
    approval_reference: str = Field(min_length=3)
    run_days: int = Field(ge=1, le=MAX_RUN_DAYS)
    portfolio_loss_stop: Decimal = Field(gt=0, le=MAX_PORTFOLIO_LOSS_STOP)
    symbols: tuple[str, ...] = Field(min_length=1)
    tick_seconds: int = Field(ge=5, le=60)
    max_signal_age_minutes: int = Field(ge=1, le=60)
    auto_resume_exchange_stop: bool
    max_auto_resumes_per_24h: int = Field(ge=0, le=MAX_AUTO_RESUMES_PER_24H)
    unprotected_grace_minutes: int = Field(ge=1, le=30)
    unknown_state_grace_minutes: int = Field(ge=1, le=30)

    @field_validator("symbols")
    @classmethod
    def _only_approved_symbols(cls, value: tuple[str, ...]) -> tuple[str, ...]:
        extra = set(value) - ALLOWED_SYMBOLS
        if extra:
            raise ValueError(f"symbols outside the approved set: {sorted(extra)}")
        if len(set(value)) != len(value):
            raise ValueError("duplicate symbols")
        return value

    @property
    def run_ms(self) -> int:
        return self.run_days * 86_400_000


def load_run_settings(path: Path) -> RunSettings:
    raw = yaml.safe_load(path.read_text(encoding="utf-8"))
    return RunSettings.model_validate(raw["vst_run"])
