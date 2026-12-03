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
| D-M8 | 2026-12-03 | SUPERSEDED by D-M9 for the one-week run (the owner chose to run Funding Hunter anyway); the data gap itself stays an open incident (I-2) | Accept that VST funding history is incomplete (Funding Hunter B2, `docs/evidence/funding_history_probe.md`). | Owner |
| D-M9 | 2026-12-03 | APPROVED (owner in chat: "bat tat ca bot, dat lenh tren VST, sau 1 tuan danh gia hieu qua va cai tien de chay tiep"; limits chosen as "strict", gate "auto") | **One-week run on VST (demo money) with all five bots.** This is the owner's fresh approval for orders on VST and for `enabled: true` in `config/bots/*.yaml`; it covers this run only. Scope: symbols BTC-USDT and ETH-USDT only; each bot has 10% of the total balance (D-M7, balance read once at the start: 66,088 VST on 2026-12-03, so about 6,609 per bot); leverage 2x, 0.5% risk per trade, daily loss 3%, bot drawdown 8%, kill switch 15% (all unchanged, `config/risk.yaml`); the whole run halts and flattens at a 5% portfolio loss, at a kill switch, at an unexplained-state block, at a position without a verified stop for 5 minutes, at an exchange state that stays unknown for 5 minutes; it ends by itself after exactly 7 days. Limits are enforced by `config/vst_run.yaml` plus ceilings in `src/hedge_fund/vstrun/settings.py` (a looser file fails validation), and by `tests/safety/test_vst_run_scope.py`. Alerts go to the log only (no Telegram, D-M2). One-way mode, no leverage/margin/position-mode calls, only the VST host. Orders only through Signal Validator, Risk Engine, Order Manager; orders are never retried blindly after a timeout (the Order Manager blocks the symbol and the run halts). Deviations from earlier rules, each deliberate: (1) the "exchange stop fired" bot pause is lifted automatically, at most 3 times per bot per 24 h and without resetting the bot's high-water mark (`RiskState.resume_bot(reset_high_water=False)`), because without it every normal stop-out would end the bot's week; drawdown and max-loss pauses are never lifted automatically; (2) Funding Hunter (B1 resolved as perp-only by the owner) and Rotator run unvalidated, their v0.1.0 specs were never backtested; Rotator needs at least 3 eligible symbols and the owner limited the universe to 2, so it can never enter and will sit idle (it can only exit); (3) Trend Rider, Dip Buyer and Squeeze Breaker failed acceptance on historical data and run unchanged. Evaluation: after 7 days a new results file (not a rewrite of old ones) reports the run honestly; any change to a bot is a new spec version tested on data it has not seen, approved by the owner. Stop switch: delete the scheduled task `GrokHedgeFundWeekRun`, stop the process, and the owner may close positions in the BingX UI. | Owner |

## Approval protocol

A request that needs the owner is written here as PENDING with a short id, the exact action, the
risk, and what happens if it is refused. It becomes APPROVED or REJECTED only through an explicit
answer in chat, recorded with the date. A request with no answer stays PENDING and the work it
blocks stays blocked.
