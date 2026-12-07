"""Tests for scripts/dashboard.py: status collection from local files and the read-only server."""

from __future__ import annotations

import http.client
import importlib.util
import json
import sqlite3
import sys
import threading
from collections.abc import Iterator
from datetime import UTC, datetime
from pathlib import Path
from types import ModuleType
from typing import Any

import pytest

ROOT = Path(__file__).resolve().parents[2]
NOW = datetime(2026, 12, 3, 4, 30, tzinfo=UTC)

PLAN = """# Build Plan

## Sprint status

| # | Sprint | Status |
|---|---|---|
| 1 | Foundation | **Done** |
| 8 | Strategies | **Dip Buyer FAILED 2/9** |
| 11 | Demo run | Not started |

## Sprint 1

- [x] done thing
- [ ] open thing
"""

STATUS = {
    "trend_rider": "EVALUATED, FAILED acceptance 4/8. Not approved.",
    "dip_buyer": "APPROVED as written. **EVALUATED: FAILED acceptance, 2/9** (`x.md`).",
    "squeeze_breaker": "APPROVED as written.",
    "funding_hunter": "PROPOSED and **BLOCKED**.",
    "rotator": "PROPOSED and **BLOCKED**.",
}


@pytest.fixture(scope="module")
def dash() -> ModuleType:
    spec = importlib.util.spec_from_file_location("dashboard", ROOT / "scripts" / "dashboard.py")
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules["dashboard"] = module
    spec.loader.exec_module(module)
    return module


def bot_json(bot_id: str) -> dict[str, Any]:
    return {
        "bot": bot_id,
        "forward_start": "2026-12-03 00:00",
        "forward_end": "2027-06-03 00:00",
        "as_of": "2026-12-03 04:03",
        "pooled_summary": {"trades": 2, "net_pnl": "-5.5", "profit_factor": "0.4"},
        "symbols": [
            {
                "symbol": "BTC-USDT",
                "status": "ok",
                "last_bar": "2026-12-03 03:00",
                "summary": {"trades": 2, "net_pnl": "-5.5"},
                "open_at_last_bar": [{"side": "long"}],
            },
            {"symbol": "ETH-USDT", "status": "no forward bars yet"},
        ],
    }


def build_root(tmp_path: Path, *, enabled: tuple[str, ...] = ()) -> Path:
    for bot_id, status in STATUS.items():
        (tmp_path / "config" / "bots").mkdir(parents=True, exist_ok=True)
        flag = "true" if bot_id in enabled else "false"
        (tmp_path / "config" / "bots" / f"{bot_id}.yaml").write_text(
            f"strategy_id: {bot_id}\nname: Bot {bot_id}\nenabled: {flag}\n", encoding="utf-8"
        )
        (tmp_path / "docs" / "strategies").mkdir(parents=True, exist_ok=True)
        (tmp_path / "docs" / "strategies" / f"{bot_id}.md").write_text(
            f"# Spec\n\n- **Version:** 0.1.0\n- **Status:** {status}\n", encoding="utf-8"
        )
    (tmp_path / "docs" / "BUILD_PLAN.md").write_text(PLAN, encoding="utf-8")
    paper = tmp_path / "data" / "paper"
    paper.mkdir(parents=True)
    for bot_id in ("trend_rider", "dip_buyer", "squeeze_breaker"):
        (paper / f"{bot_id}.json").write_text(json.dumps(bot_json(bot_id)), encoding="utf-8")
    (paper / "paper.log").write_text("2026-12-03 04:03 UTC | BTC-USDT 1h: written 1\n", "utf-8")
    (paper / "loop.log").write_text("2026-12-03 04:03 UTC run ok, closed trades: a=0\n", "utf-8")
    (tmp_path / "docs" / "reports").mkdir(parents=True)
    (tmp_path / "docs" / "reports" / "2026-12-02.md").write_text("old", encoding="utf-8")
    (tmp_path / "docs" / "reports" / "2026-12-03.md").write_text("# new report", encoding="utf-8")
    (tmp_path / "dashboard").mkdir()
    (tmp_path / "dashboard" / "index.html").write_text("<html>page</html>", encoding="utf-8")
    con = sqlite3.connect(tmp_path / "data" / "market.db")
    con.execute("CREATE TABLE market_candles (symbol TEXT, timeframe TEXT, open_time TEXT)")
    con.executemany(
        "INSERT INTO market_candles VALUES (?, ?, ?)",
        [
            ("BTC-USDT", "1h", "2026-12-03 02:00:00.000000"),
            ("BTC-USDT", "1h", "2026-12-03 03:00:00.000000"),
            ("BTC-USDT", "4h", "2026-12-02 16:00:00.000000"),
            ("ETH-USDT", "1d", "2026-12-01 00:00:00.000000"),
        ],
    )
    con.commit()
    con.close()
    return tmp_path


