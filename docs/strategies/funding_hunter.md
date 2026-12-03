# Funding Hunter - Strategy Specification

- **Owner authorisation (2026-12-03, D-M9):** the owner resolved blocker B1 as perp-only and chose to run this bot in the one-week VST run anyway. It is implemented as written in this spec (`src/hedge_fund/bots/funding_hunter/strategy.py`) and is **unvalidated**: no backtest, B2 (VST funding history is incomplete) is not solved. The code does not check the 90-day coverage rule of section 2; it only enters when the last three settlements are present, exactly 8 hours apart and the newest is less than 8 hours old, so missing funding data means no entry. Cooldown state is in memory and resets when the process restarts.
- **Version:** 0.1.0 (DRAFT, not reviewed)
- **Status:** PROPOSED and **BLOCKED**. Not approved. No backtest has been run. Two blockers must be cleared before any backtest result can count (section 11): the decision on perp-only versus delta-neutral, and funding history coverage.
- **Pre-registration:** the parameters and criteria must be fixed at approval, before any Funding Hunter backtest.
- **Not a promise of profit.**

## 1. Purpose and market regime

Take a directional perpetual position when the funding rate is extreme enough that the expected funding received over a short holding period is larger than the costs and the expected adverse price move. It is expected to work when a crowded side pays a high rate and price is not moving against the position. It fails when price moves against the position by more than the funding earned, which happens often in strong trends.

**Important:** this bot is **directional**. It is not funding arbitrage. Without a hedge leg (spot or an opposite perpetual on another account), the price risk is fully open. That is why the net-benefit gate in section 4 exists, and why the extreme funding rate alone is never an entry signal (plan section 5).

## 2. Eligible symbols and exclusions

- Initial universe: `BTC-USDT`, `ETH-USDT`.
- Required: contract `status == 1`, `apiStateOpen` true, at least 90 days of funding history with at least 90% of 8-hour settlements present.
- Excluded: any symbol failing those checks, and any symbol the Risk Engine has blocked.

## 3. Data inputs and timeframe

- Signal timeframe: 1h closed bars (price).
- Funding: settlement rates at 00:00, 08:00 and 16:00 UTC, using only settlements that have happened at or before bar `i`.
- No volume, order book or open-interest input in v0.1.

## 4. Entry conditions (exact)

Parameters (fixed): `FUNDING_MIN = 0.0005` (0.05% per 8h), `PERSIST = 3` settlements, `HORIZON_SETTLEMENTS = 3` (24 hours), `ROUND_TRIP_COST = 0.002` (see section 10), `K_ADVERSE = 0.5`, `SMA_PERIOD = 50`, `ATR_PERIOD = 14`.

Definitions at bar `i`: `f_avg` is the mean of the last 3 settlement rates; `ATR_pct = ATR14[i] / close[i]`; `ADVERSE = K_ADVERSE * ATR_pct * sqrt(24)` (an assumed adverse move over 24 hours).

**Short entry** (longs pay, we receive) at the close of bar `i`, when flat, if all hold:

1. **Persistent crowding:** each of the last 3 settlement rates is `>= FUNDING_MIN`.
2. **Net-benefit gate:** `HORIZON_SETTLEMENTS * f_avg - ROUND_TRIP_COST - ADVERSE >= 0`.
3. **Not against the trend:** `close[i] < SMA50[i]`.

**Long entry** is the mirror: each of the last 3 rates `<= -FUNDING_MIN`; `-HORIZON_SETTLEMENTS * f_avg - ROUND_TRIP_COST - ADVERSE >= 0`; `close[i] > SMA50[i]`.

Only one position at a time. The order executes at the next bar's open.

## 5. Exit conditions

Parameters (fixed): `EXIT_FUNDING = 0.0001`, `MAX_HOLD_BARS = 72`.

Exit at the next open if, at the close of bar `i`, any holds:

