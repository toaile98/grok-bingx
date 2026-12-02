from pathlib import Path

import pytest

from hedge_fund.bootstrap import bootstrap
from hedge_fund.config.loader import ConfigError
from hedge_fund.exchange.environment_guard import EnvironmentGuardError
from hedge_fund.main import main

REPO_CONFIG = Path(__file__).resolve().parents[2] / "config"


def test_bootstrap_ok(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.chdir(tmp_path)
    ctx = bootstrap(REPO_CONFIG)
    assert ctx.config.system.execution.mode == "paper"
    ctx.engine.dispose()


def test_bootstrap_blocks_non_demo_env(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("BINGX_ENV", "prod")
    with pytest.raises(ConfigError):  # settings validation fails closed before any wiring
        bootstrap(REPO_CONFIG)


def test_main_returns_nonzero_on_bad_config(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.chdir(tmp_path)
    assert main(["--config-dir", str(tmp_path / "nope")]) == 1


def test_main_ok(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.chdir(tmp_path)
    assert main(["--config-dir", str(REPO_CONFIG)]) == 0


def test_guard_error_type_is_exported() -> None:
    assert issubclass(EnvironmentGuardError, RuntimeError)