def test_runner_ok_when_last_run_is_recent(dash: ModuleType, tmp_path: Path) -> None:
    status = dash.collect_status(build_root(tmp_path), NOW)
    assert status["runner"]["state"] == "ok"
    assert status["runner"]["age_minutes"] == 27
    assert status["runner"]["failed_runs"] == 0


def test_runner_stale_when_last_run_is_old(dash: ModuleType, tmp_path: Path) -> None:
    root = build_root(tmp_path)
    (root / "data" / "paper" / "paper.log").write_text("2026-12-03 00:03 UTC | x\n", "utf-8")
    assert dash.collect_status(root, NOW)["runner"]["state"] == "stale"


def test_runner_unknown_without_logs(dash: ModuleType, tmp_path: Path) -> None:
    status = dash.collect_status(tmp_path, NOW)
    assert status["runner"]["state"] == "unknown"
    assert status["runner"]["last_run"] is None


def test_failed_runs_are_counted_and_log_tail_is_limited(dash: ModuleType, tmp_path: Path) -> None:
    root = build_root(tmp_path)
    lines = [f"2026-12-03 0{i % 10}:00 UTC run ok" for i in range(30)]
    lines.append("2026-12-03 04:10 UTC run failed: ValueError")
    (root / "data" / "paper" / "loop.log").write_text("\n".join(lines) + "\n", "utf-8")
    runner = dash.collect_status(root, NOW)["runner"]
    assert runner["failed_runs"] == 1
    assert len(runner["loop_tail"]) == dash.LOG_TAIL
    assert runner["loop_tail"][-1].endswith("run failed: ValueError")


def test_bot_verdicts_and_scores(dash: ModuleType, tmp_path: Path) -> None:
    bots = {b["id"]: b for b in dash.collect_status(build_root(tmp_path), NOW)["bots"]}
    assert (bots["trend_rider"]["verdict"], bots["trend_rider"]["score"]) == ("failed", "4/8")
    assert (bots["dip_buyer"]["verdict"], bots["dip_buyer"]["score"]) == ("failed", "2/9")
    assert bots["squeeze_breaker"]["verdict"] == "approved"
    assert bots["funding_hunter"]["verdict"] == "blocked"
    assert bots["rotator"]["forward"] is None
    assert "**" not in bots["dip_buyer"]["spec_status"]


def test_forward_numbers_are_passed_through(dash: ModuleType, tmp_path: Path) -> None:
    bots = {b["id"]: b for b in dash.collect_status(build_root(tmp_path), NOW)["bots"]}
    forward = bots["dip_buyer"]["forward"]
    assert forward["trades"] == 2
    assert forward["symbols"][0]["open"] == 1
    assert forward["symbols"][1]["trades"] is None


def test_all_bots_disabled_is_reported_safe(dash: ModuleType, tmp_path: Path) -> None:
    safety = dash.collect_status(build_root(tmp_path), NOW)["safety"]
    assert safety == {"bots_enabled": [], "all_disabled": True}


def test_an_enabled_bot_is_flagged(dash: ModuleType, tmp_path: Path) -> None:
    root = build_root(tmp_path, enabled=("squeeze_breaker",))
    safety = dash.collect_status(root, NOW)["safety"]
    assert safety == {"bots_enabled": ["squeeze_breaker"], "all_disabled": False}


def test_data_freshness_rules(dash: ModuleType, tmp_path: Path) -> None:
    rows = {
        (r["symbol"], r["timeframe"]): r
        for r in dash.collect_status(build_root(tmp_path), NOW)["data"]["rows"]
    }
    assert rows[("BTC-USDT", "1h")]["bars"] == 2
    assert rows[("BTC-USDT", "1h")]["fresh"] is True
    assert rows[("BTC-USDT", "4h")]["fresh"] is False
    assert rows[("ETH-USDT", "1d")]["tracked"] is False
    assert rows[("ETH-USDT", "1d")]["fresh"] is False


