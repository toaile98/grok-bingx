"""Daily report of the forward paper test and the build plan. FILES ONLY: nothing is sent anywhere.

Reads data/paper/<bot>.json, data/paper/paper.log, data/paper/loop.log and docs/BUILD_PLAN.md,
then writes docs/reports/<UTC date>.md. It imports no network, exchange or messaging module
(enforced by tests/safety/test_daily_report_no_send.py) and never opens the credentials file.

Usage (WSL venv, repo root):
    python scripts/daily_report.py
    python scripts/daily_report.py --paper data/paper --build-plan docs/BUILD_PLAN.md \
        --out docs/reports
"""

from __future__ import annotations

import argparse
import json
import re
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
BOTS = ("trend_rider", "dip_buyer", "squeeze_breaker")
STALE_AFTER = timedelta(hours=3)
LOG_TIME = re.compile(r"^(\d{4}-\d{2}-\d{2} \d{2}:\d{2}) UTC")
SPRINT_ROW = re.compile(r"^\|\s*(\d+)\s*\|")
OPEN_ITEM = re.compile(r"^\s*-\s*\[ \]\s*(.+)$")
MAX_ROW_CHARS = 240


def parse_log_time(line: str) -> datetime | None:
    match = LOG_TIME.match(line)
    if match is None:
        return None
    return datetime.strptime(match.group(1), "%Y-%m-%d %H:%M").replace(tzinfo=UTC)


def last_run_time(paper_log: list[str]) -> datetime | None:
    times = [t for t in (parse_log_time(line) for line in paper_log) if t is not None]
    return times[-1] if times else None


def run_health(now: datetime, paper_log: list[str], loop_log: list[str]) -> list[str]:
    lines: list[str] = []
    last = last_run_time(paper_log)
    if last is None:
        lines.append("Chưa có lần chạy nào trong paper.log.")
    elif now - last > STALE_AFTER:
        lines.append(
            f"CẢNH BÁO: lần chạy cuối {last:%Y-%m-%d %H:%M} UTC, quá {STALE_AFTER} "
            "(tiến trình có thể đã dừng)."
        )
    else:
        lines.append(f"Lần chạy cuối: {last:%Y-%m-%d %H:%M} UTC.")
    failed = [line for line in loop_log if "run failed" in line]
    lines.append(f"Số lần chạy lỗi trong loop.log: {len(failed)}")
    if failed:
        lines.append(f"Lỗi gần nhất: {failed[-1]}")
    return lines


def bot_section(bot_id: str, data: dict[str, Any]) -> list[str]:
    pooled = data["pooled_summary"]
    pf = pooled["profit_factor"]
    lines = [
        f"### {bot_id}",
        f"- Cửa sổ: {data['forward_start']} đến {data['forward_end']} (UTC); "
        f"cập nhật lúc {data['as_of']}",
        f"- Lệnh đã đóng: {pooled['trades']}; PnL ròng: {pooled['net_pnl']} VUSDT; "
        f"PF: {pf if pf is not None else 'chưa có'}",
    ]
    for symbol in data["symbols"]:
        note = ""
        open_positions = symbol.get("open_at_last_bar", [])
        if open_positions:
            note = f"; đang mở: {len(open_positions)}"
        lines.append(f"- {symbol['symbol']}: {symbol['status']}{note}")
    return lines


def sprint_rows(build_plan: str) -> list[str]:
    rows: list[str] = []
    in_status = False
    for line in build_plan.splitlines():
        if line.startswith("## "):
            in_status = line.strip() == "## Sprint status"
            continue
        if in_status and SPRINT_ROW.match(line):
            cells = [cell.strip() for cell in line.strip().strip("|").split("|")]
            if len(cells) < 3:
                continue
            status = cells[2]
            if len(status) > MAX_ROW_CHARS:
                status = status[:MAX_ROW_CHARS] + "..."
            rows.append(f"Sprint {cells[0]} ({cells[1]}): {status}")
    return rows


def open_items(build_plan: str) -> list[str]:
    return [m.group(1) for line in build_plan.splitlines() if (m := OPEN_ITEM.match(line))]


def build_report(
    now: datetime,
    bots: dict[str, dict[str, Any]],
    paper_log: list[str],
    loop_log: list[str],
    build_plan: str,
) -> str:
    lines = [
        f"# Báo cáo hằng ngày {now:%Y-%m-%d} (UTC)",
        "",
        f"Tạo lúc {now:%Y-%m-%d %H:%M} UTC. Chỉ đọc file local; không gửi đi đâu.",
        "",
        "## Tiến trình forward",
        "",
    ]
    lines += [f"- {line}" for line in run_health(now, paper_log, loop_log)]
    if bots:
        end = datetime.strptime(next(iter(bots.values()))["forward_end"], "%Y-%m-%d %H:%M")
        days_left = (end.date() - now.date()).days
        lines.append(f"- Còn {days_left} ngày đến hết cửa sổ forward (theo ngày UTC).")
    lines += ["", "## Kết quả forward (paper; chưa có quyết định nào)", ""]
    for bot_id in BOTS:
        if bot_id in bots:
            lines += bot_section(bot_id, bots[bot_id])
        else:
            lines += [f"### {bot_id}", "- Không có dữ liệu (file chưa được tạo)."]
        lines.append("")
    lines += ["## Tiến độ (docs/BUILD_PLAN.md)", ""]
    lines += [f"- {row}" for row in sprint_rows(build_plan)] or ["- Không đọc được bảng sprint."]
    lines += ["", "## Việc còn mở", ""]
    items = open_items(build_plan)
    lines += [f"- {item}" for item in items] or ["- Không có."]
    return "\n".join(lines) + "\n"


def read_lines(path: Path) -> list[str]:
    return path.read_text(encoding="utf-8").splitlines() if path.exists() else []


def load_bots(paper_dir: Path) -> dict[str, dict[str, Any]]:
    bots: dict[str, dict[str, Any]] = {}
    for bot_id in BOTS:
        path = paper_dir / f"{bot_id}.json"
        if path.exists():
            bots[bot_id] = json.loads(path.read_text(encoding="utf-8"))
    return bots


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Daily report (files only, nothing is sent).")
    parser.add_argument("--paper", default="data/paper")
    parser.add_argument("--build-plan", default="docs/BUILD_PLAN.md")
    parser.add_argument("--out", default="docs/reports")
    args = parser.parse_args(argv)

    now = datetime.now(UTC).replace(second=0, microsecond=0)
    paper_dir = (ROOT / args.paper).resolve()
    plan_path = (ROOT / args.build_plan).resolve()
    build_plan = plan_path.read_text(encoding="utf-8") if plan_path.exists() else ""
    text = build_report(
        now,
        load_bots(paper_dir),
        read_lines(paper_dir / "paper.log"),
        read_lines(paper_dir / "loop.log"),
        build_plan,
    )
    out_path = (ROOT / args.out).resolve() / f"{now:%Y-%m-%d}.md"
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(text, encoding="utf-8")
    print(out_path)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
