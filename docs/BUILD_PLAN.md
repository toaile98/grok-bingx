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
| Leverage | Derived from sizing (`notional / bot equity`), capped by `max_leverage: 2` (tightened from 10 on 2026-12-03, decision D-M6; risk per trade now 0.5% default, 1% ceiling, 2% hard guard, pinned by `tests/safety/test_risk_config_ratchet.py`). The frozen strategy specs and backtest results were written at 1% / 10x and stay as they are; they describe those settings, not the live ones. Never chosen by a strategy. |
| Portfolio caps | Multiples of portfolio equity: gross 5.0, net 3.0, per-symbol 2.0 (test values). |
| Platform | Windows 10/11 + PowerShell + VS Code/Cursor, Python 3.12. |

## Open decisions (must be closed before the sprint that needs them)

| Decision | Needed by | Notes |
|---|---|---|
| One-way vs Hedge position mode | Sprint 2 | Affects SL/TP, reduce-only and netting. Verify on VST. |
| ~~Per-bot stop-loss mechanism~~ **Decided (D-3)**: virtual stops per bot + exchange stop on the net position | **Specified in Sprint 6** (`docs/account_model.md` section 4) | Exchange stop = widest same-side virtual stop; one-step stop replace (`cancelReplace` on VST); a triggered exchange stop flattens and pauses every bot in that symbol. |
| ~~Fill allocation + internal netting price/fee/funding rules~~ | **Specified in Sprint 6** (`docs/account_model.md` section 3) | Internal crosses fill at reference price with adverse slippage and taker fee; external fills split proportionally; residual tracked. Operator review of these rules still welcome. |
| Kill-switch default policy for existing positions | **Built as proposed (Sprint 10), awaiting your review** | `HOLD_AND_PROTECT`: block entries, keep positions + protective stops, exits allowed, manual review to resume. Automatic flattening is not built. |
| Funding Hunter: perp-only (directional) vs delta-neutral | Sprint 8 | Perp-only is not true funding arbitrage. |
| Symbol universe + eligible-asset rules | Sprint 3 | Needed for Rotator and survivorship-bias control. |

## Sprint status

| # | Sprint | Status |
|---|---|---|
| 1 | Foundation | **Implemented, see checklist below** |
| 2 | BingX API research (read-only docs + VST verification) | **Done**: public and signed read-only endpoints verified live on VST; test-order semantics verified; D-1 to D-5 decided |
| 3 | Market data | **Done** (validation, storage, freshness, CLI; backed by live VST data) |
| 4 | Backtesting engine | **Done** |
| 5 | Trend Rider | **Implemented; v0.1.0 FAILED pre-registered acceptance (4/8)**; runs unchanged only in the owner-approved one-week VST run (Sprint 11, D-M9); see below |
| 6 | Portfolio + Risk | **Done** (design `docs/account_model.md`; ledger, netting, exchange-stop rule, Risk Engine, kill switch state) |
| 7 | Order Manager | **Done against a simulated exchange** (`docs/order_manager.md`); nothing here can reach an exchange; the VST adapter is Sprint 9 |
| 8 | Remaining strategies (one at a time) | **Dip Buyer v0.1.0 evaluated once: FAILED 2/9** (`docs/strategies/dip_buyer_results.md`). **Squeeze Breaker v0.1.0 approved as written and evaluated once: FAILED 2/9** (`docs/strategies/squeeze_breaker_results.md`). All three bots with logic (Trend Rider, Dip Buyer, Squeeze Breaker) failed acceptance; they run unchanged in the owner-approved one-week VST run (Sprint 11, D-M9) and nowhere else. **Forward paper test registered** (`docs/strategies/forward_paper.md`, window 2026-12-03 to 2027-06-03, no orders): `scripts/paper_forward.py --loop` runs hourly; results go to `docs/strategies/forward_paper_results.md` at window end. Funding Hunter and Rotator v0.1.0 are now implemented as written in their specs (owner decision of 2026-12-03, D-M9); they are unvalidated (no backtest, B2 data gap open), and Rotator cannot enter with the two-symbol universe. Funding coverage question answered in `docs/evidence/funding_history_probe.md`: VST's own funding history is incomplete and shrinks over time (BTC 97% to 62% within 25 minutes); not a client bug. Funding Hunter B2 stays open |
| 9 | VST integration | **Adapter, end-to-end Order Manager run and stop-fill report verified on VST** (`docs/vst_integration.md`); a fired stop is reported as a filled order, possibly one read late |
| 10 | Monitoring / recovery / kill switch | **Built, tested offline and checked on VST** (`docs/operations.md`, `scripts/vst_ops_check.py`); no main loop yet; Telegram not tried. **Ops guard** (`scripts/ops_guard.py`, `docs/operations.md` section 9): keeps the paper runner and dashboard alive, daily DB backup, disk check, heartbeat on the dashboard; start-on-logon is a Windows scheduled task the owner approves |
| 10b | Signal path (Manager roadmap T1) | **Built on the simulator only** (`src/hedge_fund/signals/`): Signal, Signal Validator, pipeline Risk Engine to Order Manager, `BotRunner` that feeds closed bars to an existing strategy. Deterministic `signal_id` is the idempotency key and every outcome is audited in `system_events`; handled ids are reloaded on restart. Reaches no exchange (static safety test `tests/safety/test_signal_path_imports.py`). Wired into the one-week VST run (Sprint 11) |
| 11 | One-week VST run (owner-approved, D-M9) | **Built and tested on the simulator; starts after the pre-flight**: `src/hedge_fund/vstrun/`, `scripts/vst_week_run.py`, `config/vst_run.yaml`, `docs/operations.md` section 10. All five bots enabled by the owner for this run only. Evaluation after 7 days |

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
- [x] First commit; remote is GitHub (`toaile98/grok-bingx`, branch `initial-import`)
- [ ] First CI run: the remote has only the branch `initial-import` (no `main` yet), and the
      workflow ran only for pull requests and pushes to `main`. It now also runs on pushes to
      `initial-import` and by hand (Actions tab, "Run workflow"). Result to be read by the owner
      or the next Manager run; failures there are real findings, not noise

