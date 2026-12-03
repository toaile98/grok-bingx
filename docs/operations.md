# Operations: startup, kill switch, monitoring (Sprint 10)

Everything here is tested offline against the simulated exchange. Startup, the kill-switch workflow,
restart recovery and one supervisor tick were also run on VST on 2026-12-02 with
`scripts/vst_ops_check.py` (evidence: `docs/evidence/ops_check_run1.json`, see section 7).
Plan references: sections 6.4, 13.

## 1. What survives a restart

| State | Where | How it comes back |
|---|---|---|
| Fills (per bot, per order) | `order_allocations` | `rebuild_ledger` replays them in id order |
| Stop moves and funding payments | `ledger_events` (`after_allocation_id`) | `rebuild_ledger` puts each one back between the same two fills |
| Orders and their states | `orders`, `order_events` | `OrderManager.recover` then `reconcile` |
| Kill switch, bot pauses, daily halt, high-water marks | `app_state["risk_state"]`, `risk_events` | `attach_risk_persistence` restores them; they stay on until an operator turns them off |
| Exchange id of our stop | `app_state["stop_id:<symbol>"]` | `PersistentStopIds` given to `BingXVSTGateway`; a stop that fired while we were down is found by this id |
| Whether the exchange is known | not saved | always False after a restart until reconciled |

`OrderManager.move_stop` and `apply_funding` are the only ways to change a stop or charge funding.
They save the change right after applying it; if the save fails the symbol is blocked as an anomaly
(the books would otherwise be ahead of the disk). A refused stop move (widening) saves nothing.

## 2. Safe startup (`execution/startup.py`)

States: `SAFE_STARTUP` (nothing is approved), `READY`, `BLOCKED`. Checks, all of which must pass:

1. unsent orders settled (`recover`);
2. position mode is One-way (D-2);
3. the exchange contract rules equal the ones sizing uses (quantity step, minimums, fees);
4. the books reconcile with the exchange (positions, open orders, a stop that fired meanwhile);
5. no symbol is blocked (a missing protective stop counts);
6. market data is fresh.

A probe that cannot answer (network error) is a failed check. Any failure keeps
`exchange_state_known` False, so the Risk Engine refuses every entry; exits stay possible.
A kill switch, pause or daily halt that was on before the restart is **not** cleared: startup
reports them as notes ("Started with restrictions") and `entries_possible` is False.

## 3. Kill switch (`execution/kill_switch.py`)

Trigger: the portfolio drawdown limit (found by `RiskState.update` in a supervisor tick) or an
operator calling `KillSwitchController.trigger(reason)`. The workflow:

1. entries are blocked (the flag);
2. working orders (acknowledged or partially filled) are cancelled;
3. every protective stop is verified and re-placed if missing; a stop that cannot be restored makes
   the report "not clean" and the alert says `MISSING`;
4. the books are reconciled;
5. a CRITICAL alert is sent;
6. nothing resumes by itself.

**Policy for existing positions: `HOLD_AND_PROTECT`.** Positions stay open with their stops, exits
stay allowed, and an operator reviews. This is the proposal from the open-decisions table and the only
policy built. Flattening automatically is not implemented: a market order sent by a safety mechanism
needs its own design and an explicit decision.

`resume(operator, reason)` refuses unless the switch is on, the operator and reason are given, the
stops are verified again, the books reconcile, no symbol is blocked and no order is unresolved. On
success it resets the portfolio high-water mark to the current equity and alerts.

The workflow runs once per activation. After a restart with the switch still on it runs again
(verify stops and reconcile), because a new process cannot assume anything.

## 4. Monitoring (`monitoring/health.py`)

`HealthMonitor.check` reads, never changes, and returns a `HealthSnapshot`: equity (portfolio and
per bot), gross and net exposure as multiples of equity, fees and funding totals, blocks, paused
bots, unresolved orders and the age of the oldest, data problems, database size, and a list of
problems. Alerts are edge-triggered (a condition alerts when it appears, again only after the repeat
interval, and is re-armed when it clears): symbol blocks (anomaly = CRITICAL), orders stuck over the
threshold, data problems, exchange state unknown, paused bots, daily halt, books that cannot be
valued. Equity snapshots go to `equity_snapshots` at most once per interval.

Not covered yet: exchange API latency and error counts and rate-limit state (needs hooks in
`SignedHTTP`), and database backups (see section 7).

## 5. Alerts (`monitoring/alerts.py`)

`AlertDispatcher` sends to every sink and isolates failures: a broken sink is logged and the others
still run; an alert never stops trading logic. Same key is not repeated within `repeat_after_s`
unless the severity rose. Sinks: log, memory (tests), Telegram.

