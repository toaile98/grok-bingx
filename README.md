# Grok BingX Hedge Fund (demo / paper only)

Five independent strategy bots sharing **one BingX VST (demo) account**, with five internal
Virtual Accounts. See `docs/project-plan-v2.0.md` for the specification and
`docs/BUILD_PLAN.md` for the implementation plan and current status.

**Live trading is prohibited by design**: no production endpoint, no live adapter, no
withdrawal or transfer methods.

## Quick start (WSL Ubuntu, recommended)

Development and tests run in WSL (Ubuntu 24.04, Python 3.12) to match CI. See
`docs/BUILD_PLAN.md` for the reasoning.

```bash
python3 -m venv ~/.venvs/grok-bingx-hedge-fund
~/.venvs/grok-bingx-hedge-fund/bin/pip install -e ".[dev]"
cp .env.example .env              # leave API keys empty during Sprint 1

V=~/.venvs/grok-bingx-hedge-fund/bin
$V/ruff check . && $V/ruff format --check .
$V/mypy
$V/pytest -q
$V/python -m hedge_fund.main
```

## Layout

- `src/hedge_fund/` application package (config, exchange guard, database, monitoring, ...)
- `config/` YAML configuration (system, risk, exchange, bots)
- `docs/` specification, build plan and design docs
- `tests/` unit, safety, integration (and later portfolio, risk, execution) tests
- `migrations/` Alembic migrations

## Status

Paper/demo only (VST virtual money; no real funds, ever). Sprints 1 to 7, 9 and 10 are built. All
five bots exist. On 2026-12-03 the owner approved a one-week run of all five on VST (decision D-M9,
`config/vst_run.yaml`, `scripts/vst_week_run.py`); that is why the bots are enabled. The status is in `docs/BUILD_PLAN.md`, the daily report in `docs/reports/`,
decisions and incidents in `docs/manager/`, and `scripts/dashboard.py` shows it on localhost.
