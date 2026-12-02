# Order Manager (Sprint 7)

Implements plan section 7. Code: `execution/states.py`, `gateway.py`, `simulator.py`, `store.py`,
`order_manager.py`. Schema: migration `0002_order_manager`. Netting and stop rules:
`docs/account_model.md`.

## 1. Scope

In: the order state machine, persistence before sending, idempotent fill handling, reconciliation after
timeouts, netting and allocation of fills to bots, the exchange stop on the net position, rebuilding
bot positions from persisted fills.

Out (later sprints): the BingX VST adapter that implements `ExchangeGateway` (Sprint 9), the kill-switch
workflow that cancels orders and decides what to do with positions (Sprint 10), persistence of funding
payments and stop moves (Sprint 10), limit orders (not planned for the MVP).

Nothing in this sprint can reach an exchange. The only implementation of `ExchangeGateway` is the
in-memory `SimulatedExchange`. The protocol has no transfer or withdrawal method, no leverage, margin
mode or position-mode setter, and only one order type: market.

## 2. Flow of one batch

A batch is the set of risk-approved requests of several bots for ONE symbol.

1. `BotRequest` cannot be constructed without an approved Risk Engine decision, and cannot exceed the
   approved quantity. An entry needs a stop and a positive risk budget.
2. The manager nets the requests (`plan_netting`): an internal cross plus at most one external order.
3. The order row and the per-bot requests are committed (state `CREATED`). This is the idempotency
   key. The client order id is `hf-<ms>-<sequence>`, always under 40 characters.
4. `VALIDATING`: the manager re-checks, independently of the Risk Engine (defence in depth):
   exchange state known, kill switch off, bot not paused, symbol not blocked, no unresolved order in the
   symbol, exits are reduce-only and belong to the bot, the net order is above the exchange minimum.
   Entries are subject to the first four checks; exits are not blocked by them.
   Failure: `REJECTED`, with the reasons in the audit trail. Nothing was sent, nothing was booked.
5. `APPROVED`: the internal cross is applied to the ledger at the reference price with adverse slippage and
   the taker fee, and persisted together with the transition.
6. A batch that nets to zero goes `APPROVED -> FILLED` without touching the exchange.
7. Otherwise `SUBMITTED` is committed first, then the market order is sent (`reduce_only` is set when the
   net order only reduces the existing net position, so it can never flip it).
8. The result decides the next state: rejected by the exchange -> `REJECTED`; timeout -> `UNKNOWN`;
   otherwise the reported state is applied (section 4).
9. The exchange stop on the net position is synchronized (`account_model.md` section 4).

An internal cross stays valid even if the external leg is rejected or cancelled: the bots that crossed
have equal and opposite positions, so the books still match the exchange net.

## 3. States and transitions

```
CREATED -> VALIDATING -> REJECTED | APPROVED
APPROVED -> SUBMITTED | FILLED (nets to zero) | CANCELED (recovery only)
SUBMITTED -> ACKNOWLEDGED | PARTIALLY_FILLED | FILLED | CANCELED | REJECTED | UNKNOWN
ACKNOWLEDGED, PARTIALLY_FILLED -> PARTIALLY_FILLED | FILLED | CANCELED | UNKNOWN
UNKNOWN -> RECONCILING
RECONCILING -> ACKNOWLEDGED | PARTIALLY_FILLED | FILLED | CANCELED | REJECTED | UNKNOWN
REJECTED, FILLED, CANCELED are terminal.
```

Every change goes through one function that rejects anything else, and writes an audit event in the same
transaction. `UNKNOWN` can only go to `RECONCILING`; it can never jump to `FILLED`.

## 4. Applying what the exchange reports

The exchange reports CUMULATIVE state (filled quantity, average price, fee). The manager compares it with
what it already booked and applies only the increment:

* a decrease in filled quantity or fee, a fill above the order quantity, or a status that contradicts the
  quantity is an **anomaly**: nothing is applied, the symbol gets an `anomaly` block and the exchange state
  becomes unknown. Only an operator clears it (`clear_anomaly`, with a name and a reason);
* the increment is split across the bots that still have capacity (`allocate_increment`): proportional,
  rounded down to the lot step, remainder one lot at a time to the largest remaining capacity, ties to the
  lowest id. It never exceeds a bot's capacity and never takes quantity back, so repeating a query is safe;
* the fill price of the increment is derived from the change in cumulative value; the fee increment is split
  in proportion to the quantity allocated;
* the ledger is updated first (it refuses corrupting fills), then the allocation rows and the state change
  are committed in one transaction.

`TERMINAL` with some fill becomes `CANCELED` and keeps the fills it already had.

## 5. Unknown outcomes (timeouts)

* A timeout on submit moves the order to `UNKNOWN`. It is **never** retried and nothing is booked.
* While an order is unresolved in a symbol, further batches in that symbol are rejected.
* `reconcile()` queries by client order id: `UNKNOWN -> RECONCILING -> (reported state)`. If the exchange
  says "not found", the order returns to `UNKNOWN` and the attempt is counted. After
  `max_not_found_attempts` (3) it becomes `REJECTED`: it never reached the exchange. If a hidden fill did
  exist, the position check below still catches it and blocks entries.
* A timeout on a query leaves the order `UNKNOWN`.

## 6. Reconciliation of positions

After resolving orders, for each symbol without an order in flight the exchange net position is compared
with the signed sum of the bots' virtual positions:

* equal: any position block is lifted and the exchange stop is synchronized;
* exchange flat and a stop fill is available whose quantity equals the ledger net: the stop fired while the
  app was away. All bots in the symbol are flattened at that price, every bot involved is paused and a
  `RiskEvent` is raised (`account_model.md` section 4). Recorded as a synthetic order `hfs-...`;
* anything else: a `position` block (entries refused) and a difference in the report.

`exchange_state_known` is set true only when the report is clean, nothing is in flight and no anomaly
block exists. Every run is stored in `reconciliation_runs`.

## 7. Exchange stop (D-3)

`sync_exchange_stop(symbol)` computes the target (widest same-side virtual stop), reads the stop from the
exchange, and acts: place, replace, cancel, or nothing. `replace_stop` is the gateway's job; on VST it is one
cancel-and-replace request confirmed by reading the open orders (see `docs/vst_integration.md`). If the
stop cannot be placed or replaced, the symbol gets a `stop` block (entries refused, exits allowed) until a
later sync succeeds.

## 8. Restart

`recover()` settles orders that never left the process (`CREATED`/`VALIDATING` -> `REJECTED`, `APPROVED` ->
`CANCELED`, `SUBMITTED` -> `UNKNOWN`) and sets the exchange state to unknown. `rebuild_ledger()` replays all
persisted allocations in order to rebuild bot positions, fees and realized PnL. Startup must then run
`reconcile()` before any entry is possible.

Not rebuilt yet: funding payments and stop moves (not persisted). Until Sprint 10 a restart loses funding
accrued on open positions; this is flagged, not hidden.

## 9. What is NOT verified against a real exchange

Sprint 9 checked most of what the simulator had assumed against the real VST; the results are in
`docs/vst_integration.md` and `docs/evidence/`. What is still unverified: how a fired stop is reported
(the exchange will not let us fire one on purpose), and whether a `closePosition` stop follows the position
when it grows. The behaviours that differed from the simulator are listed in that document; two matter
here: a reduce-only order larger than the position is clipped and still reported FILLED (the manager
treats a fill smaller than the order with status FILLED as an anomaly), and a repeated client order id
returns the original order instead of being refused.
