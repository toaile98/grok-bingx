# Account model (Sprint 6)

Status: design for Sprint 6, implemented in `portfolio/ledger.py`, `portfolio/netting.py`,
`risk/engine.py`. Source rules: plan sections 4, 6, 7.3 and decisions D-2 (One-way), D-3 (virtual stops +
exchange stop on the net position), D-4 (capital = VST balance read once, 20% per bot).

## 1. Objects

| Object | Meaning |
|---|---|
| Virtual account | One per bot. Initial equity = `capital_fraction` (0.5, owner decision D-M7, 2026-12-03) x the bot's equal share (1/5) = 10% of the frozen VST balance; the other 50% is not allocated. `PortfolioConfig.bot_equities(total)` computes it. Holds realized PnL, fees paid, funding paid, and virtual positions. No rebalancing, no cross-bot borrowing. |
| Virtual position | One per (bot, symbol): side, quantity, average entry, **virtual stop**, risk budget at entry, fees and funding accumulated while open. |
| Exchange position | One per symbol (One-way mode). Always equals the **signed sum** of all virtual positions in that symbol. If it does not, new entries are blocked until reconciled (plan 7.3). |
| System residual | Small account that absorbs differences created by internal netting (section 3). It belongs to no bot. |

Equity of a virtual account = initial + realized PnL − fees − funding paid + unrealized PnL (at mark price).
Portfolio equity = sum of the virtual account equities. This is the denominator of every portfolio cap.

## 2. Rules for virtual positions

1. One position per bot per symbol. `max_positions_per_bot` limits the number of symbols.
2. **No pyramiding, no averaging down.** The Risk Engine rejects a new entry in a symbol the bot already holds. The ledger itself accepts a same-side fill, because one approved entry can fill in several partial fills; those fills average into the one position.
3. A fill that reduces a position can never exceed the bot's own quantity (no flip in one fill). Exits only reduce the originating bot's position.
4. A stop is mandatory at entry and must be on the loss side. A stop may only be **tightened**, never widened (`allow_widening_stop: false`).
5. Realized trade PnL = gross PnL − entry fee − exit fee − funding paid during the trade.
6. If a closed trade loses more than `max_loss_multiple` x its risk budget, a `RiskEvent` is raised and the bot is paused until a manual resume.

## 3. Netting and fill allocation (open decision "Fill allocation + internal netting")

Bots submit **signed quantity requests** per symbol (positive = buy, negative = sell). The Portfolio layer
nets them; the Order Manager (Sprint 7) sends only the net delta to the exchange.

Let `P` = sum of positive requests, `N` = sum of negative requests (absolute), `cross = min(P, N)`.

* The **crossed quantity** never reaches the exchange. It is filled internally at the reference price (the
  last mark at netting time), with the configured slippage applied **adversely to both sides**, and each bot
  is charged the normal taker fee on its own notional. Backtest and paper results are therefore not
  better because of netting.
* Only the bots on the larger side have an external part: `e_i = d_i - cross * d_i / larger_side_total`.
* The external part is allocated to the bots in proportion to `e_i` over the **cumulative exchange fill**
  `f` (so partial fills work and the function is idempotent): `a_i = f * e_i / X`, rounded **down** to the
  lot step, remainder to the largest requester, ties broken by sorted strategy id.
* External fills are priced at the exchange average fill price; the exchange fee actually paid is allocated
  in proportion to `a_i`.

Reconciliation identity (tested): for any set of requests, the sum of bot cash flows plus the system
residual equals the exchange cash flow. The residual is `2 * slippage * reference_price * cross` plus the
difference between the taker fees charged to bots and the fee the exchange actually charged. It is
reported, never credited to a bot.

**Funding** is linear in signed quantity, so each bot pays `rate * mark * signed_quantity` on its own
position (longs pay a positive rate). The sum over bots equals the exchange charge on the net position
exactly. No residual.

## 4. Exchange stop on the net position (decision D-3)

Per-bot stops are virtual (enforced by the app on each closed bar or tick). The exchange holds **one
protective stop per symbol on the net position** as a backstop for when the app is down or disconnected.

**Target rule.** For symbol `s`, with net signed quantity `n`:

* `n > 0` (net long): stop = the **lowest** (widest) virtual stop among bots holding a LONG in `s`.
* `n < 0` (net short): stop = the **highest** (widest) virtual stop among bots holding a SHORT in `s`.
* `n = 0`: no exchange stop.

