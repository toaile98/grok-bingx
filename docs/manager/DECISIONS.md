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
| D-M6 | 2026-12-03 | APPROVED | Risk settings aligned with the spec, tightening only: `max_leverage` 10 to 2, `risk_per_trade` 1% to 0.5%, `risk_per_trade_config_max` 5% to 1%, `hard_max_risk_per_trade` 10% to 2%. Owner confirmed the values in chat. Pinned by `tests/safety/test_risk_config_ratchet.py` (lower passes, higher fails). Portfolio limits unchanged. Forward paper test unaffected: `paper_forward.py` uses its own constants (1% risk, 2,000 per bot). Order Manager and Risk Engine unit tests now use fixed parameters instead of the production file. | Owner |
| D-M7 | 2026-12-03 | APPROVED (owner's rule in chat: "50% of the total, split equally among the bots") | Bots use 50% of the total virtual capital, split equally: `capital_fraction: 0.5` in `config/system.yaml`, five equal shares, so 10% of the total per bot (about 7,000 each at the 70,225 VST balance noted on 2026-12-02; the balance is read once at initialisation, never changed by the app). The other 50% is unallocated. This replaces the 100 VUSDT idea (A-3). Ratchet: `tests/safety/test_risk_config_ratchet.py` (fraction at most 0.5, equal shares). The frozen forward paper test keeps its own 2,000 per bot. Wiring the balance read into a live run needs its own approval, because it needs a signed call. Earlier analysis for the record: with 100 VUSDT (20 per bot) the check below showed it was not workable. Feasibility check done (`docs/evidence/capital_feasibility.md`, unchanged bots on stored candles, 0.5% risk, 2x): with 20 per bot the risk budget is 0.10 VUSDT, below the smallest lot, so Trend Rider could place 0 of its signals on BTC and ETH, Dip Buyer about 11% to 15%, Squeeze Breaker about 45% to 48%. With 2,000 per bot nothing is rejected under the tightened config. Recommendation: keep the forward test at 2,000 per bot; do not move to 20 per bot. If the owner wants a small real balance, the smallest workable size per bot has to be computed first. | Owner |
| D-M8 | 2026-12-03 | PENDING | Accept that VST funding history is incomplete (Funding Hunter B2, `docs/evidence/funding_history_probe.md`). | Owner |

## Approval protocol

A request that needs the owner is written here as PENDING with a short id, the exact action, the
risk, and what happens if it is refused. It becomes APPROVED or REJECTED only through an explicit
answer in chat, recorded with the date. A request with no answer stays PENDING and the work it
blocks stays blocked.
