# Trend Rider - Strategy Specification

- **Version:** 0.1.0 (draft)
- **Status:** EVALUATED, FAILED acceptance 4/8 (see `trend_rider_results.md`). Not approved. The bot stays `enabled: false` until this spec is approved and Sprints 6 and 7 exist.
- **Pre-registration:** every parameter and acceptance criterion below was fixed on 2026-12-02 **before any Trend Rider backtest was run**. The values come from widely published trend-following practice (Donchian breakout with a moving-average trend filter and an ATR stop), not from fitting this data. If a parameter changes after results are seen, that is a new spec version and the test starts again on data not used before.
- **Not a promise of profit.** Passing the acceptance criteria is a necessary condition for continuing to demo, nothing more.

## 1. Purpose and market regime

Participate in established directional moves on liquid perpetuals. It makes money in sustained trends, loses small amounts repeatedly in sideways markets (whipsaws), and is expected to have a win rate below 50% with a few large winners paying for many small losers.

It must stay distinct from the other bots (plan section 5): it buys a **breakout after the trend is confirmed**, never a pullback (Dip Buyer) and never a volatility squeeze (Squeeze Breaker).

## 2. Eligible symbols and exclusions

- Initial universe: `BTC-USDT`, `ETH-USDT` (USDT-M perpetuals on BingX VST).
- Required: contract `status == 1`, `apiStateOpen` true, at least 250 closed 4h bars of history.
- Excluded: any symbol that fails a check above, and any symbol the Risk Engine has blocked.
- Universe expansion is a spec change.

## 3. Data inputs and timeframe

- 4h candles (`open_time`, open, high, low, close). Closed bars only; the in-progress bar is never used.
- No volume, order book, funding or news input in v0.1.
- Let bar `i` be the most recent closed bar. All formulas use bars `<= i`.

## 4. Entry conditions (exact)

Parameters (fixed): `ENTRY_N = 55`, `TREND_FAST = 50`, `TREND_SLOW = 200`, `SLOPE_LOOKBACK = 20`, `ATR_PERIOD = 14`, `STOP_ATR_MULT = 3`.

Definitions on closes unless stated: `SMA50[i]`, `SMA200[i]` are simple means. `ATR14[i]` is the simple mean of the last 14 true ranges. `HH55[i]` is the highest **high** of bars `i-55 .. i-1` (the current bar is excluded). `LL55[i]` is the lowest **low** of the same bars.

**Long entry** at the close of bar `i`, when flat, if all hold:

1. `SMA50[i] > SMA200[i]` and `close[i] > SMA200[i]` (trend is up).
2. `SMA200[i] > SMA200[i-20]` (the slow average is rising, so a stale cross is not enough).
3. `close[i] > HH55[i]` (breakout of the prior 55-bar range, confirmed on the close).
4. Not in cooldown (section 8) and not prohibited (section 9).

**Short entry** is the exact mirror: `SMA50 < SMA200` and `close < SMA200`; `SMA200[i] < SMA200[i-20]`; `close[i] < LL55[i]`.

Only one position at a time. No pyramiding. No reversal in the same bar. The order is executed at the **next bar's open** by the engine and the Order Manager (never at the signal bar's close).

## 5. Exit conditions

Parameters (fixed): `EXIT_N = 20`, `MAX_HOLD_BARS = 180`.

Exit at the next open if, at the close of bar `i`, any of these holds:

- **Channel exit:** long: `close[i] < LL20[i]` (lowest low of bars `i-20 .. i-1`); short: `close[i] > HH20[i]`.
- **Trend invalidation:** long: `SMA50[i] < SMA200[i]`; short: `SMA50[i] > SMA200[i]`.
- **Time exit:** the position has been held `MAX_HOLD_BARS` bars (30 days) or more.

## 6. Stop-loss and invalidation

