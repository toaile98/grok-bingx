"""The forward paper runner must not be able to place an order.

Static check of scripts/paper_forward.py: it may import only the public market-data client and the
backtest engine, and it must not name any order, key or signing code.
"""

from __future__ import annotations

import ast
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
SCRIPT = ROOT / "scripts" / "paper_forward.py"
FORBIDDEN_MODULES = {
    "hedge_fund.exchange.bingx_vst_trading",
    "hedge_fund.exchange.signed_http",
    "hedge_fund.exchange.bingx_readonly_account",
    "hedge_fund.exchange.signing",
    "hedge_fund.execution",
}
FORBIDDEN_NAMES = ("api_key", "secret", "place_", "cancel_", "cancelReplace", "/trade/order")


def imported_modules(tree: ast.AST) -> set[str]:
    names: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom) and node.module:
            names.add(node.module)
        elif isinstance(node, ast.Import):
            names.update(alias.name for alias in node.names)
    return names


def test_the_runner_imports_no_trading_or_signing_module() -> None:
    tree = ast.parse(SCRIPT.read_text(encoding="utf-8"))
    bad = {m for m in imported_modules(tree) for f in FORBIDDEN_MODULES if m.startswith(f)}
    assert bad == set()


def test_the_runner_names_no_order_key_or_signing_identifier() -> None:
    source = SCRIPT.read_text(encoding="utf-8")
    for token in FORBIDDEN_NAMES:
        assert token not in source, f"{token!r} must not appear in the forward runner"