Telegram is the only host in `src/` besides the VST exchange host. It is hardcoded
(`api.telegram.org`, https, no redirects), appears in one module, and a static test fails if any
other host name shows up. Errors carry no URL (the URL holds the bot token). The token and chat id
come from `.env` (`TELEGRAM_BOT_TOKEN`, `TELEGRAM_CHAT_ID`). **No real message has been sent yet.**

## 6. Supervisor (`execution/supervisor.py`)

`tick()` order: limits (`RiskState.update`), kill-switch check, reconciliation when due (also books
an exchange stop that fired and alerts), health snapshot. It never opens a position.

## 7. Open items

* Run on VST (`scripts/vst_ops_check.py`, one approved live run, all checks passed, flat at the end):
  startup READY on the real account; a stop cancelled behind the app's back was put back by the
  kill-switch workflow with the whole position's quantity; entries refused while the switch was on;
  a second process built only from the database kept the kill switch, matched the exchange and
  reached READY with the restriction noted; resume, one supervisor tick (reconciled, healthy,
  equity snapshot stored), exit, flat. Found while reading: the newest kline row is the bar still in
  progress, so the freshness probe uses the newest closed bar. Not exercised live: a stop that fired
  while the process was down.
* Telegram delivery has not been tried with the real token.
* Nothing calls `tick` on a timer yet: there is no main loop. That belongs with the first strategy
  that runs end to end (Sprint 8) and the multi-day run (Sprint 11).
* Database backup and disk-space checks (plan section 13) exist for the local files in section 9;
  there is no off-machine copy and no restore drill yet.
* Exchange API latency, error and rate-limit metrics are not collected.
* A fired stop's report shape on VST was observed once on 2026-12-03 (`docs/evidence/stop_fill_probe.json`):
  the fired row is a FILLED order, and the first read after the position went flat was empty, so the
  Order Manager blocks once and books the fill on the next reconcile.

## 8. Local dashboard (read-only)

`python scripts/dashboard.py` (WSL venv, repo root) serves a monitoring page on
`http://127.0.0.1:8765` (`--port` to change it). It reads only local files: `data/paper/*`,
`data/market.db` (opened read-only), `config/bots/*.yaml`, `docs/strategies/*.md`,
`docs/BUILD_PLAN.md` and `docs/reports/*.md`. It shows the forward window, runner health
(`OK` / `STALE` after 3 hours without a run), each bot's verdict, enabled flag and forward
numbers, market-data freshness for the tracked 1h and 4h series, the runner log, sprint
progress, open items and the latest daily report. It refreshes every 30 seconds.

Safety properties, all checked by `tests/safety/test_dashboard_read_only.py` and
`tests/dashboard/`: binds loopback only, accepts only GET and only a loopback `Host` header,
serves two fixed routes (`/` and `/api/status`), imports no exchange, execution, messaging or
network-client code, never writes a file, and loads nothing from outside in the page.
A red banner appears if any bot is ever `enabled: true`.

## 9. Operations guard (keep-alive, backup, disk)

`python scripts/ops_guard.py --loop` (WSL venv, repo root; `--once` for a single pass) runs a pass
every 60 seconds and does only local work:

* **Keep-alive.** If the forward paper runner (`paper_forward.py --loop`) or the dashboard
  (`dashboard.py`) has no process, it starts it again with the same fixed command, output appended
  to `data/paper/loop.log` or `data/paper/dashboard.log`. These are the only two programs it can
  start. A runner that is alive but has not logged for 3 hours is reported as `stalled` and is not
  killed or restarted.
* **Backup.** Once per UTC day: a consistent SQLite copy of `data/market.db` (opened read-only,
  integrity-checked, written to a temp file then renamed) and a copy of `data/paper/*.json`, into
  `data/backups/`. The last 7 are kept. Skipped, and reported, when the disk is low.
* **Disk.** Warns under 5 GB or 10 percent free.
* **Heartbeat.** `data/ops/ops_status.json` (checked_at, ok, problems, services, backup, disk). The
  dashboard shows it as "Guard vận hành" (`OK`, `PROBLEM`, `STALE` after 10 minutes, `MISSING`).
* **One instance.** A lock file (`data/ops/guard.lock`) keeps a second guard from starting.

Scope is enforced by `tests/safety/test_ops_guard_scope.py` (no network, exchange or project trading
imports; no secret names; one subprocess call; only the two script names). Tests are in
`tests/ops/`. It sends no message of any kind: a problem shows only in the heartbeat, the dashboard
and the daily report.

