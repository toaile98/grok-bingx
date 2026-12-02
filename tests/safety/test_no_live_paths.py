"""Static safety checks over the source tree: no production host, no live mode,
no withdrawal/transfer methods, no configurable base URL."""

import re
from pathlib import Path

SRC = Path(__file__).resolve().parents[2] / "src"
CONFIG = Path(__file__).resolve().parents[2] / "config"


def _py_files() -> list[Path]:
    return sorted(SRC.rglob("*.py"))


def test_source_tree_is_not_empty() -> None:
    assert _py_files()


def test_no_production_host_in_source() -> None:
    offenders = [p for p in _py_files() if "open-api.bingx.com" in p.read_text(encoding="utf-8")]
    assert offenders == []


def test_no_withdraw_or_transfer_methods() -> None:
    pattern = re.compile(r"def\s+\w*(withdraw|transfer)\w*\s*\(", re.IGNORECASE)
    offenders = [p for p in _py_files() if pattern.search(p.read_text(encoding="utf-8"))]
    assert offenders == []


def test_no_live_mode_enum_or_adapter() -> None:
    pattern = re.compile(r"\bLIVE\b|class\s+\w*Live\w*|live_adapter", re.IGNORECASE)
    allowed_phrase = re.compile(r"allow_live_trading|live trading", re.IGNORECASE)
    offenders = []
    for p in _py_files():
        for line in p.read_text(encoding="utf-8").splitlines():
            if pattern.search(line) and not allowed_phrase.search(line):
                offenders.append(f"{p.name}: {line.strip()}")
    assert offenders == []


def test_no_base_url_setting_in_config() -> None:
    for p in CONFIG.rglob("*.yaml"):
        text = p.read_text(encoding="utf-8").lower()
        assert "base_url" not in text.replace("no base_url", "")
        assert "http" not in text