## Sprint 2 - BingX API research (done)

Deliverable: `docs/api_verification.md` (sources, endpoint matrix, error codes, open decisions).

Done:
- [x] Read the official BingX-API reference (api-ai-skills repo); docs site returned empty content
- [x] Live, read-only checks on the VST host: server time, contracts (1,263), klines, funding, ticker
- [x] Public read-only client `bingx_rest.py` (guarded transport, Decimal parsing, error envelope)
- [x] 5 real VST responses saved as fixtures; 67 tests pass; live test passes with
      `HEDGE_FUND_LIVE_VST_TESTS=1`
- [x] Found: VST host `.pro` fallback in docs (decision D-1), VST min notional = 2 USDT for all
      contracts (corrects earlier estimate)

Decided:
- [x] D-1: `.pro` fallback OFF; allowlist stays `open-api-vst.bingx.com` only
- [x] D-2: One-way position mode (`positionSide=BOTH`), queried at startup, never auto-switched

Signed read-only (key in local `.env`, never printed; `scripts/verify_vst_signed.py`, 2026-12-02):
- [x] Signing verified against the server: balance, positions, position mode return `code 0`
- [x] Wrong secret -> `100001`, missing key -> `100413` (both as expected)
- [x] Signed client `bingx_readonly_account.py`: GET-only, hardcoded 3-path allowlist, no write methods

Findings and decisions (2026-12-02):
- [x] **Open position on the VST account:** ETH-USDT LONG 5.318 closed manually by the operator. Re-check: 0 positions
- [x] **Position mode:** switched to One-way by the operator. Re-check: `dualSidePosition: false`
- [x] **VST balance was about 70,225**, not 10,000. Decided: D-4, read the balance at init and split 20% per bot.
      After the close the balance is 66,088.15 (drop of about 4,137 VST, consistent with the realized loss plus fees).
      Per-bot virtual capital at init would therefore be about 13,218

Completed 2026-12-02:
- [x] Open orders (`/v2/trade/openOrders`, signed GET): 0 open orders
- [x] `tradingRules` (`/v1/tradingRules`, timestamp, no signature): BTC-USDT `minSizeUsd` 2.0, matches contracts
- [x] Test-order endpoint (`/v2/trade/order/test`, signed POST): accepted; no order or position created (checked before and after)
- [x] D-5 on VST: min notional 2 USDT confirmed by `tradingRules`. Production values are not checked: the app never calls production by design