**Start on logon (Windows).** WSL stops background processes when no session is open, so the guard
is started by a scheduled task, `GrokHedgeFundOpsGuard`, that keeps one hidden WSL session alive
(created 2026-12-03 with the owner's approval; tested across a reboot the same day: the guard,
runner and dashboard all came back and the heartbeat was ok). Created with:

    Register-ScheduledTask -TaskName GrokHedgeFundOpsGuard -Force `
      -Action (New-ScheduledTaskAction -Execute conhost.exe -Argument "--headless wsl.exe -d Ubuntu-24.04 --cd /mnt/c/Users/ToaiLe/Projects/grok-bingx-hedge-fund -- /home/toaile/.venvs/grok-bingx-hedge-fund/bin/python -u scripts/ops_guard.py --loop") `
      -Trigger (New-ScheduledTaskTrigger -AtLogOn -User $env:USERNAME) `
      -Settings (New-ScheduledTaskSettingsSet -ExecutionTimeLimit ([TimeSpan]::Zero) -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries -StartWhenAvailable -MultipleInstances IgnoreNew)

Remove it with `Unregister-ScheduledTask -TaskName GrokHedgeFundOpsGuard -Confirm:$false`.
Not covered: a failure of the machine itself, restoring from a backup (copy the file back with the
runner stopped), and off-machine backup copies.


## 10. One-week VST run (decision D-M9)

Owner-approved on 2026-12-03: all five bots, BTC-USDT and ETH-USDT, VST demo money, 7 days.
Details and limits: `docs/manager/DECISIONS.md` D-M9, `config/vst_run.yaml`.

**What runs.** `scripts/vst_week_run.py --i-approve-vst-demo-orders` reads the balance once (first
start only), gives each bot 10% of it, then every 15 s: refreshes prices, runs the supervisor tick
(risk limits, kill-switch workflow, reconciliation every 60 s, health), looks for a new closed bar
per bot and symbol (1h: Dip Buyer, Funding Hunter, Squeeze Breaker; 4h: Trend Rider; daily:
Rotator) and passes each bot decision through Signal Validator, Risk Engine and Order Manager.
`src/hedge_fund/vstrun/engine.py` has the stop rules; they are tested on the simulator in
`tests/vstrun/`.

**Stops by itself.** After 7 days (`COMPLETED`), or at a 5% portfolio loss, an active kill switch,
an unexplained-state block, a position without a verified stop for 5 minutes, an exchange state
unknown for 5 minutes (`HALTED`). Both end the same way: kill switch on, working orders cancelled,
every position closed through the Risk Engine's exit path (retried every tick), books reconciled with
the exchange, final status saved. A finished run never restarts.

**Restart.** State is in `data/vstrun/run.db`. A restart rebuilds the books from it, reconciles with
the exchange, and does not replay a bar already handled (markers) or a signal already audited
(deterministic signal ids). Strategy cooldowns are in memory and reset.

**Files** (`data/vstrun/`, git-ignored): `status.json` (every tick; the dashboard tile "Chạy 1 tuần
trên VST"), `run.log`, `run.db`, `market_run.db`, `RUN_ACTIVE` (present while active), `run.lock`.

**Keep-alive.** `scripts/week_run_watch.sh` restarts the runner 30 s after an unexpected exit. It is
started at logon by the scheduled task `GrokHedgeFundWeekRun` (the same pattern as the ops guard):

    Register-ScheduledTask -TaskName GrokHedgeFundWeekRun -Force `
      -Action (New-ScheduledTaskAction -Execute conhost.exe -Argument "--headless wsl.exe -d Ubuntu-24.04 --cd /mnt/c/Users/ToaiLe/Projects/grok-bingx-hedge-fund -- bash scripts/week_run_watch.sh") `
      -Trigger (New-ScheduledTaskTrigger -AtLogOn -User $env:USERNAME) `
      -Settings (New-ScheduledTaskSettingsSet -ExecutionTimeLimit ([TimeSpan]::Zero) -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries -StartWhenAvailable -MultipleInstances IgnoreNew)

The ops guard does not manage this process on purpose (its safety test keeps it away from anything
that can send orders).

**Stop it by hand.** `Unregister-ScheduledTask -TaskName GrokHedgeFundWeekRun -Confirm:$false`, then
stop the `vst_week_run.py` and `week_run_watch.sh` processes. Positions and stops stay on the
exchange; close them in the BingX UI or restart the run (it resumes) and let it halt. If the PC is
off or asleep the run does not trade; the exchange stops still protect open positions.

**Known limits.** Alerts are log-only (no Telegram). Exchange stop fills are noticed at the next
reconciliation (at most 60 s). Funding Hunter depends on VST funding data that has gaps (I-2).
Rotator cannot open a position with two symbols. The three tested bots failed acceptance on history.