- **Funding faded:** the sign-adjusted `f_avg` (positive when we are short, negative when long) is below `EXIT_FUNDING`.
- **Trend turned against us:** for a short, `close[i] > SMA50[i]`; for a long, `close[i] < SMA50[i]`.
- **Time exit:** held for `MAX_HOLD_BARS` (72 hours) or more.

## 6. Stop-loss and invalidation

- Initial stop at the decision: short `close[i] + 2.5 * ATR14[i]`; long `close[i] - 2.5 * ATR14[i]`. Fixed.
- Mandatory; on the loss side of the entry.
- Virtual per-bot stop plus the exchange stop on the net position (D-3).

## 7. Position sizing interface

As in Dip Buyer: direction and stop only; quantity from `size_position`, 1% risk budget, derived leverage capped at 10x. The strategy never chooses leverage.

## 8. Cooldown and maximum holding period

- Cooldown after any exit: 8 bars (8 hours).
- Maximum holding: 72 bars (section 5).

## 9. Conditions that prohibit trading

No entry when any holds:

- fewer than 3 settlements available for the current bar;
- any of the last 3 settlement rates missing or older than 8 hours;
- `ATR14[i] <= 0`; fewer than 50 closed bars of history;
- stop distance above 8%;
- the bot is paused by the Risk Engine, or the kill switch is active.

## 10. Fees, funding and slippage assumptions

- Round trip: taker fee 0.05% per side (VST BTC-USDT) = 0.10%, plus slippage 5 bps per side = 0.10%. Total `ROUND_TRIP_COST = 0.20%`. Stress at 10 bps per side.
- Funding received during the holding period comes from the historical settlements, not the forecast. Using the observed settlements inside the test is allowed, but the **entry decision** may only use settlements already known at bar `i`.
- `K_ADVERSE = 0.5` is an assumption, not a measurement. It is a parameter to be fixed at approval.

## 11. Backtest acceptance criteria (proposed, to be pre-registered at approval)

**Blockers before any run:**

- **B1 - Perp-only or delta-neutral?** This spec is written for perp-only (directional). A delta-neutral version needs a spot or opposite-leg execution path that the system does not have. Decision required from the operator.
- **B2 - Funding coverage.** VST funding history is incomplete (51 settlements in 30 days against about 90 expected; `docs/api_verification.md`). Results are *provisional* below 90% coverage. The bot's central signal depends on funding, so a backtest on incomplete data cannot pass.

Method (once unblocked): walk-forward over 1h prices with 8h funding settlements, 6 folds, 800 warm-up bars, 1% risk, parameters unchanged, pooled over both symbols.

| # | Criterion | Threshold |
|---|---|---|
| A1 | Total trades | at least 30 |
| A2 | Pooled net PnL after fees, slippage and funding | greater than 0 |
| A3 | Pooled profit factor | at least 1.3 |
| A4 | Profitable folds | at least 50% |
| A5 | Worst fold max drawdown | at most 8% |
| A6 | Net PnL without the single best trade | greater than 0 |
| A7 | Stress: slippage 10 bps | pooled net PnL still greater than 0 |
| A8 | Stress: funding reduced by 50% on every settlement | pooled net PnL still greater than 0 |
| A9 | Funding coverage in the test period | at least 90% of settlements present (else provisional, cannot pass) |
| A10 | Net PnL of the price component alone (funding excluded) | reported, not a pass condition, but shows whether funding is the source of the result |

## 12. Known failure modes

- **Directional loss:** a crowded side keeps paying while price trends against us; funding earned is smaller than the move.
- **Funding flips sign** shortly after entry; the funding exit closes the trade, often at a loss.
- **Settlement timing:** rates are known only after settlement; the entry may happen on a rate that changes at the next settlement.
- **Stale or wrong funding data** makes the net-benefit gate meaningless; this is why B2 blocks the spec.
- **Shared beta** between BTC and ETH, and with other bots.
- **Assumed inputs:** `K_ADVERSE` and the cost figures drive the gate; a bad assumption decides every trade.
