"""Static limits of the owner-authorised week run (D-M9).

The run package may only reach the exchange through the signal pipeline and the gateway that the
script hands it. It never builds an exchange client, never sends a message, and has no call that
changes leverage, margin or position mode. The script talks to the VST host only through the
project's guarded clients and sends no outbound message.
"""

from __future__ import annotations

import ast
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
RUN_PACKAGE = sorted((ROOT / "src" / "hedge_fund" / "vstrun").glob("*.py"))
SCRIPT = ROOT / "scripts" / "vst_week_run.py"
ALL_FILES = [*RUN_PACKAGE, SCRIPT]

FORBIDDEN_IN_PACKAGE_IMPORTS = (
    "hedge_fund.exchange.bingx_vst_trading",
    "hedge_fund.exchange.bingx_readonly_account",
    "hedge_fund.exchange.signed_http",
    "hedge_fund.exchange.bingx_test_order",
    "hedge_fund.config.loader",
    "urllib",
    "requests",
    "smtplib",
    "socket",
)
FORBIDDEN_WORDS = (
    "telegramalertsink",
    "telegram_bot_token",
    "telegram_chat_id",
    "api.telegram",
    "leverage(",
    "set_leverage",
    "change_leverage",
    "margintype",
    "margin_type",
    "set_margin",
    "set_position_mode",
    "positionmode",
    "close_all",
    "getvst",
    "transfer",
    "withdraw",
    'dualsideposition": "true',
    "os.system",
    "shell=true",
)


def imports_of(path: Path) -> set[str]:
    tree = ast.parse(path.read_text(encoding="utf-8"))
    found: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom) and node.module:
            found.add(node.module)
        elif isinstance(node, ast.Import):
            found.update(alias.name for alias in node.names)
    return found


def test_the_run_package_builds_no_exchange_client_and_reads_no_secrets() -> None:
    for path in RUN_PACKAGE:
        for module in imports_of(path):
            for bad in FORBIDDEN_IN_PACKAGE_IMPORTS:
                assert not (module == bad or module.startswith(bad + ".")), (path.name, module)


def test_no_leverage_margin_position_mode_transfer_or_message_calls() -> None:
    for path in ALL_FILES:
        source = path.read_text(encoding="utf-8").lower()
        for word in FORBIDDEN_WORDS:
            assert word not in source, f"{word!r} in {path.name}"


def test_no_url_or_host_is_written_in_the_run_code() -> None:
    for path in ALL_FILES:
        text = path.read_text(encoding="utf-8")
        assert not re.search(r"https?://", text), path.name
        assert "bingx.com" not in text, path.name


def test_the_script_uses_only_the_project_clients_and_log_alerts() -> None:
    source = SCRIPT.read_text(encoding="utf-8")
    modules = imports_of(SCRIPT)
    assert "httpx" not in modules and "requests" not in modules
    assert "LogAlertSink" in source
    assert "telegramalertsink" not in source.lower() and "api.telegram" not in source.lower()


def test_orders_need_the_explicit_flag_and_the_write_permit_follows_it() -> None:
    source = SCRIPT.read_text(encoding="utf-8")
    assert "--i-approve-vst-demo-orders" in source
    assert "permit_writes=approved" in source
    assert "permit_writes=True" not in source


def test_no_bot_is_enabled_by_the_run_code_itself() -> None:
    for path in ALL_FILES:
        assert "enabled=True" not in path.read_text(encoding="utf-8").replace(" ", ""), path.name
