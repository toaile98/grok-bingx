# Dip Buyer v0.1.0: evaluation results

Run at 2026-12-02 16:46 UTC on stored VST candles.
Settings (approved, pre-registered): 6 folds, 800 warm-up bars, equity 2000 VUSDT per fold, risk 1%, slippage 0.0005 base / 0.001 stress.

## BTC-USDT: 22783 bars, 2024-04-27 to 2026-12-02; VST funding events 2754 of ~2847 (97%)

| fold | period | trades | net return | benchmark | max DD | PF | fees | funding |
|---:|---|---:|---:|---:|---:|---:|---:|---:|
| 0 | 2024-05-30 to 2024-10-30 | 40 | -9.43% | 4.95% | 10.25% | 0.40 | 55.64 | -3.79 |
| 1 | 2024-10-30 to 2025-03-31 | 40 | -2.81% | 13.77% | 5.73% | 0.80 | 44.63 | -4.97 |
| 2 | 2025-03-31 to 2025-08-31 | 52 | -11.15% | 31.22% | 13.78% | 0.45 | 83.07 | -3.87 |
| 3 | 2025-08-31 to 2026-01-31 | 25 | -3.58% | -22.63% | 4.60% | 0.55 | 47.86 | -2.96 |
| 4 | 2026-01-31 to 2026-07-02 | 30 | -10.36% | -26.85% | 12.00% | 0.30 | 43.84 | 0.13 |
| 5 | 2026-07-02 to 2026-12-02 | 42 | -12.65% | -3.09% | 13.51% | 0.31 | 58.32 | -3.16 |

## ETH-USDT: 22783 bars, 2024-04-27 to 2026-12-02; VST funding events 2753 of ~2847 (97%)

| fold | period | trades | net return | benchmark | max DD | PF | fees | funding |
|---:|---|---:|---:|---:|---:|---:|---:|---:|
| 0 | 2024-05-30 to 2024-10-30 | 21 | -3.73% | -29.66% | 5.50% | 0.54 | 27.30 | -2.13 |
| 1 | 2024-10-30 to 2025-03-31 | 27 | -1.09% | -31.78% | 5.20% | 0.87 | 22.53 | -3.28 |
| 2 | 2025-03-31 to 2025-08-31 | 62 | -6.16% | 144.43% | 10.34% | 0.73 | 53.81 | -3.53 |
| 3 | 2025-08-31 to 2026-01-31 | 26 | -6.52% | -39.81% | 7.37% | 0.38 | 30.31 | -1.96 |
| 4 | 2026-01-31 to 2026-07-02 | 29 | -7.11% | -37.03% | 8.76% | 0.45 | 33.28 | 1.54 |
| 5 | 2026-07-02 to 2026-12-02 | 25 | -2.75% | -2.13% | 3.78% | 0.64 | 22.87 | -1.66 |

## Pooled results

| scenario | folds | trades | net PnL (VUSDT) | profit factor | profitable folds | worst DD |
|---|---:|---:|---:|---:|---:|---:|
| base (VST funding, 5 bps) | 12 | 419 | -1546.60 | 0.52 | 0.00% | 13.78% |
| slippage stress (10 bps) | 12 | 419 | -1908.76 | 0.41 | 0.00% | 15.54% |
| synthetic funding 0.01%/8h | 12 | 419 | -1554.96 | 0.52 | 0.00% | 13.80% |

## Acceptance criteria (spec section 11)

| id | criterion | result | detail |
|---|---|---|---|
| A1 | total trades >= 30 | PASS | 419 trades |
| A2 | pooled net PnL > 0 | FAIL | net PnL -1546.60 VUSDT |
| A3 | profit factor >= 1.3 | FAIL | profit factor 0.52 |
| A4 | profitable folds >= 50% | FAIL | 0% of 12 folds |
| A5 | worst fold drawdown <= 8% | FAIL | worst 13.78% |
| A6 | net PnL without best trade > 0 | FAIL | -1586.84 VUSDT (best trade 40.23) |
| A7 | stress: slippage 10 bps, net PnL > 0 | FAIL | net PnL -1908.76 VUSDT |
| A8 | stress: synthetic funding 0.01%/8h, net PnL > 0 | FAIL | net PnL -1554.96 VUSDT |
| A9 | overlap with Trend Rider entries at most 50% | PASS | 0.00% of 419 entries (BTC-USDT: 0/229 in the same 4h bar; 0/229 at the same timestamp (information only); ETH-USDT: 0/190 in the same 4h bar; 0/190 at the same timestamp (information only)) |

**Overall: FAIL** (2/9)