- Initial stop at entry decision: long `close[i] - 3 * ATR14[i]`; short `close[i] + 3 * ATR14[i]`. The stop is fixed (not trailing); the channel exit acts as the trailing mechanism.
- A stop is mandatory. An intent without a valid stop is invalid (plan 6.3). The stop must be on the loss side of the entry.
- Per decision D-3 the stop is a **virtual per-bot stop** enforced by the app, plus the exchange stop on the aggregate net position defined in Sprint 6.

## 7. Position sizing interface

The bot emits only direction and stop. Quantity comes from `risk.position_sizing.size_position` using the bot's virtual equity, `risk_per_trade` (default 1%, ceiling 5%), costs and the leverage cap (plan 6.1). The strategy never chooses leverage. If sizing rejects (minimum notional, max loss 2x budget), no trade is taken and the rejection is logged.

## 8. Cooldown and maximum holding period

- Cooldown: after any exit (signal or stop), no new entry for `COOLDOWN_BARS = 6` bars (24 hours). This limits repeated stop-outs in a chop.
- Maximum holding period: `MAX_HOLD_BARS = 180` (section 5).

## 9. Conditions that prohibit trading

No entry when any holds:

- fewer than `TREND_SLOW + SLOPE_LOOKBACK = 220` closed bars of history;
- `ATR14[i] <= 0`;
- stop distance `abs(close - stop) / close > MAX_STOP_DISTANCE = 10%`;
- data is stale or has gaps (the data layer reports it; the engine refuses gapped series);
- the bot is paused by the Risk Engine, or the kill switch is active.

## 10. Fees, funding and slippage assumptions

- Taker fee from the contract spec (VST BTC-USDT: 0.05% per side). Entries and exits are modelled as taker orders.
- Slippage: 5 bps adverse per side (an assumption, not a measurement). Stress test at 10 bps.
- Funding: taken from VST history when available. **VST funding history is incomplete** (see `docs/api_verification.md`), so funding cost is understated. Results are labelled *provisional* while coverage is below 90%. A second run adds a synthetic funding of 0.01% per 8 hours (longs pay, shorts receive) as a sensitivity check, not as a forecast.

## 11. Backtest acceptance criteria (pre-registered)

Method: walk-forward over the stored 4h series of each eligible symbol, 6 contiguous out-of-sample folds, 250 warm-up bars before each fold, fresh strategy and fresh 2,000 VUSDT per fold, 1% risk, parameters unchanged. Pooled over both symbols:

| # | Criterion | Threshold |
|---|---|---|
| A1 | Total trades | at least 30 |
| A2 | Pooled net PnL after fees and slippage | greater than 0 |
| A3 | Pooled profit factor | at least 1.3 |
| A4 | Profitable folds | at least 50% |
| A5 | Worst fold max drawdown | at most 8% of fold equity (the bot drawdown limit in `config/risk.yaml`) |
| A6 | Net PnL without the single best trade | greater than 0 |
| A7 | Stress: slippage 10 bps | pooled net PnL still greater than 0 |
| A8 | Stress: synthetic funding 0.01% per 8h | pooled net PnL still greater than 0 |

Rules around the test:

- Failing any criterion means the bot stays disabled. Parameters are **not** tuned on these folds.
- Passing means "worth a demo run under the Risk Engine", not "profitable".
- The result, including a failure, is recorded in `docs/strategies/trend_rider_results.md`.

## 12. Known failure modes

- **Chop:** repeated small losses when price oscillates around the channel; the cooldown and 3 ATR stop limit but do not remove this.
- **Late entries and give-back:** a 55-bar breakout enters after much of a move is done; the 20-bar exit returns part of the profit.
- **Gaps and fast moves** can fill the stop far from its level. The engine fills a gap-through at the open; live fills can be worse. The 2x max-loss rule exists for this.
- **Funding drag** on long trends is understated in the data.
- **Shared market beta:** BTC and ETH are highly correlated, so two simultaneous positions are close to one bet. Portfolio net exposure caps (Sprint 6) apply.
- **Regime change and small sample:** about 2.6 years of data covers few distinct regimes; a pass is weak evidence.
- **Single-venue data:** VST candles are simulated-environment data and may differ from production.
