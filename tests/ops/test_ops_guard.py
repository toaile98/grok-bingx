"""Tests for scripts/ops_guard.py: process checks, restart, backup, disk, heartbeat.

Nothing here starts a real process: the launcher and the process finder are replaced.
"""

from __future__ import annotations

import importlib.util
import json
import os
import sqlite3
import sys
from collections.abc import Sequence
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import ModuleType

import pytest

ROOT = Path(__file__).resolve().parents[2]
NOW = datetime(2026, 12, 3, 12, 0, tzinfo=UTC)


@pytest.fixture(scope="module")
def guard() -> ModuleType:
    spec = importlib.util.spec_from_file_location("ops_guard", ROOT / "scripts" / "ops_guard.py")
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules["ops_guard"] = module
    spec.loader.exec_module(module)
    return module


class Launcher:
    def __init__(self) -> None:
        self.calls: list[tuple[list[str], Path, Path]] = []

    def __call__(self, argv: Sequence[str], cwd: Path, log: Path) -> int:
        self.calls.append((list(argv), cwd, log))
        return 4242


def make_root(tmp_path: Path, *, with_db: bool = True) -> Path:
    (tmp_path / "data" / "paper").mkdir(parents=True)
    (tmp_path / "data" / "paper" / "trend_rider.json").write_text('{"x": 1}', encoding="utf-8")
    if with_db:
        con = sqlite3.connect(tmp_path / "data" / "market.db")
        con.execute("create table t (a integer)")
        con.execute("insert into t values (1)")
        con.commit()
        con.close()
    return tmp_path


def touch(path: Path, when: datetime) -> None:
    path.write_text("x", encoding="utf-8")
    stamp = when.timestamp()
    os.utime(path, (stamp, stamp))


def fake_proc(root: Path, pid: int, *argv: str) -> None:
    folder = root / str(pid)
    folder.mkdir(parents=True)
    (folder / "cmdline").write_bytes(b"\0".join(a.encode() for a in argv) + b"\0")


# --------------------------------------------------------------------------- process finder
def test_find_pids_matches_script_and_args(guard: ModuleType, tmp_path: Path) -> None:
    runner, dash = guard.SERVICES
    fake_proc(tmp_path, 101, "python", "-u", "scripts/paper_forward.py", "--loop")
    fake_proc(tmp_path, 102, "python", "scripts/paper_forward.py")  # no --loop: a one-shot run
    fake_proc(tmp_path, 103, "python", "-u", "scripts/dashboard.py", "--port", "8800")
    fake_proc(tmp_path, 104, "python", "scripts/ops_guard.py", "--loop")
    (tmp_path / "self").mkdir()  # a non-numeric entry is ignored
    assert guard.find_pids(runner, tmp_path) == [101]
    assert guard.find_pids(dash, tmp_path) == [103]


# ------------------------------------------------------------------------------- services
def test_a_missing_service_is_restarted_with_its_fixed_command(
    guard: ModuleType, tmp_path: Path
) -> None:
    root = make_root(tmp_path)
    launcher = Launcher()
    result = guard.check_service(guard.SERVICES[0], root, NOW, pids=lambda s: [], start=launcher)
    assert result["state"] == "restarted" and result["pid"] == 4242
    (argv, cwd, log) = launcher.calls[0]
    assert argv[1:2] == ["-u"]
    assert argv[2].endswith("scripts/paper_forward.py") and argv[3:] == ["--loop"]
    assert cwd == root and log == root / "data" / "paper" / "loop.log"


def test_a_running_service_is_left_alone(guard: ModuleType, tmp_path: Path) -> None:
    root = make_root(tmp_path)
    touch(root / "data" / "paper" / "loop.log", NOW - timedelta(minutes=30))
    launcher = Launcher()
    result = guard.check_service(guard.SERVICES[0], root, NOW, pids=lambda s: [7], start=launcher)
    assert result["state"] == "running" and launcher.calls == []


def test_a_silent_runner_is_reported_as_stalled_not_killed_or_restarted(
    guard: ModuleType, tmp_path: Path
) -> None:
    root = make_root(tmp_path)
    touch(root / "data" / "paper" / "loop.log", NOW - timedelta(hours=5))
    launcher = Launcher()
    result = guard.check_service(guard.SERVICES[0], root, NOW, pids=lambda s: [7], start=launcher)
    assert result["state"] == "stalled"
    assert launcher.calls == []


def test_the_services_table_only_holds_the_two_known_local_scripts(guard: ModuleType) -> None:
    assert [(s.script, s.args) for s in guard.SERVICES] == [
        ("paper_forward.py", ("--loop",)),
        ("dashboard.py", ()),
    ]


