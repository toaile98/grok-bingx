"""Operations guard for the paper-only project: keep two local services alive, back up, watch disk.

What it does, locally and nothing else:
  * restart the forward paper runner and the dashboard if their process is gone (it only ever
    starts the two fixed commands in SERVICES; the runner places no orders by design);
  * report a runner that is alive but has not logged for a long time (it is NOT killed);
  * once a day make a consistent copy of data/market.db and of the paper state files, keep the last
    few, and refuse to back up when the disk is nearly full;
  * check free disk space;
  * write a heartbeat to data/ops/ops_status.json (read by the dashboard).

It imports no exchange, execution, messaging or network-client code (enforced by
tests/safety/test_ops_guard_scope.py) and never opens the credentials file.

Usage (WSL venv, repo root):
    python scripts/ops_guard.py --once            # one pass, prints the status
    python scripts/ops_guard.py --loop            # a pass every 60 s; one instance only (lock file)
"""

from __future__ import annotations

import argparse
import fcntl
import json
import shutil
import sqlite3
import subprocess  # noqa: S404 - only the fixed commands in SERVICES are ever started
import sys
import time
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
LOOP_INTERVAL_S = 60
RUNNER_STALE_AFTER = timedelta(hours=3)  # the runner logs once per hour
BACKUP_KEEP = 7
MIN_FREE_GB = 5.0
MIN_FREE_PCT = 10.0
LOCK_NAME = "guard.lock"


@dataclass(frozen=True)
class Service:
    name: str
    script: str  # file name under scripts/
    args: tuple[str, ...]
    log: str  # file name under data/paper/ that the service's output goes to
    heartbeat_log: str | None = None  # file under data/paper/ the service appends to when healthy


SERVICES: tuple[Service, ...] = (
    Service("paper_runner", "paper_forward.py", ("--loop",), "loop.log", heartbeat_log="loop.log"),
    Service("dashboard", "dashboard.py", (), "dashboard.log"),
)

Launcher = Callable[[Sequence[str], Path, Path], int]


# ---------------------------------------------------------------------------------- processes
def find_pids(service: Service, proc_root: Path = Path("/proc")) -> list[int]:
    """PIDs whose command line is ``python ... scripts/<script> <args>`` for this service."""
    found: list[int] = []
    for entry in proc_root.iterdir():
        if not entry.name.isdigit():
            continue
        try:
            raw = (entry / "cmdline").read_bytes()
        except OSError:
            continue
        parts = [p for p in raw.decode("utf-8", "replace").split("\0") if p]
        names = [Path(p).name for p in parts]
        if service.script in names:
            index = names.index(service.script)
            if all(arg in parts[index + 1 :] for arg in service.args):
                found.append(int(entry.name))
    return found


def launch(argv: Sequence[str], cwd: Path, log: Path) -> int:
    """Start a detached process, output appended to ``log``. Returns its pid."""
    log.parent.mkdir(parents=True, exist_ok=True)
    with log.open("ab") as out:
        process = subprocess.Popen(  # noqa: S603 - argv comes from the fixed SERVICES table
            list(argv),
            cwd=cwd,
            stdout=out,
            stderr=out,
            stdin=subprocess.DEVNULL,
            start_new_session=True,
        )
    return process.pid


def service_command(service: Service, root: Path) -> list[str]:
    return [sys.executable, "-u", str(root / "scripts" / service.script), *service.args]


def check_service(
    service: Service,
    root: Path,
    now: datetime,
    *,
    pids: Callable[[Service], list[int]] = find_pids,
    start: Launcher = launch,
) -> dict[str, Any]:
    paper = root / "data" / "paper"
    found = pids(service)
    result: dict[str, Any] = {"name": service.name, "pids": found}
    if not found:
        pid = start(service_command(service, root), root, paper / service.log)
        result.update(state="restarted", pid=pid)
        return result
    result["state"] = "running"
    if service.heartbeat_log is not None:
        age = file_age(paper / service.heartbeat_log, now)
        result["log_age_s"] = None if age is None else int(age.total_seconds())
        if age is None or age > RUNNER_STALE_AFTER:
            result["state"] = "stalled"  # alive but silent: reported, never killed
    return result


def file_age(path: Path, now: datetime) -> timedelta | None:
    try:
        modified = datetime.fromtimestamp(path.stat().st_mtime, UTC)
    except OSError:
        return None
    return now - modified


# ------------------------------------------------------------------------------------ disk
def disk_status(path: Path) -> dict[str, Any]:
    usage = shutil.disk_usage(path)
    free_gb = usage.free / 1e9
    free_pct = 100.0 * usage.free / usage.total
    ok = free_gb >= MIN_FREE_GB and free_pct >= MIN_FREE_PCT
    return {"ok": ok, "free_gb": round(free_gb, 1), "free_pct": round(free_pct, 1)}


