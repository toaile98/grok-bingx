# Dip Buyer - Strategy Specification

- **Version:** 0.1.0
- **Status:** APPROVED as written by the operator on 2026-12-02 (approval "approve as is"). **EVALUATED on 2026-12-02: FAILED acceptance, 2/9** (`dip_buyer_results.md`). Pooled net PnL -1,546.60 VUSDT over 419 trades, profit factor 0.52, 0 of 12 folds profitable. The bot stays `enabled: false`. Parameters were not changed after the run.
- **Pre-registration:** the parameters and criteria below were fixed **before** any Dip Buyer backtest. Any change after results are seen starts a new version and new data.
- **Data note:** the 1h history for the backtest is downloaded on 2026-12-02 from the public VST endpoint; the parameters were not chosen from it.
- **Not a promise of profit.** Passing is a condition for a demo run under the Risk Engine, nothing more.

## 1. Purpose and market regime

Buy a short retracement inside a primary uptrend on liquid perpetuals, and sell when price returns to its mean. It works in trends that pull back and fails when a downtrend starts while the higher-timeframe filter still reads "up". Expected win rate above 50% with smaller winners than losers.

It must stay distinct from the other bots (plan section 5): it buys a **pullback below the mean** while the trend is up. It never buys a breakout above a channel (Trend Rider) and never trades a volatility squeeze (Squeeze Breaker).

## 2. Eligible symbols and exclusions

- Initial universe: `BTC-USDT`, `ETH-USDT`.
- Required: contract `status == 1`, `apiStateOpen` true, at least 800 closed 1h bars and 200 closed 4h bars of history.
- Excluded: any symbol failing those checks, and any symbol the Risk Engine has blocked.
- Universe expansion is a spec change.

## 3. Data inputs and timeframe

- Signal timeframe: 1h closed bars (`open_time`, open, high, low, close).
- Trend filter: 4h closed bars.
- Closed bars only. For the 1h bar `i`, the 4h bar used is the newest 4h bar `h` whose close time is at or before the close of bar `i`.
- No volume, order book, funding or news input in v0.1.

## 4. Entry conditions (exact)

Parameters (fixed): `PULLBACK_BARS = 6`, `SMA_PERIOD = 20`, `DIP_ATR = 1.5`, `ATR_PERIOD = 14`, `HTF_FAST = 50`, `HTF_SLOW = 200`.

Definitions: `SMA20[i]` is the simple mean of the last 20 closes. `ATR14[i]` is the simple mean of the last 14 true ranges. `SMA50_4h[h]` and `SMA200_4h[h]` are simple means of 4h closes.

**Long entry** at the close of 1h bar `i`, when flat, if all hold:

1. **Higher-timeframe trend valid:** `SMA50_4h[h] > SMA200_4h[h]` and `close_4h[h] > SMA200_4h[h]`.
2. **A real dip happened:** `min(close[i-6 .. i-1]) <= SMA20[i-1] - 1.5 * ATR14[i-1]`.
3. **The bounce has started:** `close[i] > close[i-1]`.
4. **Still below the mean (buying the dip, not chasing):** `close[i] < SMA20[i]`.
5. Not in cooldown (section 8) and not prohibited (section 9).

**Short entry** is not part of v0.1. A short version would need its own spec.

Only one position at a time. No averaging down. The order executes at the **next bar's open**.

## 5. Exit conditions

Parameters (fixed): `MAX_HOLD_BARS = 48`.

Exit at the next open if, at the close of bar `i`, any holds:

- **Target reached:** `close[i] >= SMA20[i]` (price is back at the mean).
- **Trend invalidated:** the latest closed 4h bar has `SMA50_4h <= SMA200_4h`.
- **Time exit:** held for `MAX_HOLD_BARS` (48 hours) or more.

## 6. Stop-loss and invalidation

- Initial stop at the decision: `close[i] - 2 * ATR14[i]`. Fixed, not trailing.
- Mandatory. It must be on the loss side of the entry.
- Virtual per-bot stop plus the exchange stop on the net position (decision D-3).

## 7. Position sizing interface

The bot emits only direction and stop. Quantity comes from `risk.position_sizing.size_position` (1% risk budget, leverage derived by the sizing, cap 10x). The strategy never chooses leverage. A sizing rejection means no trade, and the rejection is logged.

## 8. Cooldown and maximum holding period

- Cooldown after any exit: `COOLDOWN_BARS = 4` (4 hours) before a new entry.
- Maximum holding: 48 bars (section 5).

## 9. Conditions that prohibit trading

No entry when any holds:

- fewer than 800 closed 1h bars or 200 closed 4h bars of history;
- `ATR14[i] <= 0`;
- stop distance `(close - stop) / close > 5%`;
- the 4h trend filter is not valid (section 4 item 1);
- data is stale or has gaps (the engine refuses gapped series);
- the bot is paused by the Risk Engine, or the kill switch is active.

## 10. Fees, funding and slippage assumptions

- Taker fee from the contract spec (VST BTC-USDT: 0.05% per side). Entries and exits are taker orders.
- Slippage: 5 bps adverse per side (assumption). Stress test at 10 bps.
- Funding: from VST history when available. VST funding history is incomplete (`docs/api_verification.md`), so funding cost is understated; results are *provisional* below 90% coverage. Synthetic funding of 0.01% per 8h (longs pay) is a sensitivity check only.

## 11. Backtest acceptance criteria (proposed, to be pre-registered at approval)

Method: walk-forward over the stored 1h series of each eligible symbol, 6 contiguous out-of-sample folds, 800 warm-up bars before each fold, fresh strategy and 2,000 VUSDT per fold, 1% risk, parameters unchanged. Pooled over both symbols.

| # | Criterion | Threshold |
|---|---|---|
| A1 | Total trades | at least 30 |
| A2 | Pooled net PnL after fees and slippage | greater than 0 |
| A3 | Pooled profit factor | at least 1.3 |
| A4 | Profitable folds | at least 50% |
| A5 | Worst fold max drawdown | at most 8% of fold equity |
| A6 | Net PnL without the single best trade | greater than 0 |
| A7 | Stress: slippage 10 bps | pooled net PnL still greater than 0 |
| A8 | Stress: synthetic funding 0.01% per 8h | pooled net PnL still greater than 0 |
| A9 | Overlap with Trend Rider entries on the same symbols | at most 50% of Dip Buyer entries fall on a bar where Trend Rider also enters |

Failing any criterion keeps the bot disabled. Parameters are not tuned on these folds. The result, including a failure, is recorded in a `dip_buyer_results.md`.

## 12. Known failure modes

- **Falling knife in a regime change:** the 4h filter lags, so the first dips of a new downtrend pass it. The 2x ATR stop and the time exit limit this.
- **Mean never reached:** price bounces, then stalls below the mean; the time exit closes it at a random result.
- **Gaps:** a stop can fill far from its level; the 2x max-loss rule exists for this.
- **Shared beta:** BTC and ETH are highly correlated; net exposure caps apply.
- **Small sample:** about 2.6 years of 1h data covers few distinct pullbacks; a pass is weak evidence.
- **Single-venue data:** VST candles are simulated-environment data.