# --------------------------------------------------------------------------------- backup
def test_backup_is_a_consistent_copy_and_is_not_repeated_the_same_day(
    guard: ModuleType, tmp_path: Path
) -> None:
    root = make_root(tmp_path)
    first = guard.run_backup(root, NOW, disk_ok=True)
    assert first["state"] == "made" and first["paper_files"] == 1
    copy = root / "data" / "backups" / "market-2026-12-03.db"
    con = sqlite3.connect(copy)
    assert con.execute("select a from t").fetchall() == [(1,)]
    con.close()
    assert (root / "data" / "backups" / "paper-2026-12-03" / "trend_rider.json").exists()
    assert guard.run_backup(root, NOW, disk_ok=True)["state"] == "done_today"


def test_backup_keeps_only_the_last_few(guard: ModuleType, tmp_path: Path) -> None:
    root = make_root(tmp_path)
    for day in range(1, 11):
        guard.run_backup(root, NOW.replace(day=day), disk_ok=True)
    kept = sorted(p.name for p in (root / "data" / "backups").glob("market-*.db"))
    assert len(kept) == guard.BACKUP_KEEP
    assert kept[-1] == "market-2026-12-10.db"
    assert len(list((root / "data" / "backups").glob("paper-*"))) == guard.BACKUP_KEEP


def test_backup_is_skipped_when_the_disk_is_low_and_never_touches_the_source(
    guard: ModuleType, tmp_path: Path
) -> None:
    root = make_root(tmp_path)
    before = (root / "data" / "market.db").read_bytes()
    assert guard.run_backup(root, NOW, disk_ok=False)["state"] == "skipped_disk_low"
    assert not (root / "data" / "backups").exists()
    assert (root / "data" / "market.db").read_bytes() == before


def test_backup_without_a_database_is_reported(guard: ModuleType, tmp_path: Path) -> None:
    root = make_root(tmp_path, with_db=False)
    assert guard.run_backup(root, NOW, disk_ok=True)["state"] == "no_database"


def test_a_corrupt_database_gives_a_failed_backup_and_no_partial_file(
    guard: ModuleType, tmp_path: Path
) -> None:
    root = make_root(tmp_path, with_db=False)
    (root / "data" / "market.db").write_bytes(b"this is not a database" * 100)
    result = guard.run_backup(root, NOW, disk_ok=True)
    assert result["state"] == "failed"
    assert list((root / "data" / "backups").glob("market-*")) == []


# ---------------------------------------------------------------------------------- disk
def test_disk_status_flags_low_space(
    guard: ModuleType, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    usage = type("U", (), {"total": 100 * 10**9, "free": 3 * 10**9})
    monkeypatch.setattr(guard.shutil, "disk_usage", lambda p: usage)
    assert guard.disk_status(tmp_path)["ok"] is False
    usage2 = type("U", (), {"total": 100 * 10**9, "free": 50 * 10**9})
    monkeypatch.setattr(guard.shutil, "disk_usage", lambda p: usage2)
    assert guard.disk_status(tmp_path)["ok"] is True


# ---------------------------------------------------------------------------------- a pass
def test_run_once_writes_a_heartbeat_with_problems_listed(
    guard: ModuleType, tmp_path: Path
) -> None:
    root = make_root(tmp_path)
    touch(root / "data" / "paper" / "loop.log", NOW - timedelta(minutes=5))
    launcher = Launcher()
    status = guard.run_once(
        root, NOW, pids=lambda s: [] if s.name == "dashboard" else [9], start=launcher
    )
    written = json.loads((root / "data" / "ops" / "ops_status.json").read_text(encoding="utf-8"))
    assert written == status
    assert status["checked_at"] == "2026-12-03T12:00:00Z"
    assert "dashboard restarted" in status["problems"]
    assert status["ok"] is False
    assert len(launcher.calls) == 1


def test_run_once_is_ok_when_everything_is_healthy(guard: ModuleType, tmp_path: Path) -> None:
    root = make_root(tmp_path)
    touch(root / "data" / "paper" / "loop.log", NOW - timedelta(minutes=5))
    status = guard.run_once(root, NOW, pids=lambda s: [9], start=Launcher())
    assert status["ok"] is True and status["problems"] == []
    assert status["backup"]["state"] == "made"


# ----------------------------------------------------------------------------------- lock
def test_only_one_guard_can_hold_the_lock(guard: ModuleType, tmp_path: Path) -> None:
    first = guard.acquire_lock(tmp_path)
    assert first is not None
    assert guard.acquire_lock(tmp_path) is None
    first.close()
    again = guard.acquire_lock(tmp_path)
    assert again is not None
    again.close()
