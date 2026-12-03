import shutil
from decimal import Decimal
from pathlib import Path

import pytest
import yaml

from hedge_fund.config.loader import ConfigError, load_config, load_env_settings

REPO_CONFIG = Path(__file__).resolve().parents[2] / "config"


@pytest.fixture
def cfg_dir(tmp_path: Path) -> Path:
    dest = tmp_path / "config"
    shutil.copytree(REPO_CONFIG, dest)
    return dest


def _edit(path: Path, fn) -> None:  # type: ignore[no-untyped-def]
    data = yaml.safe_load(path.read_text(encoding="utf-8"))
    fn(data)
    path.write_text(yaml.safe_dump(data), encoding="utf-8")


def test_repo_config_loads() -> None:
    cfg = load_config(REPO_CONFIG)
    assert len(cfg.bots) == 5
    assert sum(cfg.system.portfolio.allocation.values()) == Decimal(1)
    assert cfg.risk.risk.risk_per_trade == Decimal("0.005")
    assert cfg.risk.risk.max_loss_multiple == Decimal("2.0")
    assert cfg.system.execution.allow_live_trading is False
    assert all(b.enabled for b in cfg.bots.values())  # D-M9: owner-approved one-week VST run


def test_live_trading_flag_rejected(cfg_dir: Path) -> None:
    _edit(cfg_dir / "system.yaml", lambda d: d["execution"].update(allow_live_trading=True))
    with pytest.raises(ConfigError):
        load_config(cfg_dir)


def test_non_demo_environment_rejected(cfg_dir: Path) -> None:
    _edit(cfg_dir / "system.yaml", lambda d: d["system"].update(environment="live"))
    with pytest.raises(ConfigError):
        load_config(cfg_dir)


def test_unknown_key_such_as_base_url_rejected(cfg_dir: Path) -> None:
    _edit(
        cfg_dir / "exchange_demo.yaml",
        lambda d: d["exchange_demo"].update(base_url="https://example.invalid"),
    )
    with pytest.raises(ConfigError):
        load_config(cfg_dir)


def test_bots_use_half_of_the_capital_split_equally() -> None:
    portfolio = load_config(REPO_CONFIG).system.portfolio
    assert portfolio.capital_fraction == Decimal("0.5")
    equities = portfolio.bot_equities(Decimal(70_000))
    assert set(equities) == set(portfolio.allocation)
    assert len(set(equities.values())) == 1  # equal shares
    assert all(v == Decimal(7_000) for v in equities.values())  # 10% of the total each
    assert sum(equities.values()) == Decimal(35_000)  # half of the total is left unallocated


def test_bot_equities_rejects_a_non_positive_total() -> None:
    portfolio = load_config(REPO_CONFIG).system.portfolio
    with pytest.raises(ValueError, match="positive"):
        portfolio.bot_equities(Decimal(0))


@pytest.mark.parametrize("value", [0, -0.1, 1.5])
def test_capital_fraction_must_be_in_zero_to_one(cfg_dir: Path, value: float) -> None:
    _edit(cfg_dir / "system.yaml", lambda d: d["portfolio"].update(capital_fraction=value))
    with pytest.raises(ConfigError):
        load_config(cfg_dir)


def test_capital_fraction_is_required(cfg_dir: Path) -> None:
    _edit(cfg_dir / "system.yaml", lambda d: d["portfolio"].pop("capital_fraction"))
    with pytest.raises(ConfigError):
        load_config(cfg_dir)


def test_allocation_must_sum_to_one(cfg_dir: Path) -> None:
    _edit(cfg_dir / "system.yaml", lambda d: d["portfolio"]["allocation"].update(rotator=0.5))
    with pytest.raises(ConfigError):
        load_config(cfg_dir)


def test_risk_per_trade_above_config_max_rejected(cfg_dir: Path) -> None:
    _edit(cfg_dir / "risk.yaml", lambda d: d["risk"].update(risk_per_trade=0.06))
    with pytest.raises(ConfigError):
        load_config(cfg_dir)


def test_config_max_above_five_percent_rejected(cfg_dir: Path) -> None:
    _edit(cfg_dir / "risk.yaml", lambda d: d["risk"].update(risk_per_trade_config_max=0.08))
    with pytest.raises(ConfigError):
        load_config(cfg_dir)


def test_hard_max_cannot_exceed_budget_times_multiple(cfg_dir: Path) -> None:
    _edit(cfg_dir / "risk.yaml", lambda d: d["risk"].update(hard_max_risk_per_trade=0.5))
    with pytest.raises(ConfigError):
        load_config(cfg_dir)


def test_net_exposure_cannot_exceed_gross(cfg_dir: Path) -> None:
    _edit(
        cfg_dir / "risk.yaml",
        lambda d: d["risk"]["portfolio"].update(max_net_exposure=9.0),
    )
    with pytest.raises(ConfigError):
        load_config(cfg_dir)


def test_safety_toggles_cannot_be_disabled(cfg_dir: Path) -> None:
    _edit(cfg_dir / "risk.yaml", lambda d: d["risk"].update(require_stop_loss=False))
    with pytest.raises(ConfigError):
        load_config(cfg_dir)
    _edit(cfg_dir / "risk.yaml", lambda d: d["risk"].update(require_stop_loss=True))
    _edit(cfg_dir / "risk.yaml", lambda d: d["risk"].update(allow_martingale=True))
    with pytest.raises(ConfigError):
        load_config(cfg_dir)


def test_missing_bot_file_fails_closed(cfg_dir: Path) -> None:
    (cfg_dir / "bots" / "rotator.yaml").unlink()
    with pytest.raises(ConfigError):
        load_config(cfg_dir)


def test_mismatched_strategy_id_rejected(cfg_dir: Path) -> None:
    _edit(cfg_dir / "bots" / "rotator.yaml", lambda d: d.update(strategy_id="dip_buyer"))
    with pytest.raises(ConfigError):
        load_config(cfg_dir)


def test_env_settings_reject_live_values(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("APP_ENV", "live")
    with pytest.raises(ConfigError):
        load_env_settings()


def test_env_settings_reject_non_sqlite(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("DATABASE_URL", "postgresql://x/y")
    with pytest.raises(ConfigError):
        load_env_settings()


def test_env_settings_defaults_are_demo(monkeypatch: pytest.MonkeyPatch) -> None:
    for key in ("APP_ENV", "BINGX_ENV", "DATABASE_URL"):
        monkeypatch.delenv(key, raising=False)
    monkeypatch.chdir(Path(__file__).parent)  # avoid reading the repo .env
    env = load_env_settings()
    assert (env.app_env, env.bingx_env) == ("demo", "vst")
