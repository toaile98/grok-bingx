"""The daily report must only read local files and write a local file.

Static check of scripts/daily_report.py: it may not import any network, exchange, execution,
monitoring or messaging code, and it must not name a messaging host, a token or a key.
It must also never read .env.
"""

from __future__ import annotations

import ast
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
SCRIPT = ROOT / "scripts" / "daily_report.py"
FORBIDDEN_MODULES = (
    "socket",
    "urllib",
    "http",
    "requests",
    "httpx",
    "aiohttp",
    "smtplib",
    "subprocess",
    "hedge_fund.exchange",
    "hedge_fund.execution",
    "hedge_fund.monitoring",
    "hedge_fund.market_data",
)
FORBIDDEN_NAMES = (
    "telegram",
    "api.telegram.org",
    "bingx",
    "api_key",
    "secret",
    "token",
    ".env",
    "place_",
    "cancel_",
)


def imported_modules(tree: ast.AST) -> set[str]:
    names: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom) and node.module:
            names.add(node.module)
        elif isinstance(node, ast.Import):
            names.update(alias.name for alias in node.names)
    return names


def test_the_report_imports_no_network_or_messaging_module() -> None:
    tree = ast.parse(SCRIPT.read_text(encoding="utf-8"))
    bad = {m for m in imported_modules(tree) for f in FORBIDDEN_MODULES if m.startswith(f)}
    assert bad == set()


def test_the_report_names_no_host_token_key_or_env_file() -> None:
    source = SCRIPT.read_text(encoding="utf-8").lower()
    for token in FORBIDDEN_NAMES:
        assert token not in source, f"{token!r} must not appear in the daily report script"
