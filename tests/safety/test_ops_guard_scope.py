"""scripts/ops_guard.py may start only the two fixed local scripts and must stay off the network.

Static checks: no exchange, execution, messaging or network-client import; no shell; no secret or
credentials names; subprocess is used in exactly one place, with an argument list.
"""

from __future__ import annotations

import ast
import re
from pathlib import Path

SCRIPT = Path(__file__).resolve().parents[2] / "scripts" / "ops_guard.py"
FORBIDDEN_MODULES = (
    "urllib",
    "requests",
    "httpx",
    "aiohttp",
    "smtplib",
    "ftplib",
    "socket",
    "websockets",
    "hedge_fund",
)
FORBIDDEN_NAMES = (
    "telegram",
    "bingx",
    "api_key",
    "secret",
    "token",
    ".env",
    "place_",
    "cancel_",
    "os.system",
    "shell=true",
    "vst_",
)


def test_ops_guard_imports_no_network_exchange_or_project_trading_code() -> None:
    tree = ast.parse(SCRIPT.read_text(encoding="utf-8"))
    modules: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom) and node.module:
            modules.add(node.module)
        elif isinstance(node, ast.Import):
            modules.update(alias.name for alias in node.names)
    bad = {m for m in modules for f in FORBIDDEN_MODULES if m == f or m.startswith(f + ".")}
    assert bad == set()


def test_ops_guard_names_no_secret_endpoint_or_order_script() -> None:
    source = SCRIPT.read_text(encoding="utf-8").lower()
    for name in FORBIDDEN_NAMES:
        assert name not in source, f"{name!r} must not appear in ops_guard.py"


def test_ops_guard_starts_processes_in_one_place_only() -> None:
    tree = ast.parse(SCRIPT.read_text(encoding="utf-8"))
    calls = [
        n
        for n in ast.walk(tree)
        if isinstance(n, ast.Call)
        and isinstance(n.func, ast.Attribute)
        and isinstance(n.func.value, ast.Name)
        and n.func.value.id == "subprocess"
    ]
    assert [c.func.attr for c in calls if isinstance(c.func, ast.Attribute)] == ["Popen"]


def test_ops_guard_only_launches_the_two_known_scripts() -> None:
    source = SCRIPT.read_text(encoding="utf-8")
    scripts = {"paper_forward.py", "dashboard.py"}
    named = set(re.findall(r'"([a-z_]+\.py)"', source))
    assert named == scripts