# ---------------------------------------------------------------------------------- backup
def backup_market_db(src: Path, dest_dir: Path, day: str) -> Path:
    """Consistent copy of an SQLite database (works while it is being written to)."""
    dest_dir.mkdir(parents=True, exist_ok=True)
    dest = dest_dir / f"market-{day}.db"
    temp = dest.with_suffix(".tmp")
    temp.unlink(missing_ok=True)
    try:
        source = sqlite3.connect(f"file:{src.as_posix()}?mode=ro", uri=True)
        target = sqlite3.connect(temp)
        try:
            source.backup(target)
        finally:
            target.close()
            source.close()
        check = sqlite3.connect(temp)
        try:
            verdict = check.execute("PRAGMA integrity_check").fetchone()
        finally:
            check.close()
        if verdict is None or verdict[0] != "ok":
            raise RuntimeError("backup failed the integrity check")
        temp.replace(dest)
    except BaseException:
        temp.unlink(missing_ok=True)  # never leave a partial file behind
        raise
    return dest


def backup_paper_state(paper_dir: Path, dest_dir: Path, day: str) -> int:
    target = dest_dir / f"paper-{day}"
    target.mkdir(parents=True, exist_ok=True)
    count = 0
    for path in sorted(paper_dir.glob("*.json")):
        shutil.copy2(path, target / path.name)
        count += 1
    return count


def prune_backups(dest_dir: Path, keep: int = BACKUP_KEEP) -> list[str]:
    removed: list[str] = []
    for pattern in ("market-*.db", "paper-*"):
        items = sorted(dest_dir.glob(pattern), key=lambda p: p.name)
        for old in items[: max(0, len(items) - keep)]:
            if old.is_dir():
                shutil.rmtree(old)
            else:
                old.unlink()
            removed.append(old.name)
    return removed


def run_backup(root: Path, now: datetime, disk_ok: bool) -> dict[str, Any]:
    day = now.strftime("%Y-%m-%d")
    dest_dir = root / "data" / "backups"
    db = root / "data" / "market.db"
    if (dest_dir / f"market-{day}.db").exists():
        return {"state": "done_today", "day": day}
    if not disk_ok:
        return {"state": "skipped_disk_low", "day": day}
    if not db.exists():
        return {"state": "no_database", "day": day}
    try:
        backup_market_db(db, dest_dir, day)
        files = backup_paper_state(root / "data" / "paper", dest_dir, day)
    except (OSError, sqlite3.Error, RuntimeError) as exc:
        return {"state": "failed", "day": day, "error": f"{type(exc).__name__}: {exc}"}
    return {"state": "made", "day": day, "paper_files": files, "pruned": prune_backups(dest_dir)}


# ------------------------------------------------------------------------------------ pass
def run_once(
    root: Path,
    now: datetime,
    *,
    pids: Callable[[Service], list[int]] = find_pids,
    start: Launcher = launch,
) -> dict[str, Any]:
    (root / "data" / "ops").mkdir(parents=True, exist_ok=True)
    disk = disk_status(root)
    services = [check_service(s, root, now, pids=pids, start=start) for s in SERVICES]
    backup = run_backup(root, now, bool(disk["ok"]))
    problems = [f"{s['name']} {s['state']}" for s in services if s["state"] != "running"]
    if not disk["ok"]:
        problems.append("disk space low")
    if backup["state"] in ("failed", "skipped_disk_low", "no_database"):
        problems.append(f"backup {backup['state']}")
    status = {
        "checked_at": now.strftime("%Y-%m-%dT%H:%M:%SZ"),
        "ok": not problems,
        "problems": problems,
        "services": services,
        "backup": backup,
        "disk": disk,
    }
    out = root / "data" / "ops" / "ops_status.json"
    temp = out.with_suffix(".tmp")
    temp.write_text(json.dumps(status, indent=2) + "\n", encoding="utf-8")
    temp.replace(out)
    return status


def acquire_lock(root: Path) -> Any:
    """One guard at a time. The returned file object must stay open for the lock to hold."""
    (root / "data" / "ops").mkdir(parents=True, exist_ok=True)
    handle = (root / "data" / "ops" / LOCK_NAME).open("w")
    try:
        fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        handle.close()
        return None
    return handle


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--once", action="store_true")
    mode.add_argument("--loop", action="store_true")
    args = parser.parse_args()
    lock = acquire_lock(ROOT)
    if lock is None:
        print("another ops guard is already running", file=sys.stderr)
        return 1
    while True:
        status = run_once(ROOT, datetime.now(UTC))
        print(json.dumps({k: status[k] for k in ("checked_at", "ok", "problems")}), flush=True)
        if args.once:
            return 0 if status["ok"] else 2
        time.sleep(LOOP_INTERVAL_S)


if __name__ == "__main__":
    raise SystemExit(main())
