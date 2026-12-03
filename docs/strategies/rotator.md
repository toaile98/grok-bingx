# Rotator - Strategy Specification

- **Owner authorisation (2026-12-03, D-M9):** the owner chose to run this bot in the one-week VST run anyway. It is implemented as written in this spec (`src/hedge_fund/bots/rotator/strategy.py`, portfolio-level `decide`) and is **unvalidated**: no backtest, no survivorship control. The owner limited the run to BTC-USDT and ETH-USDT, but the spec needs at least 3 eligible symbols (section 9), so the Rotator **cannot open a position in this run**; it only evaluates daily and would exit a holding. Position size always comes from the Risk Engine, never from the bot.
- **Version:** 0.1.0 (DRAFT, not reviewed)
- **Status:** PROPOSED and **BLOCKED**. Not approved. No backtest has been run. Blockers are in section 11: the engine is single-instrument, and the universe history has survivorship limits.
- **Pre-registration:** parameters and criteria are fixed at approval, before any Rotator backtest.
- **Not a promise of profit.**

## 1. Purpose and market regime

Hold the few assets with the strongest medium-term momentum among a defined liquid universe, and rebalance on a fixed schedule. It works in trending markets where leaders keep leading, and loses when leadership rotates quickly (whipsaw in rankings) or when the whole market falls.

It is a **portfolio-level** strategy (plan section 5): its decisions are a ranking and a schedule, not a single-symbol signal. It differs from Trend Rider and Dip Buyer because it holds several assets, rebalances weekly, and uses daily bars.

## 2. Eligible symbols and exclusions

- Universe: USDT-M perpetual contracts with `status == 1`, `apiStateOpen` true, at least 250 closed daily bars of history.
- Liquidity filter: average daily quote volume over the last 30 days at least **50,000,000 USDT** (proposed threshold, to be confirmed against the data before approval).
- Excluded: symbols blocked by the Risk Engine; symbols with a missing daily bar in the last 30 days; the stablecoin-like or wrapped assets to be listed explicitly at approval.
- The universe is a **snapshot at each rebalance** from the contract list available at that time. A survivorship caveat applies (section 11).

## 3. Data inputs and timeframe

- Daily closed bars for every universe symbol.
- Daily bars close at 00:00 UTC. A decision at a rebalance uses only bars closed at or before that time.
- No funding, open interest or order book input in v0.1.

## 4. Entry conditions (exact)

Parameters (fixed): `LOOKBACK = 90` days, `SMA_PERIOD = 50`, `TOP_N = 3`, `HYSTERESIS_N = 6`, `REBALANCE_EVERY = 7` days, `ATR_PERIOD = 20`, `MARKET_SMA = 200` (on BTC-USDT daily).

Definitions at rebalance day `t` (daily bar index): `R90[s] = close[t] / close[t-90] - 1` for symbol `s`; `SMA50[s]` is the mean of the last 50 daily closes.

**Eligible for ranking:** `close[t] > SMA50[t]` and `R90 > 0`.

**Risk-on gate:** new entries are allowed only if `BTC-USDT close[t] > SMA200` (daily). If the gate is off, no new entries; existing positions follow section 5.

**Rebalance (every 7 days, at the 00:00 UTC bar):**

1. Rank eligible symbols by `R90`, highest first.
2. Target set = the top `TOP_N = 3`.
3. **Hysteresis:** a currently held symbol stays in the portfolio if it is still in the top `HYSTERESIS_N = 6`. This limits churn.
4. Buy each target not held, when the gate is on, at the next daily open. Equal target notional: `bot_equity / TOP_N` (no leverage beyond 1x on notional).

Only one position per symbol. No pyramiding.

## 5. Exit conditions

A position is exited at the next open when, at a rebalance or daily check:

- **Rotated out:** at a rebalance, the symbol is outside the top `HYSTERESIS_N` (section 4 item 3).
- **Trend lost:** `close[t] < SMA50[t]` at a daily check (checked every day, not only at rebalances).
- **Stop:** section 6.

