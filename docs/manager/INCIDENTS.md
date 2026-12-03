# Incident log

Severity: P0 (money or safety at risk now), P1 (control failed or may fail), P2 (degraded, no risk),
P3 (note). Only facts and evidence; no secrets are ever written here.

| id | date (UTC) | sev | status | summary |
|---|---|---|---|---|
| I-1 | 2026-12-03 | P1 | CLOSED (owner reports the token revoked) | A Telegram bot token was pasted into chat. It was not used, stored or committed. Owner should revoke it in BotFather (`/revoke`) and keep the new one out of chat. Telegram stays off (D-M2). |
| I-2 | 2026-12-03 | P2 | OPEN, owner decision | VST funding history is incomplete and shrinks over time (BTC coverage 97% to 62% in 25 minutes). Server-side data loss, not a client bug. Funding Hunter stays blocked. Evidence: `docs/evidence/funding_history_probe.md`. Decision D-M8. |
| I-3 | 2026-12-03 | P2 | CLOSED (owner confirmed the session was theirs) | A live VST stop-fill probe ran from another chat session, and its commit message does not match what was run. Its evidence is `docs/evidence/stop_fill_probe.json` and the result is used in the docs. The owner should confirm the session was theirs. |
| I-4 | 2026-12-03 | P2 | CLOSED: verified after a reboot on 2026-12-03 09:34 UTC (the logon task started the guard, the guard started the runner and the dashboard, heartbeat ok, runner logging, backup present) | The forward paper runner and the dashboard ran as plain background processes with no supervisor. `scripts/ops_guard.py` now restarts them and backs up data; a logon task (GrokHedgeFundOpsGuard, created with owner approval) starts it after a reboot; that path is not tested yet. |
| I-5 | 2026-12-03 | P3 | OPEN | CI has never run: the workflow triggers only on pull requests and pushes to `main`, and nothing has reached `main`. |
| I-6 | 2026-12-03 | P3 | CLOSED | Doc drift (README status, stop-fill statement in `docs/operations.md`, stale BUILD_PLAN checkbox). Fixed in the same commit as this file. |

