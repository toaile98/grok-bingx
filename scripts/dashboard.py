"""Local read-only dashboard for the paper-only project. NO orders, NO outbound traffic.

Serves one static page (dashboard/index.html) and one JSON endpoint (/api/status) on 127.0.0.1.
Everything shown is read from local files: data/paper/*.json and logs, data/market.db (opened
read-only), config/bots/*.yaml, docs/strategies/*.md, docs/BUILD_PLAN.md and docs/reports/*.md.
It imports no exchange, execution, messaging or network-client code (enforced by
tests/safety/test_dashboard_read_only.py) and never opens the credentials file.

Usage (WSL venv, repo root):
    python scripts/dashboard.py              # then open http://127.0.0.1:8765
    python scripts/dashboard.py --port 8800
"""

from __future__ import annotations

import argparse
import json
import re
import sqlite3
import sys
from datetime import UTC, datetime, timedelta
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(Path(__file__).resolve().parent))

import daily_report  # noqa: E402

HOST = "127.0.0.1"
DEFAULT_PORT = 8765
BOT_IDS = ("trend_rider", "dip_buyer", "squeeze_breaker", "funding_hunter", "rotator")
FORWARD_BOTS = ("trend_rider", "dip_buyer", "squeeze_breaker")
TRACKED_INTERVALS = {"1h": 1.0, "4h": 4.0}
STATIC_INTERVALS = {"1d": 24.0}
STALE_AFTER = timedelta(hours=3)
LOG_TAIL = 12
MAX_LINE = 220
MAX_REPORT_CHARS = 20_000
STATUS_LINE = re.compile(r"^-\s*\*\*Status:\*\*\s*(.+)$")
SCORE = re.compile(r"(\d+/\d+)")
SPRINT_ROW = re.compile(r"^\|\s*(\d+)\s*\|")


def _clip(text: str, limit: int = MAX_LINE) -> str:
    return text if len(text) <= limit else text[:limit] + "..."


def _plain(markdown: str) -> str:
    return re.sub(r"[*`]", "", markdown).strip()


def _read(path: Path) -> str:
    try:
        return path.read_text(encoding="utf-8")
    except OSError:
        return ""


def _tail(path: Path, count: int) -> list[str]:
    return [_clip(line) for line in _read(path).splitlines()[-count:]]


def _yaml_value(text: str, key: str) -> str | None:
    match = re.search(rf"^{re.escape(key)}:\s*(.+?)\s*$", text, re.MULTILINE)
    return match.group(1) if match else None


def spec_verdict(status: str) -> str:
    if "FAILED" in status:
        return "failed"
    if "BLOCKED" in status:
        return "blocked"
    if "APPROVED" in status:
        return "approved"
    return "draft"


def spec_status(path: Path) -> str:
    for line in _read(path).splitlines():
        match = STATUS_LINE.match(line)
        if match:
            return _plain(match.group(1))
    return ""


