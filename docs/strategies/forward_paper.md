# Forward paper test: pre-registration

- **Status:** REGISTERED on 2026-12-02, before the window starts. Nothing in this file may change after the window starts without a new registration.
- **What it is:** the frozen bot specs run on **live VST prices after the start date**, on paper only. The same engine and fill assumptions as the backtests (next bar open, 5 bps slippage per side, VST fees, VST funding when published). **No order is ever sent.** The runner uses public market-data endpoints only and has no key.
- **Why:** the three bots below failed acceptance on the stored 2024 to 2026 data, and that data has now been used for every result. Only data that comes after the start date is new, so this is the first test of the same specs that does not reuse results.

## 1. Bots and frozen versions

| Bot | Spec | Logic commit | Backtest result |
|---|---|---|---|
| Trend Rider | `trend_rider.md` v0.1.0 | `4abf6d1` | FAILED 4/8 |
| Dip Buyer | `dip_buyer.md` v0.1.0 | `39c242b` | FAILED 2/9 |
| Squeeze Breaker | `squeeze_breaker.md` v0.1.0 | `49ad1fb` | FAILED 2/9 |

Parameters are the defaults in the code. The runner takes no parameter options.

## 2. Window

- **Start (forward start):** 2026-12-03 00:00 UTC. Only trades **entered** at or after this time count.
- **End:** 2027-06-03 00:00 UTC (26 weeks).
- The runner also runs 1h and 4h candles up to the present, so the state of an open position at the start is handled by the same engine.

## 3. Equity and risk

2,000 VUSDT per bot, 1% risk per trade, the same sizing as the backtests. Each bot is paper-tracked separately; there is no shared position.

## 4. Pre-registered criteria (window end)

Pooled over BTC-USDT and ETH-USDT, forward trades only.

| # | Criterion | Threshold |
|---|---|---|
| F1 | Trades entered in the window | at least 30 |
| F2 | Pooled net PnL after fees, slippage and funding | greater than 0 |
| F3 | Profit factor | at least 1.3 |
| F4 | Net PnL without the single best trade | greater than 0 |
| F5 | VST funding coverage in the window | at least 90% of 8h settlements (else the result is provisional and cannot pass) |

A bot **passes** when F1 to F5 all hold. A pass does not enable the bot. The spec then requires the operator to approve a demo run under the Risk Engine.

**Power note (recorded before the window):** the backtest rates predict roughly 36 Trend Rider trades per year across both symbols, so F1 is unlikely to be met for Trend Rider in 26 weeks. If that happens it is reported as "not evaluable", not as a pass. Dip Buyer (about 160 per year) and Squeeze Breaker (about 240 per year) should reach F1.

## 5. What is reported

- The runner writes `data/paper/<bot>.json` each run: the forward trades, their count, net PnL, profit factor and the best trade. The file is recomputed from the stored candles each run, so it is reproducible.
- At the window end, a single evaluation is written to `docs/strategies/forward_paper_results.md`. It is not re-run with other criteria.

## 6. Rules

- No parameter, criterion or start date change after the window starts. A new idea is a new spec, registered on a new window.
- A failing bot stays disabled. Forward results are not used to tune it.
- If a run stops (for example the machine sleeps), the gap is recorded and the window is not restarted. A gap in the stored candles longer than two bars stops that bot's trades for the run and is shown in the report.
