"""Typed configuration models.

All models forbid unknown keys, so a stray ``base_url`` or exchange-mode override in YAML
fails validation instead of being silently ignored.
"""

from __future__ import annotations

from decimal import Decimal
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, SecretStr, field_validator, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


# --------------------------------------------------------------------------- system.yaml
class SystemInfo(_Strict):
    name: str
    environment: Literal["demo"]  # no other environment exists in this project
    timezone: str


class ExchangeInfo(_Strict):
    name: Literal["bingx"]
    market: Literal["usdt_m_perpetual"]
    adapter: Literal["bingx_vst"]
    account_model: Literal["single_account_multi_strategy"]


class PortfolioConfig(_Strict):
    accounting_currency: Literal["VUSDT"]
    initial_virtual_equity: Literal["auto_from_vst_futures_balance"] | Decimal
    paper_initial_equity: Decimal = Field(gt=0)
    # Share of the total virtual capital that the bots may use at all; the rest stays unallocated.
    capital_fraction: Decimal = Field(gt=0, le=1)
    allocation: dict[str, Decimal]  # each bot's share of the usable capital; sums to 1.0
    allow_cross_bot_borrowing: bool
    auto_rebalance: bool

    @model_validator(mode="after")
    def _allocation_sums_to_one(self) -> PortfolioConfig:
        if any(v <= 0 for v in self.allocation.values()):
            raise ValueError("every allocation share must be > 0")
        total = sum(self.allocation.values(), Decimal(0))
        if total != Decimal(1):
            raise ValueError(f"allocation shares must sum to 1.0, got {total}")
        return self

    def bot_equities(self, total_capital: Decimal) -> dict[str, Decimal]:
        """Initial virtual equity per bot: total x capital_fraction x the bot's share."""
        if total_capital <= 0:
            raise ValueError("total capital must be positive")
        usable = total_capital * self.capital_fraction
        return {bot: usable * share for bot, share in self.allocation.items()}


class SystemExecutionConfig(_Strict):
    mode: Literal["paper", "vst_demo"]
    allow_live_trading: Literal[False]  # live trading is prohibited by design
    require_risk_approval: Literal[True]
    reject_unknown_exchange_state: Literal[True]


class SystemFile(_Strict):
    system: SystemInfo
    exchange: ExchangeInfo
    portfolio: PortfolioConfig
    execution: SystemExecutionConfig
    bots: list[str]


# ----------------------------------------------------------------------------- risk.yaml
class PortfolioRiskConfig(_Strict):
    daily_loss_limit: Decimal = Field(gt=0, le=1)
    bot_drawdown_limit: Decimal = Field(gt=0, le=1)
    portfolio_drawdown_kill_switch: Decimal = Field(gt=0, le=1)
    max_gross_exposure: Decimal = Field(gt=0)  # multiple of portfolio equity
    max_net_exposure: Decimal = Field(gt=0)
    max_symbol_concentration: Decimal = Field(gt=0)

    @model_validator(mode="after")
    def _net_not_above_gross(self) -> PortfolioRiskConfig:
        if self.max_net_exposure > self.max_gross_exposure:
            raise ValueError("max_net_exposure cannot exceed max_gross_exposure")
        if self.max_symbol_concentration > self.max_gross_exposure:
            raise ValueError("max_symbol_concentration cannot exceed max_gross_exposure")
        return self


class RiskParams(_Strict):
    basis: Literal["virtual_account_equity"]
    risk_per_trade: Decimal = Field(gt=0)
    risk_per_trade_config_max: Decimal = Field(gt=0, le=Decimal("0.05"))
    max_loss_multiple: Decimal = Field(ge=1)
    hard_max_risk_per_trade: Decimal = Field(gt=0)
    max_leverage: Decimal = Field(gt=0)
    max_positions_per_bot: int = Field(ge=1)
    require_stop_loss: Literal[True]
    allow_martingale: Literal[False]
    allow_averaging_down: Literal[False]
    allow_widening_stop: Literal[False]
    portfolio: PortfolioRiskConfig

    @model_validator(mode="after")
    def _risk_limits_consistent(self) -> RiskParams:
        if self.risk_per_trade > self.risk_per_trade_config_max:
            raise ValueError("risk_per_trade exceeds risk_per_trade_config_max")
        ceiling = self.risk_per_trade_config_max * self.max_loss_multiple
        if self.hard_max_risk_per_trade > ceiling:
            raise ValueError("hard_max_risk_per_trade exceeds config_max * max_loss_multiple")
        if self.risk_per_trade * self.max_loss_multiple > self.hard_max_risk_per_trade:
            raise ValueError("risk_per_trade * max_loss_multiple exceeds hard_max_risk_per_trade")
        return self


class RiskExecutionConfig(_Strict):
    reject_if_exchange_state_unknown: Literal[True]
    reject_if_risk_service_unavailable: Literal[True]
    reject_if_minimum_order_exceeds_risk: Literal[True]


class RiskFile(_Strict):
    risk: RiskParams
    execution: RiskExecutionConfig


# ------------------------------------------------------------------- exchange_demo.yaml
class RateLimitConfig(_Strict):
    requests_per_second: Decimal = Field(gt=0)


class ExchangeDemo(_Strict):
    name: Literal["bingx"]
    environment: Literal["vst"]
    market: Literal["usdt_m_perpetual"]
    position_mode: Literal["unverified", "one_way", "hedge"]
    rate_limit: RateLimitConfig


class ExchangeDemoFile(_Strict):
    exchange_demo: ExchangeDemo


# ----------------------------------------------------------------------------- bots/*.yaml
class BotConfig(_Strict):
    strategy_id: str
    name: str
    version: str
    enabled: bool
    timeframe: Literal["1m", "5m", "15m", "1h", "4h", "1d"]


# --------------------------------------------------------------------------- aggregate
class AppConfig(_Strict):
    system: SystemFile
    risk: RiskFile
    exchange_demo: ExchangeDemoFile
    bots: dict[str, BotConfig]

    @model_validator(mode="after")
    def _cross_validate(self) -> AppConfig:
        listed = set(self.system.bots)
        if listed != set(self.bots):
            raise ValueError(f"bots listed in system.yaml {sorted(listed)} do not match bot files")
        if listed != set(self.system.portfolio.allocation):
            raise ValueError("portfolio.allocation keys must match the configured bots")
        for key, bot in self.bots.items():
            if bot.strategy_id != key:
                raise ValueError(
                    f"bot file '{key}' has mismatching strategy_id '{bot.strategy_id}'"
                )
        return self


# --------------------------------------------------------------------------- environment
class EnvSettings(BaseSettings):
    """Environment variables / ``.env``. Only demo values are accepted."""

    model_config = SettingsConfigDict(env_file=".env", extra="ignore", frozen=True)

    app_env: Literal["demo"] = "demo"
    bingx_env: Literal["vst"] = "vst"
    bingx_vst_api_key: SecretStr = SecretStr("")
    bingx_vst_secret: SecretStr = SecretStr("")
    telegram_bot_token: SecretStr = SecretStr("")
    telegram_chat_id: str = ""
    database_url: str = "sqlite:///./hedge_fund.db"

    @field_validator("database_url")
    @classmethod
    def _sqlite_only_for_mvp(cls, v: str) -> str:
        if not v.startswith("sqlite"):
            raise ValueError("MVP supports SQLite only (see plan section 9)")
        return v
