"""CLI entry point. Sprint 1: validates config/environment and reports status only."""

from __future__ import annotations

import argparse
import logging
import sys

from hedge_fund.bootstrap import bootstrap

log = logging.getLogger("hedge_fund")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="hedge-fund", description="Demo/paper only.")
    parser.add_argument("--config-dir", default="config")
    args = parser.parse_args(argv)

    try:
        ctx = bootstrap(args.config_dir)
    except Exception as exc:  # fail closed: any startup problem blocks everything
        print(f"STARTUP BLOCKED: {exc}", file=sys.stderr)
        return 1

    log.info(
        "startup ok: mode=%s bots=%s (no orders are submitted in this build)",
        ctx.config.system.execution.mode,
        ",".join(ctx.config.system.bots),
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