Still open:
- [x] D-3 decided: virtual stops per bot (app) plus an exchange stop on the aggregate net position only.
      Sprint 6 must define the exchange-stop update rule and the allocation of a triggered exchange stop to bot ledgers
- [ ] Test-order endpoint semantics on VST (no real order)

## Sprint 3 - Market data (done)

- [x] Interval and symbol whitelist (`timeframes.py`); unknown intervals and symbols rejected
- [x] Normalizer: boundary check, OHLC consistency, conflicting duplicates rejected, gaps reported
- [x] Freshness: stale and future-dated data are not fresh (`freshness.py`)
- [x] Idempotent upserts into `market_candles` (`repository.py`), chunked for SQLite limits
- [x] Collector: pages long ranges in 1,000-bar windows, drops the in-progress bar (`collector.py`)
- [x] CLI `scripts/download_market_data.py` (read-only, no API key)
- [x] Live downloads into `data/market.db` (gitignored):
      BTC-USDT 1h x 720 bars, 4h x 1,080 bars, 1d x 365 bars; zero gaps, zero rejects, all fresh

Not yet built (scoped out of Sprint 3):
- Funding-rate history persistence: the schema has no funding table. Adding it needs migration
  `0002`. The client already reads funding rates.
- Open-interest history and multi-symbol universe scanning (needed for Rotator, Sprint 8).

## Sprint 4 - Backtesting engine (done)

- [x] Engine (`backtesting/engine.py`): intent at bar i close, fill at bar i+1 open with adverse slippage;
      strategy sees only closed bars; stops on high/low with gap-through fills at open; warm-up bars never trade
- [x] Funding applied at bar open while held (longs pay positive rate); fees and funding in net PnL
- [x] Position sizing from risk budget (`risk/position_sizing.py`), shared with the future order path
- [x] Exchange precision: lot step rounded down, min quantity and min notional (2 USDT on VST) enforced
- [x] Metrics (`backtesting/metrics.py`): net PnL, profit factor, expectancy, win rate, max DD, Sharpe/Sortino as diagnostics only
- [x] Walk-forward (`backtesting/walk_forward.py`): contiguous out-of-sample folds, fresh strategy and capital per fold, buy-and-hold benchmark
- [x] Reference strategy `SmaCrossReference` (engine check only, not a bot, untuned)
- [x] CLI `scripts/run_backtest.py`; reports funding coverage and warns when VST funding history is incomplete
- [x] Tests: timing, look-ahead, stop and gap fills, fee/PnL reconciliation, funding signs, sizing, metrics, walk-forward
- [x] `ruff`, `mypy --strict`, pytest all green (123 passed, 1 live test skipped)

Findings from the first real run (BTC-USDT 1h, 720 bars, 4 folds):
- VST funding history is incomplete: 51 settlements in 30 days vs about 90 expected at 8h cadence.
  A 320h hole exists, and a 7-day window returns `data: null`. Funding cost in backtests is therefore
  understated for VST data. Fix or flag before any funding-sensitive conclusion (Funding Hunter, Sprint 8).
- Reference strategy: 17 trades, median fold net return -0.27%, 50% profitable folds. This is an engine
  check on fixed parameters, not evidence for any bot.
- Bugs fixed in this sprint: `walk_forward` read a `time_ms` attribute the REST model does not have
  (the script now converts `FundingRate` to `FundingEvent` at the boundary); VST `data: null` is now an empty list.

## Sprint 5 - Trend Rider (implemented, acceptance failed)

- [x] Spec `docs/strategies/trend_rider.md` v0.1.0, parameters and acceptance criteria A1-A8 committed BEFORE any backtest
- [x] Strategy `bots/trend_rider/strategy.py` (Donchian 55/20 breakout, SMA50/200 trend filter, 3 ATR stop, cooldown, time stop); closed bars only; spec-vs-code defaults test
- [x] `backtesting/acceptance.py` evaluates A1-A8 with pooled folds; `scripts/run_trend_rider_eval.py` has no strategy-parameter options by design
- [x] Single-shot evaluation: BTC-USDT and ETH-USDT 4h, 2.6 years, 6 folds each, 250 warm-up bars; report in `docs/strategies/trend_rider_results.md`
- [x] `ruff`, `mypy --strict`, pytest green

