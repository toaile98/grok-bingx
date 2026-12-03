"""The local dashboard must be read-only and loopback-only.

Static checks of scripts/dashboard.py and dashboard/index.html: no exchange, execution, messaging
or network-client import, no write to disk, no non-loopback bind, no external resource in the page.
"""

from __future__ import annotations

import ast
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
SCRIPT = ROOT / "scripts" / "dashboard.py"
PAGE = ROOT / "dashboard" / "index.html"
FORBIDDEN_MODULES = (
    "urllib",
    "requests",
    "httpx",
    "aiohttp",
    "smtplib",
    "subprocess",
    "ftplib",
    "websockets",
    "hedge_fund.exchange",
    "hedge_fund.execution",
    "hedge_fund.monitoring",
    "hedge_fund.market_data",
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
    "0.0.0." + "0",  # the all-interfaces address, split so the linter does not flag this test
    "write_text",
    "write_bytes",
    "os.system",
)


def imported_modules(tree: ast.AST) -> set[str]:
    names: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom) and node.module:
            names.add(node.module)
        elif isinstance(node, ast.Import):
            names.update(alias.name for alias in node.names)
    return names


def test_the_dashboard_imports_no_network_client_or_trading_module() -> None:
    tree = ast.parse(SCRIPT.read_text(encoding="utf-8"))
    bad = {m for m in imported_modules(tree) for f in FORBIDDEN_MODULES if m.startswith(f)}
    assert bad == set()


def test_the_dashboard_names_no_key_host_env_file_or_file_write() -> None:
    source = SCRIPT.read_text(encoding="utf-8").lower()
    for name in FORBIDDEN_NAMES:
        assert name not in source, f"{name!r} must not appear in the dashboard script"


def test_the_dashboard_binds_loopback_and_opens_the_database_read_only() -> None:
    source = SCRIPT.read_text(encoding="utf-8")
    assert 'HOST = "127.0.0.1"' in source
    assert "mode=ro" in source


def test_the_page_loads_nothing_from_outside() -> None:
    page = PAGE.read_text(encoding="utf-8").lower()
    assert "http://" not in page
    assert "https://" not in page
    assert "<script src" not in page
    assert "<link" not in page
    assert "innerhtml" not in page