def runner_state(now: datetime, paper_dir: Path) -> dict[str, Any]:
    paper_log = _read(paper_dir / "paper.log").splitlines()
    loop_log = _read(paper_dir / "loop.log").splitlines()
    last = daily_report.last_run_time(paper_log)
    if last is None:
        state, age = "unknown", None
    else:
        age = int((now - last).total_seconds() // 60)
        state = "ok" if now - last <= STALE_AFTER else "stale"
    return {
        "state": state,
        "last_run": last.isoformat() if last else None,
        "age_minutes": age,
        "failed_runs": sum(1 for line in loop_log if "run failed" in line),
        "loop_tail": _tail(paper_dir / "loop.log", LOG_TAIL),
        "collect_tail": _tail(paper_dir / "paper.log", 4),
    }


def forward_state(paper_dir: Path, bot_id: str) -> dict[str, Any] | None:
    try:
        data = json.loads(_read(paper_dir / f"{bot_id}.json"))
    except json.JSONDecodeError:
        return None
    if not isinstance(data, dict) or "pooled_summary" not in data:
        return None
    symbols = []
    for item in data.get("symbols", []):
        summary = item.get("summary") or {}
        symbols.append(
            {
                "symbol": item.get("symbol"),
                "status": _clip(str(item.get("status", ""))),
                "last_bar": item.get("last_bar"),
                "trades": summary.get("trades"),
                "net_pnl": summary.get("net_pnl"),
                "open": len(item.get("open_at_last_bar", [])),
            }
        )
    pooled = data["pooled_summary"]
    return {
        "as_of": data.get("as_of"),
        "forward_start": data.get("forward_start"),
        "forward_end": data.get("forward_end"),
        "trades": pooled.get("trades"),
        "net_pnl": pooled.get("net_pnl"),
        "profit_factor": pooled.get("profit_factor"),
        "symbols": symbols,
    }


def bots_state(root: Path, paper_dir: Path) -> list[dict[str, Any]]:
    bots = []
    for bot_id in BOT_IDS:
        config = _read(root / "config" / "bots" / f"{bot_id}.yaml")
        status = spec_status(root / "docs" / "strategies" / f"{bot_id}.md")
        score = SCORE.search(status.split("FAILED", 1)[1]) if "FAILED" in status else None
        bots.append(
            {
                "id": bot_id,
                "name": _yaml_value(config, "name") or bot_id,
                "enabled": (_yaml_value(config, "enabled") or "false").lower() == "true",
                "verdict": spec_verdict(status),
                "score": score.group(1) if score else None,
                "spec_status": _clip(status, 360),
                "forward": forward_state(paper_dir, bot_id) if bot_id in FORWARD_BOTS else None,
            }
        )
    return bots


def _parse_time(value: str) -> datetime | None:
    try:
        parsed = datetime.fromisoformat(value)
    except ValueError:
        return None
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=UTC)


def data_state(now: datetime, db_path: Path) -> dict[str, Any]:
    if not db_path.exists():
        return {"available": False, "rows": []}
    try:
        con = sqlite3.connect(f"file:{db_path.as_posix()}?mode=ro", uri=True, timeout=2)
        try:
            found = con.execute(
                "SELECT symbol, timeframe, COUNT(*), MAX(open_time) FROM market_candles "
                "GROUP BY symbol, timeframe ORDER BY symbol, timeframe"
            ).fetchall()
        finally:
            con.close()
    except sqlite3.Error:
        return {"available": False, "rows": []}
    rows = []
    for symbol, timeframe, bars, last_text in found:
        last = _parse_time(str(last_text))
        hours = TRACKED_INTERVALS.get(timeframe) or STATIC_INTERVALS.get(timeframe)
        age = (now - last).total_seconds() / 3600 if last else None
        tracked = timeframe in TRACKED_INTERVALS
        fresh = bool(tracked and hours and age is not None and age <= 2 * hours + 0.5)
        rows.append(
            {
                "symbol": symbol,
                "timeframe": timeframe,
                "bars": bars,
                "last_bar": last.isoformat() if last else None,
                "age_hours": round(age, 1) if age is not None else None,
                "tracked": tracked,
                "fresh": fresh,
            }
        )
    return {"available": True, "rows": rows}


def sprint_state(text: str) -> list[dict[str, str]]:
    sprints: list[dict[str, str]] = []
    in_status = False
    for line in text.splitlines():
        if line.startswith("## "):
            in_status = line.strip() == "## Sprint status"
            continue
        if not (in_status and SPRINT_ROW.match(line)):
            continue
        cells = [cell.strip() for cell in line.strip().strip("|").split("|")]
        if len(cells) < 3:
            continue
        status = _plain(cells[2])
        if "Not started" in status:
            state = "todo"
        elif re.match(r"(Done|Built|Adapter and end-to-end)", status):
            state = "done"
        else:
            state = "wip"
        sprints.append(
            {"n": cells[0], "name": cells[1], "state": state, "status": _clip(status, 300)}
        )
    return sprints