Result: **FAIL 4/8** (pass: A1 trades, A2 net>0, A5 drawdown, A8 funding stress; fail: A3 profit factor 1.01,
A4 42% profitable folds, A6 not robust to removing the best trade, A7 negative at 10 bps slippage).
No tuning was done after seeing the result. The honest reading: this configuration has no demonstrated edge
on this data. Options for the operator (not decided): keep v0.1.0 disabled and move on to Sprints 6-7 (the risk
and order layers do not depend on it); or write a v0.2.0 spec and evaluate it on data not used here.
Trend Rider must not be enabled on VST until some spec version passes.

## Sprint 6 - Portfolio + Risk (done)

- [x] `docs/account_model.md`: virtual accounts, netting, fill allocation, fee/funding rules, exchange stop rule, Risk Engine check order
- [x] `portfolio/ledger.py`: virtual accounts and positions, partial fills, pro-rata trade close, funding per bot, stops tighten-only, missing mark fails closed
- [x] `portfolio/netting.py`: cumulative proportional fill allocation (floor to lot step, remainder to largest, ties by id), internal crosses with adverse slippage, system residual, exchange stop target and replace plan, triggered-stop flatten, ledger-vs-exchange reconciliation check
- [x] `risk/state.py`: kill switch, bot pause, daily-loss halt (ends next UTC day), drawdown high-water marks, max-loss event, exchange-stop event, manual resume only (operator and reason required)
- [x] `risk/engine.py`: `evaluate_entry` (system state, stop, position limits, sizing, bot leverage, portfolio gross/net/symbol caps with quantity reduction) and reduce-only `evaluate_exit`; every decision lists all checks; any error rejects
- [x] Tests: 47 new (ledger, netting incl. full-fill invariant and cash reconciliation, risk engine incl. daily halt, kill switch, resume); suite 246 passed, ruff and mypy --strict clean

Not done, by design (see `account_model.md` section 6): exchange margin/available-balance pre-check (Sprint 7/9), funding buffer in
sizing cost, correlation limits, ledger persistence and restart reconstruction (Sprint 7).

Review points for the operator: (1) exposure caps use gross notional per symbol, so two bots holding opposite sides still count in full;
(2) a triggered exchange stop flattens every bot in that symbol, including bots on the opposite side; (3) exits are never blocked by the
kill switch or a pause.

## Sprint 7 - Order Manager (done, simulator only)

- [x] `docs/order_manager.md`: flow, states, increments, unknown outcomes, reconciliation, restart, what is unverified
- [x] `execution/states.py`: lifecycle from plan 7.1 with a single guarded transition function
- [x] `execution/gateway.py`: `ExchangeGateway` protocol (market orders only, no transfer/leverage/margin/position-mode methods)
- [x] `execution/simulator.py`: in-memory exchange with scripted faults (reject, lost order, executed-but-lost reply, partial fills, failed stop placement, stop firing while away)
- [x] Migration `0002` and models: `orders` extended, `order_requests`, `order_allocations`, `order_events` (audit trail)
- [x] `execution/store.py`: transactional persistence; the order row is committed before any network call; unique client order id
- [x] `execution/order_manager.py`: approval-gated `BotRequest`, netting, internal cross, one market order per symbol, increment-only fill allocation, no blind retry, query-based reconciliation, position reconciliation, stop-fired-while-away handling, exchange-stop sync with symbol blocks, cancel, restart recovery, ledger rebuild from allocations
- [x] `portfolio/netting.py`: `plan_netting`, `internal_allocations`, `allocate_increment` (monotone, capacity-bound)
- [x] 30 new tests (state machine, approval gating, netting, zero-net batch with stop replacement, reduce-only exit, rejection, lost vs executed-but-lost orders, query timeouts, partial fills and cancel, stop fired while away, position drift, stop placement failure, anomaly handling, recovery, rebuild equals live ledger); a deliberate mutation (re-applying cumulative fills) is caught by 3 tests
- [x] `ruff`, `mypy --strict`, pytest green (276 passed, 1 skipped)

