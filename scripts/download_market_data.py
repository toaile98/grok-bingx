"""Download public VST klines into the local SQLite database and print a health report.

Examples (from the repo root, WSL venv):
    python scripts/download_market_data.py --symbol BTC-USDT --interval 1h --days 30
    python scripts/download_market_data.py --symbol ETH-USDT --interval 4h

Read-only: uses public market-data endpoints only. Needs no API key.
"""

from __future__ import annotations

import argparse
import os
import subprocess
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from hedge_fund.database.connection import create_db_engine, create_session_factory  # noqa: E402
from hedge_fund.exchange.bingx_rest import BingXVSTClient  # noqa: E402
from hedge_fund.market_data.collector import collect  # noqa: E402
from hedge_fund.market_data.repository import CandleRepository  # noqa: E402
from hedge_fund.market_data.timeframes import TIMEFRAME_MS  # noqa: E402


def _migrate(database_url: str) -> None:
    env = {**os.environ, "DATABASE_URL": database_url}
    subprocess.run(  # noqa: S603
        [sys.executable, "-m", "alembic", "upgrade", "head"], cwd=ROOT, env=env, check=True
    )


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Download VST klines (read-only).")
    parser.add_argument("--symbol", required=True)
    parser.add_argument("--interval", required=True, choices=sorted(TIMEFRAME_MS))
    parser.add_argument(
        "--days", type=float, default=None, help="history window; omit for latest only"
    )
    parser.add_argument("--db", default="data/market.db")
    args = parser.parse_args(argv)

    db_path = (ROOT / args.db).resolve()
    db_path.parent.mkdir(parents=True, exist_ok=True)
    database_url = f"sqlite:///{db_path.as_posix()}"
    _migrate(database_url)

    engine = create_db_engine(database_url)
    repo = CandleRepository(create_session_factory(engine))
    now_ms = int(time.time() * 1000)
    start_ms = end_ms = None
    if args.days is not None:
        step = TIMEFRAME_MS[args.interval]
        end_ms = now_ms - (now_ms % step)  # align to the last bar boundary
        start_ms = end_ms - int(args.days * 24 * 3600 * 1000)

    with BingXVSTClient() as client:
        report = collect(client, repo, args.symbol, args.interval, now_ms, start_ms, end_ms)
    engine.dispose()

    print(f"symbol={report.symbol} interval={report.interval}")
    print(
        f"fetched={report.fetched} in_progress_dropped={report.in_progress_dropped} "
        f"accepted={report.accepted} written={report.written}"
    )
    print(f"rejected={len(report.rejected)} gaps={len(report.gaps)}")
    for r in report.rejected[:10]:
        print(f"  rejected open_time_ms={r.open_time_ms}: {r.reason}")
    for g in report.gaps[:10]:
        print(f"  gap after={g.after_open_ms} before={g.before_open_ms} missing={g.missing_bars}")
    print(f"freshness ok={report.freshness.ok} reason={report.freshness.reason}")
    return 0 if report.freshness.ok and not report.rejected else 1


if __name__ == "__main__":
    raise SystemExit(main())
