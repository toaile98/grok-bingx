# Squeeze Breaker - Strategy Specification

- **Version:** 0.1.0
- **Status:** APPROVED as written by the operator on 2026-12-02 ("approve as is"). **EVALUATED on 2026-12-02: FAILED acceptance, 2/9** (`squeeze_breaker_results.md`). Pooled net PnL -1,650.44 VUSDT over 621 trades, profit factor 0.74, 1 of 12 folds profitable. The bot stays `enabled: false`. Parameters were not changed after the run.
- **Pre-registration:** the parameters and criteria were fixed before any Squeeze Breaker backtest.
- **Implementation choices made before the run (not parameters):** the 10th percentile uses the nearest-rank rule (the 12th smallest of 120 widths; a width at or below it counts as squeezed, and the width must also be strictly below the window median, so that flat volatility, where every width ties, is not read as a squeeze). The 1h history is the same stored VST series used for Dip Buyer, so the run is a second test on that data, and this is stated in the results.
- **Not a promise of profit.**

## 1. Purpose and market regime

Trade the expansion that follows a period of unusually low volatility. Price coils (Bollinger bands narrow), then leaves the band with the bands widening. It works when a compression resolves into a real move, and fails in markets that keep oscillating inside a narrow range with repeated false breaks.

It must stay distinct from Trend Rider (plan section 5): Trend Rider needs a 55-bar channel break **and** a 200-bar trend filter. Squeeze Breaker uses **volatility state** (band width percentile) and has **no** moving-average trend filter and no channel. Section 11 measures the overlap.

## 2. Eligible symbols and exclusions

- Initial universe: `BTC-USDT`, `ETH-USDT`.
- Required: contract `status == 1`, `apiStateOpen` true, at least 300 closed 1h bars of history.
- Excluded: any symbol failing those checks, and any symbol the Risk Engine has blocked.

## 3. Data inputs and timeframe

- 1h closed bars (`open_time`, open, high, low, close). Closed bars only.
- No volume, order book, funding or news input in v0.1.

## 4. Entry conditions (exact)

Parameters (fixed): `BB_PERIOD = 20`, `BB_STD = 2`, `WIDTH_LOOKBACK = 120`, `SQUEEZE_PCTL = 0.10`, `SQUEEZE_WINDOW = 10`, `ATR_PERIOD = 14`.

Definitions at bar `i`: `mid[i]` is the simple mean of the last 20 closes; `sd[i]` the population standard deviation of those closes; `upper = mid + 2*sd`, `lower = mid - 2*sd`; `width[i] = (upper[i] - lower[i]) / mid[i]`; `ATR14[i]` is the simple mean of the last 14 true ranges.

**Squeeze flag** at bar `j`: `width[j]` is at or below the 10th percentile of `width` over bars `j-119 .. j` (120 values, the current bar included).

**Armed** at bar `i`: a squeeze flag is set on at least one of bars `i-10 .. i-1`.

**Long entry** at the close of bar `i`, when flat, if all hold:

1. Armed.
2. **Fresh break above the band:** `close[i] > upper[i]` and `close[i-1] <= upper[i-1]`.
3. **Bands widening:** `width[i] > width[i-1]`.
4. Not in cooldown (section 8) and not prohibited (section 9).

**Short entry** is the mirror: `close[i] < lower[i]`, `close[i-1] >= lower[i-1]`, `width[i] > width[i-1]`.

Only one position at a time. The order executes at the next bar's open.

## 5. Exit conditions

Parameters (fixed): `MAX_HOLD_BARS = 36`.

Exit at the next open if, at the close of bar `i`, any holds:

- **Back to the mean:** long: `close[i] < mid[i]`; short: `close[i] > mid[i]`.
- **Time exit:** held for `MAX_HOLD_BARS` (36 hours) or more.

## 6. Stop-loss and invalidation

- Initial stop at the decision: long `close[i] - 2 * ATR14[i]`; short `close[i] + 2 * ATR14[i]`. Fixed.
- Mandatory; on the loss side of the entry.
- Virtual per-bot stop plus the exchange stop on the net position (D-3).

## 7. Position sizing interface

Direction and stop only; quantity from `size_position` (1% risk budget, derived leverage capped at 10x). The strategy never chooses leverage.

## 8. Cooldown and maximum holding period

- Cooldown after any exit: `COOLDOWN_BARS = 6` (6 hours).
- Maximum holding: 36 bars.

## 9. Conditions that prohibit trading

No entry when any holds:

- fewer than 300 closed bars of history (`WIDTH_LOOKBACK + BB_PERIOD + SQUEEZE_WINDOW` plus margin);
- `ATR14[i] <= 0` or `width[i] <= 0`;
- stop distance above 5%;
- data is stale or has gaps;
- the bot is paused by the Risk Engine, or the kill switch is active.

## 10. Fees, funding and slippage assumptions

- Taker fee 0.05% per side (VST BTC-USDT). Entries and exits are taker orders.
- Slippage 5 bps per side (assumption); stress at 10 bps.
- Funding: from VST history; coverage is incomplete (`docs/api_verification.md`), so results are provisional below 90%. A synthetic funding sensitivity of 0.01% per 8h (longs pay) is reported.

## 11. Backtest acceptance criteria (proposed, to be pre-registered at approval)

Method: walk-forward over the stored 1h series of each eligible symbol, 6 contiguous out-of-sample folds, 300 warm-up bars before each fold, fresh strategy and 2,000 VUSDT per fold, 1% risk, parameters unchanged. Pooled over both symbols.

| # | Criterion | Threshold |
|---|---|---|
| A1 | Total trades | at least 30 |
| A2 | Pooled net PnL after fees and slippage | greater than 0 |
| A3 | Pooled profit factor | at least 1.3 |
| A4 | Profitable folds | at least 50% |
| A5 | Worst fold max drawdown | at most 8% |
| A6 | Net PnL without the single best trade | greater than 0 |
| A7 | Stress: slippage 10 bps | pooled net PnL still greater than 0 |
| A8 | Stress: synthetic funding 0.01% per 8h | pooled net PnL still greater than 0 |
| A9 | Overlap with Trend Rider entries (same symbol, same bar) | at most 30% of Squeeze Breaker entries |

Failing any criterion keeps the bot disabled. Parameters are not tuned on these folds. The result, including a failure, is recorded in a `squeeze_breaker_results.md`.

## 12. Known failure modes

- **False breaks:** the band is touched and reverses; the fresh-break rule and the mid-band exit limit but do not remove this.
- **Squeezes that never resolve:** very quiet markets stay compressed; no trade is taken, which is correct but means low trade count.
- **Breakout after a move has started:** a squeeze can end in the middle of a trend; overlap with Trend Rider is measured (A9) for this reason.
- **Gaps:** stops can fill far from their level.
- **Percentile sensitivity:** the 10th percentile over 120 bars changes with a regime; parameters are fixed, not adapted.