## 6. Stop-loss and invalidation

- Initial stop per position at entry: `close - 3 * ATR20`. Fixed; not trailing.
- Mandatory; on the loss side of the entry.
- Virtual per-bot stop per symbol, plus the exchange stop on each net position (D-3).
- Stop distances above 20% are not allowed; such a symbol is skipped.

## 7. Position sizing interface

Rotator sizes by target notional (`bot_equity / TOP_N`), not by the 1% risk rule alone. The Risk Engine still approves every order and checks the per-trade loss against the stop, the bot drawdown limit, and the portfolio caps (gross 5.0, net 3.0, symbol 2.0). **This sizing rule differs from the other bots and must be reviewed at approval.** The strategy never chooses leverage.

## 8. Cooldown and maximum holding period

- After an exit, a symbol cannot re-enter for 14 days (2 rebalances).
- No maximum holding period; exits come from sections 5 and 6.

## 9. Conditions that prohibit trading

No new entry when any holds:

- fewer than 3 eligible symbols at the rebalance (the bot holds what it has and waits);
- BTC-USDT daily `close <= SMA200` (risk-on gate off);
- a symbol with a missing daily bar in the last 30 days;
- a required daily bar is stale (the data layer reports it);
- the bot is paused by the Risk Engine, or the kill switch is active.

## 10. Fees, funding and slippage assumptions

- Taker fee 0.05% per side (VST BTC-USDT; other symbols use their own contract fee).
- Slippage 5 bps per side (assumption); stress at 10 bps. Lower liquidity symbols need a separate slippage check.
- Funding: held positions pay or receive funding on each settlement; VST funding history is incomplete (`docs/api_verification.md`), so this is understated. Synthetic funding sensitivity 0.01% per 8h (longs pay).

## 11. Backtest acceptance criteria (proposed, to be pre-registered at approval)

**Blockers before any run:**

- **B1 - Engine.** The backtest engine (`backtesting/engine.py`) runs one instrument. A portfolio run that rebalances across a universe does not exist yet and must be built and reviewed first.
- **B2 - Survivorship.** The contract list only shows contracts that exist today. Delisted symbols are invisible, so the backtest is biased toward survivors. The result is labelled *biased* until this is addressed, and cannot pass as evidence on its own.
- **B3 - Universe data.** Daily history for the whole eligible universe must be downloaded and validated. The liquidity threshold must be checked against that data.

Method (once unblocked): walk-forward over daily data, 6 folds, 250 warm-up daily bars, fresh strategy and fresh equity per fold, parameters unchanged.

| # | Criterion | Threshold |
|---|---|---|
| A1 | Total rebalances with at least one trade | at least 30 |
| A2 | Net PnL after fees and slippage | greater than 0 |
| A3 | Profit factor | at least 1.3 |
| A4 | Profitable folds | at least 50% |
| A5 | Worst fold max drawdown | at most 8% |
| A6 | Net PnL without the single best position | greater than 0 |
| A7 | Stress: slippage 10 bps | net PnL still greater than 0 |
| A8 | Stress: synthetic funding 0.01% per 8h | net PnL still greater than 0 |
| A9 | Benchmark: equal-weight of the universe and BTC buy-and-hold | Rotator must beat both on net PnL in the pooled result, else it has no reason to exist |

## 12. Known failure modes

- **Ranking whipsaw:** leadership changes faster than the 7-day schedule; hysteresis limits but does not remove this.
- **Market-wide drawdown:** all universe members fall together; the BTC gate only reduces new entries, it does not exit existing ones quickly.
- **Illiquid symbols:** the threshold may admit symbols where the stop fills far from its level.
- **Survivorship bias** (B2): the historical universe is missing the coins that failed, which flatters momentum results.
- **Concentration:** three positions with high correlation are close to one bet; the portfolio caps apply.
- **Sizing rule** (section 7) is a deliberate departure from the 1% rule and needs careful review.
