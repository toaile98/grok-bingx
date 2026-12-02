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


def test_the_real_order_endpoint_is_named_in_exactly_one_module() -> None:
    needle = '"/openApi/swap/v2/trade/order"'
    holders = [p.name for p in _py_files() if needle in p.read_text(encoding="utf-8")]
    assert holders == ["bingx_vst_trading.py"]


def test_the_stop_replace_endpoint_is_named_in_exactly_one_module() -> None:
    holders = [p.name for p in _py_files() if "cancelReplace" in p.read_text(encoding="utf-8")]
    assert holders == ["bingx_vst_trading.py"]


def test_dangerous_endpoints_and_parameters_are_absent_from_the_source() -> None:
    forbidden = [
        "closeAllPositions",
        "allOpenOrders",
        "getVst",
        "trade/leverage",
        "trade/marginType",
        "batchOrders",
        "trade/amend",
        "cancelAllAfter",
        "oneClickReversePosition",
    ]
    offenders = []
    for p in _py_files():
        text = p.read_text(encoding="utf-8")
        offenders += [f"{p.name}: {word}" for word in forbidden if word in text]
    assert offenders == []


def test_order_writes_are_never_switched_on_inside_the_package() -> None:
    # Only scripts and tests may construct the trading client with writes enabled. The
    # application wiring (Sprint 10) must change this test on purpose, in review.
    offenders = [
        p.name for p in _py_files() if "permit_writes=True" in p.read_text(encoding="utf-8")
    ]
    assert offenders == []


def test_the_only_non_exchange_host_is_telegram_and_it_is_named_in_one_module() -> None:
    """Alerts go to api.telegram.org. No other host name may appear in the source tree, and the
    exchange allowlist stays exactly the VST host."""
    holders = [p.name for p in _py_files() if "api.telegram.org" in p.read_text(encoding="utf-8")]
    assert holders == ["alerts.py"]
    hosts = set()
    for p in _py_files():
        hosts.update(re.findall(r"https?://([A-Za-z0-9.-]+)", p.read_text(encoding="utf-8")))
    assert hosts <= {"open-api-vst.bingx.com", "api.telegram.org"}, hosts
