"""Tests for scripts/daily_report.py: pure report building on fixed inputs."""

from __future__ import annotations

import importlib.util
import sys
from datetime import UTC, datetime
from pathlib import Path
from types import ModuleType
from typing import Any

import pytest

ROOT = Path(__file__).resolve().parents[2]


@pytest.fixture(scope="module")
def report() -> ModuleType:
    spec = importlib.util.spec_from_file_location(
        "daily_report", ROOT / "scripts" / "daily_report.py"
    )
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules["daily_report"] = module
    spec.loader.exec_module(module)
    return module


NOW = datetime(2026, 12, 3, 5, 0, tzinfo=UTC)
PLAN = """# Build Plan

## Sprint status

| # | Sprint | Status |
|---|---|---|
| 1 | Foundation | **Done** |
| 8 | Remaining strategies | **Squeeze Breaker FAILED 2/9** |

## Sprint 1 - Foundation

- [x] done item
- [ ] open item one
- [ ] open item two
"""


def bot(bot_id: str, trades: int = 0, pf: str | None = None) -> dict[str, Any]:
    return {
        "bot": bot_id,
        "forward_start": "2026-12-03 00:00",
        "forward_end": "2027-06-03 00:00",
        "as_of": "2026-12-03 04:02",
        "pooled_summary": {
            "trades": trades,
            "net_pnl": "0",
            "profit_factor": pf,
            "net_pnl_without_best_trade": "0",
            "best_trade_net": "0",
        },
        "symbols": [
            {"symbol": "BTC-USDT", "status": "no forward bars yet"},
            {"symbol": "ETH-USDT", "status": "ok", "open_at_last_bar": [{"side": "long"}]},
        ],
    }


def test_run_health_fresh_run_is_not_stale(report: ModuleType) -> None:
    lines = report.run_health(NOW, ["2026-12-03 04:02 UTC | ok"], [])
    assert lines[0] == "Lần chạy cuối: 2026-12-03 04:02 UTC."


def test_run_health_warns_when_last_run_is_old(report: ModuleType) -> None:
    lines = report.run_health(NOW, ["2026-12-02 17:21 UTC | "], [])
    assert lines[0].startswith("CẢNH BÁO")


def test_run_health_without_log_says_so(report: ModuleType) -> None:
    assert report.run_health(NOW, [], [])[0] == "Chưa có lần chạy nào trong paper.log."


def test_run_health_counts_failed_loop_runs(report: ModuleType) -> None:
    loop = ["2026-12-03 04:02 UTC run ok", "2026-12-03 05:02 UTC run failed: ValueError"]
    lines = report.run_health(NOW, ["2026-12-03 04:02 UTC | "], loop)
    assert "Số lần chạy lỗi trong loop.log: 1" in lines
    assert any(line.endswith("run failed: ValueError") for line in lines)


def test_bot_section_shows_status_and_open_positions(report: ModuleType) -> None:
    lines = report.bot_section("dip_buyer", bot("dip_buyer", trades=0))
    assert "- BTC-USDT: no forward bars yet" in lines
    assert "- ETH-USDT: ok; đang mở: 1" in lines


def test_bot_section_missing_profit_factor_is_explicit(report: ModuleType) -> None:
    lines = report.bot_section("dip_buyer", bot("dip_buyer", trades=0, pf=None))
    assert any("PF: chưa có" in line for line in lines)


def test_sprint_rows_only_from_status_table(report: ModuleType) -> None:
    rows = report.sprint_rows(PLAN)
    assert rows == [
        "Sprint 1 (Foundation): **Done**",
        "Sprint 8 (Remaining strategies): **Squeeze Breaker FAILED 2/9**",
    ]


def test_open_items_lists_unchecked_boxes_only(report: ModuleType) -> None:
    assert report.open_items(PLAN) == ["open item one", "open item two"]


def test_build_report_has_all_sections_and_countdown(report: ModuleType) -> None:
    bots = {"trend_rider": bot("trend_rider")}
    text = report.build_report(NOW, bots, ["2026-12-03 04:02 UTC | "], [], PLAN)
    assert text.startswith("# Báo cáo hằng ngày 2026-12-03 (UTC)")
    assert "Còn 182 ngày đến hết cửa sổ forward (theo ngày UTC)." in text
    assert "### trend_rider" in text
    assert "### squeeze_breaker" in text
    assert "Không có dữ liệu (file chưa được tạo)." in text
    assert "- open item two" in text


def test_build_report_without_inputs_still_renders(report: ModuleType) -> None:
    text = report.build_report(NOW, {}, [], [], "")
    assert "Chưa có lần chạy nào trong paper.log." in text
    assert "Không đọc được bảng sprint." in text
    assert "- Không có." in text