def test_data_unavailable_without_database(dash: ModuleType, tmp_path: Path) -> None:
    assert dash.collect_status(tmp_path, NOW)["data"] == {"available": False, "rows": []}


def test_database_is_opened_read_only(dash: ModuleType, tmp_path: Path) -> None:
    root = build_root(tmp_path)
    before = (root / "data" / "market.db").stat().st_mtime_ns
    dash.collect_status(root, NOW)
    assert (root / "data" / "market.db").stat().st_mtime_ns == before


def test_sprint_states_and_open_items(dash: ModuleType, tmp_path: Path) -> None:
    plan = dash.collect_status(build_root(tmp_path), NOW)["plan"]
    assert [s["state"] for s in plan["sprints"]] == ["done", "wip", "todo"]
    assert plan["open_items"] == ["open thing"]


def test_window_progress(dash: ModuleType, tmp_path: Path) -> None:
    window = dash.collect_status(build_root(tmp_path), NOW)["window"]
    assert window["started"] is True
    assert window["days_left"] == 182
    assert 0 < window["progress_pct"] < 1


def test_window_not_started_before_forward_start(dash: ModuleType, tmp_path: Path) -> None:
    before = datetime(2026, 12, 2, 17, 0, tzinfo=UTC)
    window = dash.collect_status(build_root(tmp_path), before)["window"]
    assert window["started"] is False
    assert window["progress_pct"] == 0


def test_latest_report_is_the_newest_file(dash: ModuleType, tmp_path: Path) -> None:
    report = dash.collect_status(build_root(tmp_path), NOW)["report"]
    assert report == {"name": "2026-12-03.md", "text": "# new report"}


def test_empty_project_still_renders(dash: ModuleType, tmp_path: Path) -> None:
    status = dash.collect_status(tmp_path, NOW)
    assert len(status["bots"]) == 5
    assert status["window"] is None
    assert status["report"] is None
    assert status["plan"] == {"sprints": [], "open_items": []}


def write_ops(root: Path, checked_at: str, ok: bool = True) -> None:
    folder = root / "data" / "ops"
    folder.mkdir(parents=True, exist_ok=True)
    body = {
        "checked_at": checked_at,
        "ok": ok,
        "problems": [] if ok else ["dashboard restarted"],
        "backup": {"state": "made"},
        "disk": {"ok": True, "free_gb": 67.0, "free_pct": 30.0},
    }
    (folder / "ops_status.json").write_text(json.dumps(body), encoding="utf-8")


def test_ops_missing_when_the_guard_never_ran(dash: ModuleType, tmp_path: Path) -> None:
    assert dash.collect_status(tmp_path, NOW)["ops"]["state"] == "missing"


def test_ops_ok_problem_and_stale(dash: ModuleType, tmp_path: Path) -> None:
    write_ops(tmp_path, "2026-12-03T04:29:00Z")
    ops = dash.collect_status(tmp_path, NOW)["ops"]
    assert ops["state"] == "ok" and ops["backup"] == "made" and ops["disk"]["free_gb"] == 67.0
    write_ops(tmp_path, "2026-12-03T04:29:00Z", ok=False)
    bad = dash.collect_status(tmp_path, NOW)["ops"]
    assert bad["state"] == "problem" and bad["problems"] == ["dashboard restarted"]
    write_ops(tmp_path, "2026-12-03T03:00:00Z")
    assert dash.collect_status(tmp_path, NOW)["ops"]["state"] == "stale"


def test_a_broken_ops_file_counts_as_missing(dash: ModuleType, tmp_path: Path) -> None:
    folder = tmp_path / "data" / "ops"
    folder.mkdir(parents=True)
    (folder / "ops_status.json").write_text("{nope", encoding="utf-8")
    assert dash.collect_status(tmp_path, NOW)["ops"]["state"] == "missing"


def test_broken_bot_json_is_ignored(dash: ModuleType, tmp_path: Path) -> None:
    root = build_root(tmp_path)
    (root / "data" / "paper" / "dip_buyer.json").write_text("{not json", encoding="utf-8")
    bots = {b["id"]: b for b in dash.collect_status(root, NOW)["bots"]}
    assert bots["dip_buyer"]["forward"] is None


