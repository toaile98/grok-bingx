# Trend Rider v0.1.0: evaluation results

Run at 2026-12-02 10:22 UTC on stored VST candles.
Settings (pre-registered): 6 folds, 250 warm-up bars, equity 2000 VUSDT per fold, risk 1%, slippage 0.0005 base / 0.001 stress.

## BTC-USDT: 5693 bars, 2024-04-27 to 2026-12-02; VST funding events 2753 of ~2846 (97%)

| fold | period | trades | net return | benchmark | max DD | PF | fees | funding |
|---:|---|---:|---:|---:|---:|---:|---:|---:|
| 0 | 2024-06-08 to 2024-11-06 | 9 | -1.36% | 5.52% | 4.31% | 0.62 | 4.19 | -0.98 |
| 1 | 2024-11-06 to 2025-04-06 | 7 | -0.90% | 12.56% | 5.26% | 0.82 | 3.24 | -4.77 |
| 2 | 2025-04-06 to 2025-09-04 | 10 | -0.59% | 31.86% | 4.71% | 0.90 | 5.82 | -0.02 |
| 3 | 2025-09-04 to 2026-02-02 | 8 | -2.32% | -28.52% | 4.63% | 0.48 | 3.87 | 1.42 |
| 4 | 2026-02-02 to 2026-07-04 | 9 | -1.20% | -20.24% | 5.45% | 0.76 | 4.32 | 5.34 |
| 5 | 2026-07-04 to 2026-12-02 | 5 | -2.34% | -4.03% | 3.18% | 0.32 | 1.85 | -0.70 |

## ETH-USDT: 5693 bars, 2024-04-27 to 2026-12-02; VST funding events 2807 of ~2846 (99%)

| fold | period | trades | net return | benchmark | max DD | PF | fees | funding |
|---:|---|---:|---:|---:|---:|---:|---:|---:|
| 0 | 2024-06-08 to 2024-11-06 | 4 | 1.31% | -29.75% | 2.13% | 2.25 | 1.54 | 1.29 |
| 1 | 2024-11-06 to 2025-04-06 | 8 | 0.19% | -31.18% | 3.53% | 1.07 | 2.32 | -5.90 |
| 2 | 2025-04-06 to 2025-09-04 | 8 | 4.97% | 140.07% | 4.39% | 2.22 | 2.72 | -5.18 |
| 3 | 2025-09-04 to 2026-02-02 | 7 | -2.16% | -45.91% | 3.48% | 0.40 | 2.46 | 1.01 |
| 4 | 2026-02-02 to 2026-07-04 | 7 | 0.40% | -24.70% | 5.21% | 1.08 | 2.77 | 3.56 |
| 5 | 2026-07-04 to 2026-12-02 | 5 | 4.66% | -4.81% | 2.88% | 3.19 | 1.82 | -3.58 |

## Pooled results

| scenario | folds | trades | net PnL (VUSDT) | profit factor | profitable folds | worst DD |
|---|---:|---:|---:|---:|---:|---:|
| base (VST funding, 5 bps) | 12 | 87 | 13.31 | 1.01 | 41.67% | 5.45% |
| slippage stress (10 bps) | 12 | 87 | -23.07 | 0.97 | 41.67% | 5.49% |
| synthetic funding 0.01%/8h | 12 | 87 | 11.90 | 1.01 | 41.67% | 5.73% |

## Acceptance criteria (spec section 11)

| id | criterion | result | detail |
|---|---|---|---|
| A1 | total trades >= 30 | PASS | 87 trades |
| A2 | pooled net PnL > 0 | PASS | net PnL 13.31 VUSDT |
| A3 | profit factor >= 1.3 | FAIL | profit factor 1.01 |
| A4 | profitable folds >= 50% | FAIL | 42% of 12 folds |
| A5 | worst fold drawdown <= 8% | PASS | worst 5.45% |
| A6 | net PnL without best trade > 0 | FAIL | -88.65 VUSDT (best trade 101.95) |
| A7 | stress: slippage 10 bps, net PnL > 0 | FAIL | net PnL -23.07 VUSDT |
| A8 | stress: synthetic funding 0.01%/8h, net PnL > 0 | PASS | net PnL 11.90 VUSDT |

**Overall: FAIL** (4/8)

## Interpretation (written after the run; nothing was changed in response)

- **Verdict: the pre-registered spec FAILS acceptance (4 of 8).** Trend Rider v0.1.0 is not approved and the bot stays `enabled: false`.
- The pooled result is essentially break-even before stress: net +13.31 VUSDT over 87 trades on 12 folds x 2000 VUSDT, profit factor 1.01 (needs 1.3). Doubling slippage to 10 bps turns it negative (-23.07), so the edge, if any, is smaller than the execution cost uncertainty.
- A6 fails by a wide margin: removing the single best trade (+101.95) leaves -88.65 VUSDT. The small positive result comes from one outlier, which is what trend-following looks like when the sample has only a few large moves.
- Asymmetry: ETH-USDT pooled positive (folds 0, 1, 2, 4, 5 positive), BTC-USDT negative in all six folds. With 6 folds per symbol this is not strong enough to claim a symbol-specific edge, and choosing ETH only now would be selecting on the evaluation result.
- Funding was not the problem. VST funding coverage was 97% (BTC) and 99% (ETH) over this 2.6-year window, funding totals are small per fold. Fees are not small: about 38 VUSDT over the 12 folds, three times the pooled net PnL, so costs consume most of the gross edge. (The earlier 51-of-90 gap was in the most recent 30 days of 1h data; the longer window is much better covered.)
- The 4h Donchian(55/20) with a 50/200 trend filter and 3 ATR stop produced many small stop-outs and few large winners in this period, which is the documented failure mode in spec section 12.

## What this does and does not allow

- It does NOT allow changing parameters on these folds and re-running; that would turn the evaluation folds into training data. Any change is a new spec version (v0.2.0) that must be evaluated on data not used here (for example a forward period that has not happened yet, or a different asset set decided before looking).
- The spec's own reasoning stands: this was a legitimate test with a legitimate negative result. The portfolio design (Sprints 6 and 7) does not depend on Trend Rider being profitable.
