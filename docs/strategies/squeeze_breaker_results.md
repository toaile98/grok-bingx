# Squeeze Breaker v0.1.0: evaluation results

Run at 2026-12-02 17:08 UTC on stored VST candles.
Settings (approved, pre-registered): 6 folds, 300 warm-up bars, equity 2000 VUSDT per fold, risk 1%, slippage 0.0005 base / 0.001 stress.
Data note: the same stored 1h VST series as the Dip Buyer run, so this is a second test on that data, not fresh data.

## BTC-USDT: 22783 bars, 2024-04-27 to 2026-12-02; VST funding events 1755 of ~2847 (62%)

| fold | period | trades | net return | benchmark | max DD | PF | fees | funding |
|---:|---|---:|---:|---:|---:|---:|---:|---:|
| 0 | 2024-05-09 to 2024-10-13 | 49 | -2.46% | 0.78% | 9.96% | 0.91 | 88.73 | 1.21 |
| 1 | 2024-10-13 to 2025-03-18 | 49 | -4.81% | 31.61% | 16.31% | 0.81 | 82.27 | 2.52 |
| 2 | 2025-03-18 to 2025-08-21 | 52 | -19.94% | 36.34% | 28.22% | 0.37 | 104.14 | -0.07 |
| 3 | 2025-08-21 to 2026-01-24 | 49 | -0.90% | -21.45% | 9.83% | 0.96 | 111.54 | -2.05 |
| 4 | 2026-01-24 to 2026-06-29 | 51 | -3.56% | -33.13% | 8.63% | 0.86 | 88.57 | 0.00 |
| 5 | 2026-06-29 to 2026-12-02 | 47 | -16.17% | -0.63% | 19.07% | 0.31 | 89.82 | -0.07 |

## ETH-USDT: 22783 bars, 2024-04-27 to 2026-12-02; VST funding events 2752 of ~2847 (97%)

| fold | period | trades | net return | benchmark | max DD | PF | fees | funding |
|---:|---|---:|---:|---:|---:|---:|---:|---:|
| 0 | 2024-05-09 to 2024-10-13 | 55 | -13.87% | -18.15% | 15.26% | 0.52 | 76.06 | -2.79 |
| 1 | 2024-10-13 to 2025-03-18 | 56 | -4.62% | -22.97% | 11.39% | 0.83 | 58.92 | -4.84 |
| 2 | 2025-03-18 to 2025-08-21 | 51 | -3.54% | 125.35% | 9.99% | 0.85 | 56.13 | -3.55 |
| 3 | 2025-08-21 to 2026-01-24 | 55 | -6.11% | -31.45% | 14.68% | 0.81 | 77.04 | -0.05 |
| 4 | 2026-01-24 to 2026-06-29 | 53 | 0.24% | -46.91% | 9.62% | 1.01 | 79.56 | 2.28 |
| 5 | 2026-06-29 to 2026-12-02 | 54 | -6.78% | 5.65% | 9.38% | 0.70 | 56.49 | 0.10 |

## Pooled results

| scenario | folds | trades | net PnL (VUSDT) | profit factor | profitable folds | worst DD |
|---|---:|---:|---:|---:|---:|---:|
| base (VST funding, 5 bps) | 12 | 621 | -1650.44 | 0.74 | 8.33% | 28.22% |
| slippage stress (10 bps) | 12 | 621 | -2365.78 | 0.63 | 0.00% | 29.17% |
| synthetic funding 0.01%/8h | 12 | 621 | -1662.56 | 0.74 | 8.33% | 28.25% |

## Acceptance criteria (spec section 11)

| id | criterion | result | detail |
|---|---|---|---|
| A1 | total trades >= 30 | PASS | 621 trades |
| A2 | pooled net PnL > 0 | FAIL | net PnL -1650.44 VUSDT |
| A3 | profit factor >= 1.3 | FAIL | profit factor 0.74 |
| A4 | profitable folds >= 50% | FAIL | 8% of 12 folds |
| A5 | worst fold drawdown <= 8% | FAIL | worst 28.22% |
| A6 | net PnL without best trade > 0 | FAIL | -1789.39 VUSDT (best trade 138.96) |
| A7 | stress: slippage 10 bps, net PnL > 0 | FAIL | net PnL -2365.78 VUSDT |
| A8 | stress: synthetic funding 0.01%/8h, net PnL > 0 | FAIL | net PnL -1662.56 VUSDT |
| A9 | overlap with Trend Rider entries at most 30% | PASS | 0.32% of 621 entries (BTC-USDT: 1/297 in the same 4h bar; 1/297 at the same timestamp (information only); ETH-USDT: 1/324 in the same 4h bar; 1/324 at the same timestamp (information only)) |

**Overall: FAIL** (2/9)

Note: VST funding history is incomplete (coverage under 90%), so funding cost in the base scenario is understated. A8 uses synthetic funding for that reason, and a PASS on the base scenario alone is provisional.