def window_state(bots: list[dict[str, Any]], now: datetime) -> dict[str, Any] | None:
    for bot in bots:
        forward = bot["forward"]
        if forward and forward.get("forward_start") and forward.get("forward_end"):
            start = datetime.strptime(forward["forward_start"], "%Y-%m-%d %H:%M").replace(
                tzinfo=UTC
            )
            end = datetime.strptime(forward["forward_end"], "%Y-%m-%d %H:%M").replace(tzinfo=UTC)
            total = (end - start).total_seconds()
            done = min(max((now - start).total_seconds(), 0.0), total)
            return {
                "start": forward["forward_start"],
                "end": forward["forward_end"],
                "days_left": (end.date() - now.date()).days,
                "progress_pct": round(100 * done / total, 1) if total else 0.0,
                "started": now >= start,
            }
    return None


def latest_report(reports_dir: Path) -> dict[str, str] | None:
    files = sorted(reports_dir.glob("*.md")) if reports_dir.exists() else []
    if not files:
        return None
    return {"name": files[-1].name, "text": _read(files[-1])[:MAX_REPORT_CHARS]}


OPS_STALE_AFTER = timedelta(minutes=10)  # the guard checks every minute


def ops_state(root: Path, now: datetime) -> dict[str, Any]:
    """Heartbeat of scripts/ops_guard.py; 'missing' or 'stale' when the guard is not running."""
    try:
        data = json.loads(_read(root / "data" / "ops" / "ops_status.json"))
        checked = datetime.strptime(data["checked_at"], "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=UTC)
    except (ValueError, KeyError, TypeError):
        return {"state": "missing", "problems": [], "backup": None, "disk": None}
    age_min = int((now - checked).total_seconds() // 60)
    state = "stale" if now - checked > OPS_STALE_AFTER else ("ok" if data.get("ok") else "problem")
    backup = data.get("backup")
    disk = data.get("disk")
    return {
        "state": state,
        "age_minutes": age_min,
        "problems": [_clip(str(p)) for p in data.get("problems", [])][:6],
        "backup": backup.get("state") if isinstance(backup, dict) else None,
        "disk": disk if isinstance(disk, dict) else None,
    }


RUN_STALE_AFTER = timedelta(minutes=5)  # the run writes its status every tick (15 s)


def week_run_state(root: Path, now: datetime) -> dict[str, Any]:
    """Status of the owner-authorised one-week VST run (data/vstrun/status.json), read only."""
    try:
        data = json.loads(_read(root / "data" / "vstrun" / "status.json"))
        written = datetime.fromtimestamp(int(data["written_at_ms"]) / 1000, UTC)
    except (ValueError, KeyError, TypeError):
        return {"state": "missing"}
    final = str(data.get("status")) in ("HALTED", "COMPLETED")
    stale = not final and now - written > RUN_STALE_AFTER
    positions = data.get("positions") if isinstance(data.get("positions"), list) else []
    ends_ms = data.get("ends_ms")
    started_ms = data.get("started_ms")
    marks = data.get("marks") if isinstance(data.get("marks"), dict) else {}
    blocks = data.get("blocks") if isinstance(data.get("blocks"), dict) else {}
    return {
        "state": "stale" if stale else str(data.get("status", "unknown")),
        "halt_reason": _clip(str(data.get("halt_reason", ""))),
        "age_minutes": int((now - written).total_seconds() // 60),
        "equity": data.get("equity"),
        "initial_equity": data.get("initial_equity"),
        "pnl_pct": data.get("pnl_pct"),
        "hours_left": None
        if not isinstance(ends_ms, int)
        else max(0, int((ends_ms - now.timestamp() * 1000) // 3_600_000)),
        "hours_run": None
        if not isinstance(started_ms, int)
        else max(0, int((now.timestamp() * 1000 - started_ms) // 3_600_000)),
        "kill_switch": bool(data.get("kill_switch")),
        "exchange_state_known": bool(data.get("exchange_state_known", True)),
        "marks": {str(k): str(v) for k, v in list(marks.items())[:8]},
        "blocks": [_clip(f"{k}: {v}") for k, v in list(blocks.items())[:8]],
        "positions": [
            f"{p.get('bot')} {p.get('symbol')} {p.get('side')} {p.get('quantity')}"
            for p in positions[:10]
            if isinstance(p, dict)
        ],
        "paused": [_clip(f"{k}: {v}") for k, v in dict(data.get("paused") or {}).items()][:5],
        "recent": [_clip(str(line)) for line in list(data.get("recent") or [])[-12:]],
    }


def collect_status(root: Path, now: datetime) -> dict[str, Any]:
    paper_dir = root / "data" / "paper"
    plan_text = _read(root / "docs" / "BUILD_PLAN.md")
    bots = bots_state(root, paper_dir)
    enabled = [b["id"] for b in bots if b["enabled"]]
    return {
        "generated_at": now.isoformat(),
        "mode": "PAPER ONLY - this page never sends an order",
        "runner": runner_state(now, paper_dir),
        "ops": ops_state(root, now),
        "week_run": week_run_state(root, now),
        "window": window_state(bots, now),
        "bots": bots,
        "data": data_state(now, root / "data" / "market.db"),
        "plan": {
            "sprints": sprint_state(plan_text),
            "open_items": [_clip(item, 300) for item in daily_report.open_items(plan_text)],
        },
        "safety": {"bots_enabled": enabled, "all_disabled": not enabled},
        "report": latest_report(root / "docs" / "reports"),
    }


def make_handler(root: Path) -> type[BaseHTTPRequestHandler]:
    page = root / "dashboard" / "index.html"

    class Handler(BaseHTTPRequestHandler):
        server_version = "paper-dashboard"

        def _send(self, status: HTTPStatus, body: bytes, content_type: str) -> None:
            self.send_response(status)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.end_headers()
            self.wfile.write(body)

        def _host_allowed(self) -> bool:
            host = (self.headers.get("Host") or "").split(":")[0].lower()
            return host in {"127.0.0.1", "localhost"}

        def do_GET(self) -> None:
            if not self._host_allowed():
                self._send(HTTPStatus.FORBIDDEN, b"forbidden", "text/plain; charset=utf-8")
                return
            path = self.path.split("?", 1)[0]
            if path in ("/", "/index.html"):
                body = page.read_bytes() if page.exists() else b"dashboard/index.html missing"
                self._send(HTTPStatus.OK, body, "text/html; charset=utf-8")
            elif path == "/api/status":
                payload = json.dumps(collect_status(root, datetime.now(UTC)), default=str)
                self._send(HTTPStatus.OK, payload.encode("utf-8"), "application/json")
            else:
                self._send(HTTPStatus.NOT_FOUND, b"not found", "text/plain; charset=utf-8")

        def _method_not_allowed(self) -> None:
            self._send(HTTPStatus.METHOD_NOT_ALLOWED, b"read-only", "text/plain; charset=utf-8")

        do_POST = do_PUT = do_DELETE = do_PATCH = _method_not_allowed

        def log_message(self, format: str, *args: object) -> None:  # noqa: A002
            return

    return Handler


def make_server(root: Path, port: int) -> ThreadingHTTPServer:
    return ThreadingHTTPServer((HOST, port), make_handler(root))


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Local read-only dashboard.")
    parser.add_argument("--port", type=int, default=DEFAULT_PORT)
    args = parser.parse_args(argv)
    server = make_server(ROOT, args.port)
    print(f"dashboard on http://{HOST}:{args.port} (read-only, Ctrl+C to stop)", flush=True)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
