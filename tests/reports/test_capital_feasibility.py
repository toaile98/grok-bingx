"""scripts/capital_feasibility.py: reason grouping and a static scope check (no orders)."""

from __future__ import annotations

import ast
import importlib.util
import sys
from pathlib import Path
from types import ModuleType

import pytest

ROOT = Path(__file__).resolve().parents[2]
SCRIPT = ROOT / "scripts" / "capital_feasibility.py"


@pytest.fixture(scope="module")
def tool() -> ModuleType:
    spec = importlib.util.spec_from_file_location("capital_feasibility", SCRIPT)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules["capital_feasibility"] = module
    spec.loader.exec_module(module)
    return module


def test_rejection_reasons_are_grouped(tool: ModuleType) -> None:
    assert tool.short_reason("quantity 0.0000 below minimum 0.0001") == "below minimum lot"
    assert tool.short_reason("notional 1.2 below minimum 2") == "below minimum notional"
    assert tool.short_reason("worst-case loss exceeds max-loss cap") == "max-loss"
    assert tool.short_reason("something unexpected happened here, long text") != ""


def test_the_three_settings_include_the_spec_capital_and_the_current_config(
    tool: ModuleType,
) -> None:
    settings = {(s[1], s[2], s[3]) for s in tool.SCENARIOS}
    assert (tool.SCENARIOS[2][1], tool.SCENARIOS[2][2], tool.SCENARIOS[2][3]) in settings
    assert tool.SCENARIOS[2][1] == 20
    assert tool.SCENARIOS[1][2] == tool.SCENARIOS[2][2]  # same risk and leverage as the config


def test_the_script_never_touches_orders_or_credentials() -> None:
    tree = ast.parse(SCRIPT.read_text(encoding="utf-8"))
    modules = {
        n.module for n in ast.walk(tree) if isinstance(n, ast.ImportFrom) and n.module is not None
    }
    assert not {m for m in modules if "execution" in m or "signed" in m or "trading" in m}
    source = SCRIPT.read_text(encoding="utf-8").lower()
    for word in ("place_order", "api_key", "secret", "telegram", ".env"):
        assert word not in source