Not done, by design: the BingX adapter (Sprint 9), kill-switch workflow and funding/stop-move persistence (Sprint 10).
Everything exchange-specific in `order_manager.md` section 9 was an assumption until Sprint 9 (see below for what changed).

## Sprint 9 - VST integration (adapter and end-to-end Order Manager run verified on VST)

- [x] `exchange/bingx_vst_trading.py`: narrow signed trading client (hardcoded method+path allowlist, MARKET and closePosition STOP_MARKET only, writes off by default)
- [x] `execution/bingx_gateway.py`: `ExchangeGateway` for VST; failures classified as rejected or unknown, reads never claim "not found" without the observed message
- [x] `scripts/verify_vst_orders.py` (needs `--i-approve-vst-demo-orders`): minimum-size BTC-USDT round trips with cleanup in `finally`; two approved runs, raw responses in `docs/evidence/`
- [x] Findings that changed the design (details in `docs/vst_integration.md`): one `closePosition` stop per position (so `replace_stop` is now `cancelReplace` plus read-back instead of place-then-cancel); a repeated client order id returns the original order; reduce-only larger than the position is clipped and reported FILLED (the manager treats it as an anomaly); lookup of an unknown id is `109421` "order not exist"; stops on the wrong side of the market are refused (110411)
- [x] Tests: contract suite run on both the simulator and the adapter, adapter-specific tests, replay of the recorded real responses, static safety tests (order path and replace path in one module, no dangerous endpoint names, no writes switched on inside the package); suite 365 passed, ruff and mypy --strict clean
- [x] `scripts/vst_e2e_demo.py` (needs `--i-approve-vst-demo-orders`): the real Order Manager, Risk Engine and ledger on VST with two tiny virtual bots; same steps run offline in `tests/execution/test_e2e_script.py`. Run 1 found that a `closePosition` stop does NOT resize with the position (half of a doubled position was unprotected); fixed (`ExchangeStop.quantity`, REPLACE on a wrong quantity); run 2 passed every check: orders FILLED, exchange = ledger = store = rebuilt ledger, stop resized after the position grew and after it shrank, flat at the end (`docs/evidence/e2e_run1_*.json`, `e2e_run2_after_fix.json`); suite 372 passed
- [x] How a fired stop is reported: one live stop-fill probe on 2026-12-03 (`scripts/vst_stop_fill_probe.py`, evidence `docs/evidence/stop_fill_probe.json`): the stop fired at 59312.7, the position went flat, and the fired row (status FILLED, executedQty, avgPrice, commission, updateTime) is what `pop_stop_fill` parses. The first read after the flat position was empty; the next one returned the fill. The Order Manager blocks once and books on the next reconcile (test in `tests/unit/test_order_manager.py`)
- [ ] Still open: reduce-only with no position, multi-part market fills, rate limits under load

Review point: the gateway's `NOT_FOUND` rule, the write allowlist and the unknown-versus-rejected table in `vst_integration.md` section 3 are
the safety-relevant decisions of this sprint.

## Sprint 10 - Monitoring, recovery, kill switch (built and tested offline)

- [x] Durable state (migration 0003): stop moves and funding payments saved between fills (`ledger_events`), risk state and risk events saved and restored, exchange stop id kept in the database (`PersistentStopIds`); `rebuild_ledger` replays all of it; `OrderManager.move_stop` / `apply_funding` are the only ways to change a stop or charge funding and block the symbol if the save fails
- [x] `execution/startup.py`: SAFE_STARTUP -> READY or BLOCKED (settle unsent orders, One-way mode, contract rules match, reconcile, no blocked symbol, data fresh); a failed check keeps entries refused; a restored kill switch or pause is reported, never cleared
- [x] `execution/kill_switch.py`: block entries, cancel working orders, verify and restore stops, reconcile, alert, manual resume only after a clean reconciliation; policy `HOLD_AND_PROTECT`
- [x] `monitoring/health.py` and `monitoring/alerts.py`: health snapshot, equity snapshots, edge-triggered de-duplicated alerts, Telegram sink (one hardcoded host, no URL or token in errors), failing sinks isolated
- [x] `execution/supervisor.py`: one tick = limits, kill-switch check, scheduled reconciliation (alerts when an exchange stop fired), health
- [x] Tests: 54 new (restart and replay, stop that fired while down, kill switch workflow and resume refusals, health, alerts, Telegram without leaking the token, static host check); suite 426 passed, ruff and mypy --strict clean
- [x] `scripts/vst_ops_check.py` (needs `--i-approve-vst-demo-orders`; same flow offline in `tests/execution/test_ops_check_script.py`): one approved live run on VST passed every check (startup READY, stop cancelled behind our back and restored by the kill-switch workflow, restart from the database only, resume, supervisor tick, flat); evidence `docs/evidence/ops_check_run1.json`
- [ ] Not done: real Telegram message (token not configured), a main loop that calls `tick`, API latency/error metrics, database backup and disk checks (details in `docs/operations.md` section 7)