Why the widest: the exchange stop must never fire before an app-side stop would. If the app is healthy,
every bot is exited by its own virtual stop first, and the exchange stop only sees the tail risk (app
down, gap). A tighter stop on the exchange would close other bots' positions early.

**Update rule.** Recompute the target after every event that changes virtual positions or stops (fill
allocated, bot exit, stop tightened). Compare with the stop currently on the exchange:

| Current vs target | Action |
|---|---|
| same | none |
| none vs target | place |
| different | **replace** with one atomic cancel-and-replace request (see below), then read the open orders back |
| exists, target none | cancel |

Because the target is "widest stop among bots still holding the net side", it can move wider when a bot
with the tighter stop exits. That is a recomputation, not a bot widening its own stop, and it is always
within the stop of a bot still holding the position.

Verified on VST in Sprint 9 (docs/vst_integration.md): **only one `closePosition` stop can exist per
position** (code 110406), so "place the new one first" is impossible. The replacement is a single
`cancelReplace` request, which on VST cancelled the old stop and created the new one, and which with a
stale order id changed nothing. The gateway does not trust the response: it reads the open orders and
accepts the replace only if exactly one stop exists and it is the new one. A failed placement, or any
other outcome, is "position unprotected": block entries in that symbol and alert.

Also observed: the exchange refuses a stop on the wrong side of the market (110411), so a stop cannot
be placed once the price has already crossed its level. The app's virtual stops must close such a
position; the exchange stop is only the backstop.

**Triggered exchange stop.** When the exchange stop fills, the exchange position in that symbol is flat, so
the ledger must become flat too. Rule: **close every virtual position in that symbol at the exchange fill
price**, each bot realizing its own PnL, the exchange fee allocated in proportion to quantity. Bots on the
opposite side whose own stop was not reached are also closed (the exchange cannot represent a partial
close of the net). Every bot that held that symbol gets a `RiskEvent` (`exchange_stop_triggered`), the
bots are paused, and manual review is required. This case means the app-side stop did not act, which is a
fault, not normal operation.

## 5. Risk Engine (plan section 6)

Entries go through `RiskEngine.evaluate_entry`; the result lists every check (pass or fail) for the audit
log. Fail-closed: any unknown or unavailable input rejects.

Order of checks for an entry:

1. System state: kill switch off, exchange state known, bot known and not paused, daily-loss halt not active.
2. Proposal: positive reference price, stop present and on the loss side, instrument rules available.
3. Position limits: bot below `max_positions_per_bot`; no existing position in that symbol (no pyramiding).
4. Sizing (`size_position`): risk budget, fees, slippage, lot step, minimum quantity and notional, leverage
   cap, worst-case loss within `max_loss_multiple`.
5. Bot leverage: bot gross notional after the trade <= `max_leverage` x bot equity.
6. Portfolio caps, as multiples of portfolio equity, **after** the trade:
   * gross = sum of absolute notional over all bots and symbols;
   * net = signed notional summed over all bots and symbols (absolute value);
   * symbol = absolute notional in the symbol summed over bots (gross per symbol, deliberately
     conservative: opposite bots in one symbol still count).
   If a cap would be exceeded, quantity is **reduced** to the room left (rounded down), then sizing limits
   are re-checked; if the reduced size breaks a minimum, the entry is rejected.
7. Drawdown and loss limits (evaluated by `RiskState.update`, enforced here):
   * daily loss: equity below `start_of_day_equity * (1 - daily_loss_limit)` halts new entries until the
     next UTC day;
   * bot drawdown: virtual equity below `high_water_mark * (1 - bot_drawdown_limit)` pauses that bot until
     manual resume;
   * portfolio drawdown: equity below `high_water_mark * (1 - portfolio_drawdown_kill_switch)` activates the
     **kill switch** until manual resume.

Exits (reduce-only) are always approved if they reduce the bot's own position, including when the kill
switch is on, a bot is paused or the exchange state is unknown: closing risk is never blocked by a risk
limit. The Order Manager still has to resolve unknown exchange state before sending.

The engine never changes a limit, never resumes itself, and never widens a stop.

## 6. Not covered here (later sprints)

* Exchange-side margin and available balance pre-check (needs live account data): Sprint 7 / 9.
* Funding buffer in the sizing cost estimate (plan 6.1 lists it; not configured yet).
* Correlation / sector exposure (plan 6.2): needs a documented lookback and threshold. Symbol
  concentration is the only concentration rule for now.
* Persistence of ledger state to the database and reconstruction after a restart: Sprint 7.
