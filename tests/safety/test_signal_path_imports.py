"""The signal path must not be able to reach an exchange or sign a request.

Static check of src/hedge_fund/signals: it may import the Risk Engine, the Order Manager, the
ledger and the strategy interface, but no signing, trading-client, gateway-adapter or network code.
"""

from __future__ import annotations

import ast
from pathlib import Path

PACKAGE = Path(__file__).resolve().parents[2] / "src" / "hedge_fund" / "signals"
FORBIDDEN_MODULES = (
    "hedge_fund.exchange.bingx_vst_trading",
    "hedge_fund.exchange.signed_http",
    "hedge_fund.exchange.bingx_readonly_account",
    "hedge_fund.exchange.signing",
    "hedge_fund.execution.bingx_gateway",
    "hedge_fund.monitoring",
    "urllib",
    "requests",
    "httpx",
    "aiohttp",
    "socket",
    "subprocess",
)
FORBIDDEN_NAMES = ("api_key", "secret", "telegram", "place_order", "/trade/order", "leverage(")


def imported_modules(tree: ast.AST) -> set[str]:
    names: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom) and node.module:
            names.add(node.module)
        elif isinstance(node, ast.Import):
            names.update(alias.name for alias in node.names)
    return names


def test_the_signal_package_exists_and_has_modules() -> None:
    assert len(list(PACKAGE.glob("*.py"))) >= 4


def test_the_signal_package_imports_no_trading_client_signing_or_network_module() -> None:
    bad: set[str] = set()
    for path in PACKAGE.glob("*.py"):
        tree = ast.parse(path.read_text(encoding="utf-8"))
        bad |= {m for m in imported_modules(tree) for f in FORBIDDEN_MODULES if m.startswith(f)}
    assert bad == set()


def test_the_signal_package_names_no_key_or_order_endpoint() -> None:
    for path in PACKAGE.glob("*.py"):
        source = path.read_text(encoding="utf-8").lower()
        for name in FORBIDDEN_NAMES:
            assert name not in source, f"{name!r} must not appear in {path.name}"