Review points: the `HOLD_AND_PROTECT` policy, the rule that startup never clears a kill switch, and the new notification host (`api.telegram.org`) are the safety-relevant decisions of this sprint.

## Sprint 11 - One-week VST run (owner-approved, D-M9)

- [x] Funding Hunter v0.1.0 and Rotator v0.1.0 implemented as written (`bots/funding_hunter`, `bots/rotator`); tests `tests/strategies/test_funding_hunter.py`, `test_rotator.py`
- [x] `src/hedge_fund/vstrun/`: strict settings with ceilings (`settings.py`), market feed on the VST public API (`feed.py`), wiring shared by the script and the tests (`build.py`), engine with the stop rules, restart markers and the limited auto-resume (`engine.py`)
- [x] `scripts/vst_week_run.py` (needs `--i-approve-vst-demo-orders`), `scripts/week_run_watch.sh`, `config/vst_run.yaml`; dashboard tile; `docs/operations.md` section 10
- [x] `RiskState.resume_bot(reset_high_water=False)` for the one automatic resume; default behaviour unchanged
- [x] Tests on the simulator: bar flow, no double processing, restart, deadline, 5% loss stop, kill switch, missing stop, unknown state, auto-resume limits, rotator path; static scope test `tests/safety/test_vst_run_scope.py`
- [x] All five `config/bots/*.yaml` set to `enabled: true` by the owner's approval; the "all disabled" tests were replaced on purpose (they now require an approved run file)
- [x] Run started 2026-12-03 10:10:58 UTC (startup READY, balance 66,088.03, 6,608.80 per bot); ends 2026-12-10 10:10:58 UTC
- [x] Incident I-7 fix (`execution/order_manager.py`, `_refresh_order`): an order that is "not found" is REJECTED only when the exchange net position equals the sum of the booked external fills; otherwise it stays UNKNOWN with a symbol anomaly (fail closed, operator review). Tests: `tests/unit/test_order_manager_unfindable.py` (simulator script `executed_but_unfindable`); suite 661 passed, ruff and mypy --strict clean
- [x] BTC stop replace failure (2026-12-03, "stop replace did not happen (no change)"): `replace_stop` now reads the reply's `cancelResult` / `replaceResult` (VST replies with code 0 even when nothing changed) and keeps the exchange's own message in the error; test `test_a_replace_refused_inside_a_code_zero_reply_is_a_rejection_that_keeps_the_reason`. Not proven: the BTC reply itself was not stored, so the exact reason is unknown. VST tests on 2026-12-04 (`scripts/vst_short_replace_probe.py`, eleven runs, approved in chat): every SHORT stop move replaced and read back correctly, and each run ended flat; the failure did not reproduce
- [ ] Open: a manual offsetting trade can fool the position check; an UNKNOWN order that never matches blocks its symbol with no operator tool to resolve it; why VST does not find some orders by client id is unknown
- [ ] Monitored to the end; evaluation after 7 days in a new results file (`docs/evidence/` or `docs/strategies/week_run_results.md`); any improvement is a new spec version tested on unseen data
- Open problems: strategy cooldowns reset on restart; alerts are log-only; fills of exchange stops are seen at the next reconciliation (at most 60 s); Rotator idle with two symbols; Funding Hunter depends on incomplete VST funding data; the PC must stay on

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