@pytest.fixture
def server(dash: ModuleType, tmp_path: Path) -> Iterator[tuple[str, int]]:
    root = build_root(tmp_path)
    httpd = dash.make_server(root, 0)
    thread = threading.Thread(target=httpd.serve_forever, daemon=True)
    thread.start()
    host, port = httpd.server_address[0], httpd.server_address[1]
    yield str(host), int(port)
    httpd.shutdown()
    httpd.server_close()


def fetch(
    address: tuple[str, int], method: str, path: str, headers: dict[str, str] | None = None
) -> tuple[int, bytes]:
    conn = http.client.HTTPConnection(address[0], address[1], timeout=5)
    conn.request(method, path, headers=headers or {})
    response = conn.getresponse()
    body = response.read()
    conn.close()
    return response.status, body


def test_server_listens_on_loopback_only(server: tuple[str, int]) -> None:
    assert server[0] == "127.0.0.1"


def test_server_serves_page_and_status(server: tuple[str, int]) -> None:
    status, body = fetch(server, "GET", "/")
    assert status == 200 and body == b"<html>page</html>"
    status, body = fetch(server, "GET", "/api/status?x=1")
    assert status == 200
    assert json.loads(body)["safety"]["all_disabled"] is True


def test_server_rejects_other_paths_and_methods(server: tuple[str, int]) -> None:
    assert fetch(server, "GET", "/../../etc/passwd")[0] == 404
    assert fetch(server, "GET", "/data/market.db")[0] == 404
    for method in ("POST", "PUT", "DELETE", "PATCH"):
        assert fetch(server, method, "/api/status")[0] == 405


def test_server_rejects_foreign_host_header(server: tuple[str, int]) -> None:
    assert fetch(server, "GET", "/api/status", {"Host": "evil.example"})[0] == 403
    assert fetch(server, "GET", "/api/status", {"Host": "localhost:8765"})[0] == 200


def write_run(root: Path, status: str, written_ms: int, **extra: Any) -> None:
    folder = root / "data" / "vstrun"
    folder.mkdir(parents=True, exist_ok=True)
    data = {
        "status": status,
        "written_at_ms": written_ms,
        "equity": "19990.5",
        "initial_equity": "20000",
        "pnl_pct": "-0.0475",
        "ends_ms": int(NOW.timestamp() * 1000) + 5 * 3_600_000,
        "positions": [
            {"bot": "trend_rider", "symbol": "BTC-USDT", "side": "LONG", "quantity": "1"}
        ],
        "paused": {"dip_buyer": "bot drawdown"},
        "recent": ["trend_rider BTC-USDT ORDERED"],
        **extra,
    }
    (folder / "status.json").write_text(json.dumps(data), encoding="utf-8")


def test_week_run_is_missing_until_the_run_writes_a_status(
    dash: ModuleType, tmp_path: Path
) -> None:
    assert dash.collect_status(tmp_path, NOW)["week_run"] == {"state": "missing"}


def test_week_run_shows_status_positions_and_time_left(dash: ModuleType, tmp_path: Path) -> None:
    write_run(
        tmp_path,
        "RUNNING",
        int(NOW.timestamp() * 1000) - 30_000,
        marks={"BTC-USDT": "48000.1"},
        kill_switch=False,
        exchange_state_known=True,
        started_ms=int(NOW.timestamp() * 1000) - 2 * 3_600_000,
    )
    run = dash.collect_status(tmp_path, NOW)["week_run"]
    assert run["state"] == "RUNNING" and run["hours_left"] == 5
    assert run["hours_run"] == 2
    assert run["marks"] == {"BTC-USDT": "48000.1"}
    assert run["kill_switch"] is False and run["exchange_state_known"] is True
    assert run["positions"] == ["trend_rider BTC-USDT LONG 1"]
    assert run["paused"] == ["dip_buyer: bot drawdown"]


def test_week_run_is_stale_when_the_status_stops_updating(dash: ModuleType, tmp_path: Path) -> None:
    write_run(tmp_path, "RUNNING", int(NOW.timestamp() * 1000) - 20 * 60_000)
    assert dash.collect_status(tmp_path, NOW)["week_run"]["state"] == "stale"


def test_a_finished_week_run_is_not_reported_stale(dash: ModuleType, tmp_path: Path) -> None:
    write_run(tmp_path, "HALTED", int(NOW.timestamp() * 1000) - 3_600_000, halt_reason="x")
    run = dash.collect_status(tmp_path, NOW)["week_run"]
    assert run["state"] == "HALTED" and run["halt_reason"] == "x"
