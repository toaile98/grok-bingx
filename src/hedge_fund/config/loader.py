"""Load and validate YAML configuration into typed models."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import yaml

from hedge_fund.config.models import (
    AppConfig,
    BotConfig,
    EnvSettings,
    ExchangeDemoFile,
    RiskFile,
    SystemFile,
)


class ConfigError(RuntimeError):
    """Raised when configuration is missing or invalid. Callers must fail closed."""


def _read_yaml(path: Path) -> dict[str, Any]:
    if not path.is_file():
        raise ConfigError(f"missing config file: {path}")
    with path.open("r", encoding="utf-8") as fh:
        data = yaml.safe_load(fh)
    if not isinstance(data, dict):
        raise ConfigError(f"config file must contain a mapping: {path}")
    return data


def load_config(config_dir: Path | str = "config") -> AppConfig:
    """Load ``system.yaml``, ``risk.yaml``, ``exchange_demo.yaml`` and ``bots/*.yaml``."""
    root = Path(config_dir)
    try:
        system = SystemFile.model_validate(_read_yaml(root / "system.yaml"))
        risk = RiskFile.model_validate(_read_yaml(root / "risk.yaml"))
        exchange_demo = ExchangeDemoFile.model_validate(_read_yaml(root / "exchange_demo.yaml"))
        bots: dict[str, BotConfig] = {}
        for name in system.bots:
            bots[name] = BotConfig.model_validate(_read_yaml(root / "bots" / f"{name}.yaml"))
        return AppConfig(system=system, risk=risk, exchange_demo=exchange_demo, bots=bots)
    except ConfigError:
        raise
    except Exception as exc:  # pydantic.ValidationError and friends -> fail closed
        raise ConfigError(f"invalid configuration: {exc}") from exc


def load_env_settings() -> EnvSettings:
    """Load environment settings; only ``APP_ENV=demo`` / ``BINGX_ENV=vst`` validate."""
    try:
        return EnvSettings()
    except Exception as exc:
        raise ConfigError(f"invalid environment settings: {exc}") from exc
