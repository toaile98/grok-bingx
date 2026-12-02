"""Application bootstrap: validate environment and config, then wire shared services.

Sprint 1 scope: nothing here connects to an exchange or submits orders.
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

from sqlalchemy import Engine

from hedge_fund.config.loader import load_config, load_env_settings
from hedge_fund.config.models import AppConfig, EnvSettings
from hedge_fund.database.connection import create_db_engine
from hedge_fund.exchange.environment_guard import assert_demo_environment
from hedge_fund.monitoring.logging_setup import setup_logging


@dataclass(frozen=True)
class AppContext:
    config: AppConfig
    env: EnvSettings
    engine: Engine


def bootstrap(config_dir: Path | str = "config") -> AppContext:
    """Fail closed on any invalid environment/config; return wired services."""
    env = load_env_settings()
    assert_demo_environment(env.app_env, env.bingx_env)  # raises EnvironmentGuardError
    setup_logging(
        secrets=[
            env.bingx_vst_api_key.get_secret_value(),
            env.bingx_vst_secret.get_secret_value(),
            env.telegram_bot_token.get_secret_value(),
        ]
    )
    config = load_config(config_dir)
    engine = create_db_engine(env.database_url)
    return AppContext(config=config, env=env, engine=engine)
