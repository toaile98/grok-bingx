# Rules for any agent working in this repo (human-supervised builder bot)

This project is a demo/paper-only BingX VST trading system. An automated agent may
help build it, but only inside the limits below. If a task needs something outside
these limits, stop and write the question into the PR description instead.

## Never do (hard limits)

- Never place, cancel or modify an order, and never run a script that does.
  This includes `scripts/vst_*` that send orders. Live VST runs need fresh approval
  from the owner in chat; an automation cannot give that approval.
- Never add or use any host other than `https://open-api-vst.bingx.com`.
- Never read, print, create or commit `.env`, API keys, secrets or Telegram tokens.
- Never send a Telegram message or any outbound notification.
- Never change leverage, margin mode or position mode in code paths that run
  automatically. One-way mode only.
- Never set a bot to `enabled: true` in `config/bots/*.yaml`.
- Never weaken the Risk Engine, loosen `config/risk.yaml`, or bypass its approval of
  an order. Risk Engine failures must fail closed.
- Never retry an order blindly after a timeout.

## Owner-authorised exception: the one-week VST run (D-M9, 2026-12-03)

The owner approved, in chat, one run of all five bots on VST demo money for exactly 7 days
(`docs/manager/DECISIONS.md` D-M9, limits in `config/vst_run.yaml`). That approval is why the bots in
`config/bots/*.yaml` are `enabled: true` and why `scripts/vst_week_run.py` places orders. It covers
that run only. Every hard limit above still binds an automation: do not start, restart, extend or
re-configure the run, do not enable or disable a bot, and do not touch the run limits or risk
settings. Reading `data/vstrun/status.json` and reporting on it is allowed. A new run or any change
to its limits needs a new owner approval in chat.

## Frozen (pre-registered) items: do not edit

- Parameters and logic of Trend Rider, Dip Buyer and Squeeze Breaker (`src/hedge_fund/bots/*/strategy.py`
  defaults) and their spec files under `docs/strategies/`, once marked approved or frozen.
- `docs/strategies/forward_paper.md` (window, criteria F1 to F5, bot versions) and
  `scripts/paper_forward.py` accounting rules, until the window ends on 2027-06-03.
- Acceptance thresholds in `src/hedge_fund/backtesting/acceptance.py`.
- Existing `*_results.md` files. Add a new results file; do not rewrite old ones.

Do not tune a failed bot on the same data it failed on. A changed strategy must be a new
spec version, approved by the owner, and tested on data it has not seen.

## What the builder may do

- Work on a new branch and open a pull request. Never push to `main`, never merge.
- Pick one open item from `docs/BUILD_PLAN.md` per run. Prefer items that are
  not blocked on an owner decision. Items marked blocked stay blocked.
- Add tests with every change. Before opening a PR, these must pass:
  `ruff check .`, `mypy --strict` (config in `pyproject.toml`) and `pytest`.
- Update `docs/BUILD_PLAN.md` to match what was done, and record open problems honestly.
- Keep `tests/safety/` passing. Do not delete or weaken a safety test.

## PR description must include

- What changed and why, and which BUILD_PLAN item it addresses.
- The output summary of ruff, mypy and pytest.
- Whether any frozen item, risk setting or safety test was touched (answer must be "no").
- Open questions for the owner.

## Tooling notes

- Python 3.12; ruff (E,F,I,UP,B,SIM,S; line length 100); `mypy --strict` on `src`.
- The market database (`data/market.db`) and `data/paper/` are local and git-ignored.
  A cloud agent does not have them. Do not claim results that need that data.
