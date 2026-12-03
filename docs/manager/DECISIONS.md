# Manager decisions and approvals

The Manager Agent is a control plane, not a trading engine (spec `Grok_Trading_Manager_Agent_Spec.md`).
This file is the append-only record of what the owner approved and what the Manager decided on its
own authority. Silence is never consent. State, roadmap and open tasks stay in `docs/BUILD_PLAN.md`;
the daily report is in `docs/reports/`; incidents are in `INCIDENTS.md`.

Status values: APPROVED, REJECTED, PENDING, EXPIRED.

## Standing grant

| id | date (UTC) | status | what |
|---|---|---|---|
| G-1 | 2026-12-03 | APPROVED | Owner: "I give you full authority to proceed; tell me when the agent can operate." |

**How G-1 is read.** It authorises the Manager to carry out the assessment roadmap (T1 to T5) with
code, tests, docs and local commits, inside the hard limits of `AGENTS.md`. It does **not** authorise,
and the Manager will not do without a fresh, specific approval in chat:

* any order, cancel or modify on VST, or any script that sends one (each live run needs its own approval);
* enabling a bot (`enabled: true`) or editing the frozen items (strategy defaults, `forward_paper.md`,
  `paper_forward.py` accounting, acceptance thresholds, existing `*_results.md`);
* loosening any risk setting or weakening the Risk Engine or a safety test;
* leverage, margin or position-mode changes in automatic paths;
* pushing to or merging into `main`;
* sending Telegram or any other outbound message.

## Decisions

| id | date (UTC) | status | decision | by |
|---|---|---|---|---|
| D-M1 | 2026-12-03 | APPROVED | One Manager Agent. No second agent or duplicate module; existing docs are reused (BUILD_PLAN is state, roadmap and task list). | Manager, per spec |
| D-M2 | 2026-12-03 | APPROVED | Alerts are file-only (`docs/reports/<date>.md`, dashboard). Telegram stays off. | Owner (earlier choice `file_first`) |
| D-M3 | 2026-12-03 | APPROVED | Repository remote is GitHub `toaile98/grok-bingx`; imports go to branch `initial-import`, never to `main`. | Owner |
| D-M4 | 2026-12-03 | APPROVED | Forward paper test stays frozen (window 2026-12-03 to 2027-06-03, F1 to F5). | Owner, `forward_paper.md` |
| D-M5 | 2026-12-03 | APPROVED | The signal path (T1) is built and tested on the simulated exchange only and is wired to nothing live. | Manager, under G-1 |
| D-M6 | 2026-12-03 | PENDING | Align risk settings with the spec: leverage 2x (A-1) and risk per trade 0.5% with a 1% ceiling (A-2). Only tightening, with tests. Needs the owner to confirm these exact values, because G-1 is a general grant and `config/risk.yaml` is a risk setting. | Owner |
| D-M7 | 2026-12-03 | PENDING | Capital of 100 VUSDT (20 per bot) (A-3). A sizing feasibility check comes first; not approved. | Owner |
| D-M8 | 2026-12-03 | PENDING | Accept that VST funding history is incomplete (Funding Hunter B2, `docs/evidence/funding_history_probe.md`). | Owner |

## Approval protocol

A request that needs the owner is written here as PENDING with a short id, the exact action, the
risk, and what happens if it is refused. It becomes APPROVED or REJECTED only through an explicit
answer in chat, recorded with the date. A request with no answer stays PENDING and the work it
blocks stays blocked.
