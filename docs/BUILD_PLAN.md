# Build Plan

Source of truth for the design: `docs/project-plan-v2.0.md`. This file tracks **how and in what
order we build it**, and what is done.

Principles (from the spec): demo/paper only, one small sprint at a time, no live paths ever,
tests before trust, one strategy end-to-end before the other four.

## Locked decisions (v2.1 changes to the v2.0 spec)

| Topic | Decision |
|---|---|
| Virtual capital | = USDT-M Futures balance of the VST account, read once at init then frozen; split 20% per bot. Paper/backtest fallback: `paper_initial_equity: 10000`. |
| Risk budget | `risk_per_trade` default 1% of Virtual Account equity; configurable, ceiling 5%. |
| Max loss | 200% of the risk budget (`max_loss_multiple: 2.0`); realized loss above it = risk event + bot pause. |
| Leverage | Derived from sizing (`notional / bot equity`), capped by `max_leverage: 10`. Never chosen by a strategy. |
| Portfolio caps | Multiples of portfolio equity: gross 5.0, net 3.0, per-symbol 2.0 (test values). |
| Platform | Windows 10/11 + PowerShell + VS Code/Cursor, Python 3.12. |

## Open decisions (must be closed before the sprint that needs them)

| Decision | Needed by | Notes |
|---|---|---|
| One-way vs Hedge position mode | Sprint 2 | Affects SL/TP, reduce-only and netting. Verify on VST. |
| Per-bot stop-loss mechanism (virtual stops vs exchange stops) | Sprint 2 / 6 | One exchange position per symbol cannot hold separate per-bot stops. |
| Fill allocation + internal netting price/fee/funding rules | Sprint 6 | Write `docs/account_model.md` first. |
| Kill-switch default policy for existing positions | Sprint 10 | Proposal: block entries, keep positions + protective stops, manual review. |
| Funding Hunter: perp-only (directional) vs delta-neutral | Sprint 8 | Perp-only is not true funding arbitrage. |
| Symbol universe + eligible-asset rules | Sprint 3 | Needed for Rotator and survivorship-bias control. |

## Sprint status

| # | Sprint | Status |
|---|---|---|
| 1 | Foundation | **Implemented, see checklist below** |
| 2 | BingX API research (read-only docs + VST verification) | Not started |
| 3 | Market data | Not started |
| 4 | Backtesting engine | Not started |
| 5 | Trend Rider | Not started |
| 6 | Portfolio + Risk | Not started |
| 7 | Order Manager | Not started |
| 8 | Remaining strategies (one at a time) | Not started |
| 9 | VST integration | Not started |
| 10 | Monitoring / recovery / kill switch | Not started |
| 11 | Demo stability run | Not started |

## Sprint 1 - Foundation

Exit criteria: config, DB, logging, types, CI, demo guard. No API keys, no orders.

- [x] Repository, venv, package layout (`src/hedge_fund/...`)
- [x] Typed, strict config models + loader (unknown keys rejected, live flag impossible)
- [x] Risk config invariants (1% default, 5% ceiling, 200% max loss, net <= gross)
- [x] SQLite schema (15 tables), Decimal-safe and UTC-only column types, Alembic migration `0001`
- [x] Structured JSON logging with secret redaction
- [x] Fixed VST host allowlist + transport-level guard + safety tests (suffix/userinfo/port/
      redirect tricks)
- [x] Static safety tests: no production host, no live mode, no withdraw/transfer methods
- [x] Bootstrap/CLI that fails closed (`python -m hedge_fund.main`)
- [x] GitHub Actions CI definition (ruff, mypy, pytest+coverage, pip-audit, build)
- [x] ruff check/format, mypy `--strict`, pytest (60 tests) all green in WSL Ubuntu 24.04
- [ ] First commit and remote/CI run

## Sprint 2 - BingX API research (next)

Deliverable: `docs/api_verification.md` with date, doc URL, endpoint, VST support, permission,
rate limit, sanitized request/response, result.

1. Create a BingX **VST** API key: read-only first, IP-restricted if supported.
2. Verify read-only: server time + signing, contract metadata (min qty/notional, step, tick),
   ticker/klines, funding rate, open interest, Futures balance, **position mode**, positions,
   open orders.
3. Verify (still no real orders): test-order endpoint behavior, TP/SL attachment semantics,
   reduce-only/close semantics for the chosen position mode, rate limits and error codes.
4. Close the open decisions: position mode and per-bot stop mechanism.
5. Add the sanitized samples as fixtures for adapter tests.

## Sprint 3 and 4 outline

- Sprint 3: `market_data` collector/normalizer/repository, candle validation (gaps, staleness),
  freshness check, funding-rate and OI history, `scripts/download_market_data.py`.
- Sprint 4: backtest engine with fees, slippage, funding, precision, no look-ahead; metrics
  (net PnL, PF, expectancy, Sharpe/Sortino, max DD); walk-forward; benchmark strategies.

## Working rules

1. One sprint / one module at a time; inspect before editing; review diffs.
2. `ruff check . && ruff format --check . && pytest` before every commit; mypy in CI.
3. Never commit `.env`; never paste secrets into prompts; CI has no exchange credentials.
4. Do not change risk limits or the environment guard without explicit human review.
5. Every strategy needs a reviewed spec in `docs/strategies/` before code.

## Development environment: WSL (Ubuntu 24.04)

Run the toolchain in WSL, not native Windows. Windows App Control blocks compiled
extensions (SQLAlchemy/mypy `.pyd` files) and the default Windows temp folder, so native
Windows cannot run the full check suite. Ubuntu matches the CI runner (`ubuntu-latest`).

- Source stays on Windows at `C:\Users\ToaiLe\Projects\grok-bingx-hedge-fund`, which Cursor
  edits directly. WSL accesses it at `/mnt/c/Users/ToaiLe/Projects/grok-bingx-hedge-fund`.
- The venv lives **outside** the project at `~/.venvs/grok-bingx-hedge-fund` (a Windows
  `.venv` is platform-specific and must not be shared with WSL).
- Setup (once): `python3 -m venv ~/.venvs/grok-bingx-hedge-fund`, then
  `~/.venvs/grok-bingx-hedge-fund/bin/pip install -e ".[dev]"`.
- Checks: `ruff check .`, `ruff format --check .`, `mypy`, `pytest -q`, and
  `python -m hedge_fund.main`, all run with the venv's `bin/` binaries.
- Do not commit `.venv` or `.pytest_tmp`; both are gitignored.
