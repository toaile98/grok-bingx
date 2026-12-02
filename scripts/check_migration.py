"""Apply Alembic migrations to a throwaway SQLite DB and list the created tables."""

from __future__ import annotations

import os
import sqlite3
import subprocess
import sys
import tempfile
from pathlib import Path


def main() -> int:
    with tempfile.TemporaryDirectory() as tmp:
        db = Path(tmp) / "check.db"
        env = {**os.environ, "DATABASE_URL": f"sqlite:///{db.as_posix()}"}
        subprocess.run([sys.executable, "-m", "alembic", "upgrade", "head"], check=True, env=env)  # noqa: S603
        conn = sqlite3.connect(db)
        try:
            tables = sorted(
                r[0] for r in conn.execute("select name from sqlite_master where type='table'")
            )
        finally:
            conn.close()
    print(tables)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
