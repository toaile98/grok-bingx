# VST integration (Sprint 9)

Scope: the BingX VST adapter that implements `ExchangeGateway` for the Order Manager, what was
verified on the real VST, and what is still open. Raw evidence: `docs/evidence/orders.json` and
`docs/evidence/orders_stops.json` (recorded by `scripts/verify_vst_orders.py`, 2026-12-02).

## 1. What was built

| Piece | File | Role |
|---|---|---|
| Trading client | `src/hedge_fund/exchange/bingx_vst_trading.py` | The only code that can send an order. Hardcoded (method, path) allowlist, fixed order shapes, writes off unless `permit_writes` is turned on. |
| Gateway | `src/hedge_fund/execution/bingx_gateway.py` | Implements `ExchangeGateway`: maps BingX results onto "rejected" or "unknown". |
| Fake exchange | `tests/execution/fake_bingx.py` | httpx handler used for offline tests through the real signing code. Its behaviour is split into OBSERVED and ASSUMED lists. |
| Contract tests | `tests/execution/test_gateway_contract.py` | The same behaviour checks run on the simulator and on the adapter. |
| Replay tests | `tests/execution/test_vst_recorded_responses.py` | The gateway reads the responses recorded from the real VST. |
| Verification script | `scripts/verify_vst_orders.py` | Places minimum-size BTC-USDT orders on VST and records every response. Needs `--i-approve-vst-demo-orders`. |

What the trading client can do: place a MARKET order (One-way, `positionSide=BOTH`, `reduceOnly` only
when true), place a `STOP_MARKET` with `closePosition=true`, move such a stop with `cancelReplace`
(`STOP_ON_FAILURE`), cancel by id, query an order, list open orders, list positions. It has no LIMIT
order, no attached stop-loss or take-profit, no leverage, margin-mode or position-mode call, no
close-all, no batch, no transfer and no VST balance call. Static safety tests check that the real order
path and the replace path are named in exactly one module, that the dangerous endpoint names appear
nowhere in `src/`, and that nothing inside the package turns writes on.

## 2. What the real VST did (observed)

| Question | Answer | Consequence |
|---|---|---|
| Client order id parameter | `clientOrderId` works and is echoed back; it is lower-cased by the exchange | Ids are validated lower case, at most 40 characters |
| Does the market order response carry the fill? | Yes: `status`, `executedQty`, `avgPrice`; **no commission** | The gateway still reads the order back, because the query carries `commission` |
| Fee on a query | `commission` is negative when paid, for example `-0.002993` on 6 USDT notional (0.05%) | Fee = absolute value; a filled order without a fee is "unknown", never guessed |
| Lookup of an unknown client id | code `109421`, message `order not exist` | Only that code **with** that message means "not found". `109421` alone can mean "cannot show this order in its state" (BingX docs), which stays "unknown" |
| Repeated client order id | code 0 and the **original order** comes back; no second order | Safe by itself, but the policy of never retrying blindly stays |
| Reduce-only larger than the position | **clipped** to the position and reported `FILLED` with `executedQty` below `origQty` | The Order Manager treats "FILLED but smaller than the order" as an anomaly and books nothing |
| Second `closePosition` stop beside the first | refused, code `110406` "Position SL order already exists" | Only one stop per position: "place the new one first" is impossible |
| `cancelReplace` of a stop | cancelled the old stop and created a new one (new order id); two moves in a row worked | `replace_stop` uses it and confirms by reading the open orders |
| `cancelReplace` with a stale order id | refused (code `109400`, "order not exist") and **nothing was placed** | `STOP_ON_FAILURE` does what the docs say. Note `109400` also makes the HTTP layer re-sync the clock and retry once, so the call is seen twice |
| Stop on the wrong side of the market | refused, code `110411` "Stop Loss price should be lower than the current price" | The exchange stop cannot be placed once the price already crossed it; the virtual stops must close the position |
| Does a `closePosition` stop resize with the position? | **No.** `origQty` stays what it was when placed, when the position grows and when it shrinks. The open-order row does echo `closePosition: "true"` | The Order Manager compares the stop quantity and replaces the stop when it differs from the net position |
| Stop identification | stops cannot carry a client order id; the open-order row has `type=STOP_MARKET`, `side=SELL`, `positionSide=LONG`, `stopPrice` as a string | `get_stop` reads open orders, `STOP_MARKET` only |
| Position rows in One-way mode | `positionSide` `LONG` or `SHORT`, `positionAmt` positive, `onlyOnePosition=true` | Net = signed sum; `BOTH` with a signed amount is also understood |
| Order id | large integer (`2128112757325697024`), only `orderId` is returned in queries | Kept as a string |
| Account leverage on BTC-USDT | 34x, cross margin (set on the account, not by this project) | The project never changes it (rule 11). The 10x limit is enforced by our own sizing, not by the exchange |

## 3. How failures are classified

| Situation | Result | Why |
|---|---|---|
| Request refused before it left the process (bad symbol, uppercase id, writes off) | rejected | Nothing was sent |
| BingX code other than the uncertain ones below | rejected | The exchange answered and said no |
| Codes `100500`, `101481`, `109500`, `110500` on a write | unknown | The order may exist |
| HTTP 5xx, timeout, connection error on a write | unknown | The order may exist |
| HTTP 4xx (including 429) on a write | rejected | Not executed |
| Any failure of a read | unknown | A failed read says nothing about the exchange |
| Order accepted but the read-back fails | unknown | It exists, its state is not known |
| Fill reported without a price, a filled order without a fee, a different client id in the answer | unknown | Not guessed |

A POST or DELETE is never retried by the HTTP layer. Reads are retried with backoff.

## 4. Stops

* `place_stop`: needs a position on the matching side; refuses if a stop already exists; sends
  `STOP_MARKET`, `closePosition=true`, `quantity` = the whole net position, `workingType=MARK_PRICE`.
* `replace_stop`: reads the open orders, requires exactly one stop equal to the one being replaced,
  sends one `cancelReplace`, then reads the open orders again. Success only if exactly one stop exists
  and it is the new one. If the old one is still alone it raises "did not happen". Anything else
  (no stop left, two stops) raises "position not protected as intended". The Order Manager then blocks
  entries in that symbol.
* The reply of a replace has code 0 even when nothing was replaced. Its fields are `cancelResult`,
  `cancelMsg`, `replaceResult`, `replaceMsg` (seen in the recorded successful replies, where both
  are `"true"`). `replace_stop` treats any reply where either result is not `"true"` as a refusal
  and keeps the exchange's message in the error. Seen on 2026-12-03: BTC-USDT SHORT stop replace
  raised "did not happen (no change)" with no exception, so the old stop stayed and the reply's
  reason was lost. The raw reply was not stored, so the exact reason is still unknown.
  Checked on VST on 2026-12-04 (`scripts/vst_short_replace_probe.py`, evidence
  `docs/evidence/stop_replace_short_probe.json`): a SHORT position (0.0001 BTC), its stop moved
  from 52214.4 to 52318.3 through `replace_stop`. Both results were `"true"`, the new stop had
  `positionSide: BOTH` and was read back at the new price, and the position was flat afterwards.
  So the replace of a SHORT stop with `BOTH` works, and the 2026-12-03 failure did not reproduce
  in this single run. Its cause remains unknown; the reply reason is now kept if it happens again.
  Ten more runs the same day (`docs/evidence/stop_replace_short_probe_run1.json` to `run10`): all
  ten replaced, both results `"true"`, read-back at the new price, flat at the end. Eleven of
  eleven in total; the failure has not happened again on VST.
* `get_stop`: more than one stop order is an error that needs an operator.
* `pop_stop_fill`: queries the remembered stop order id. The id is kept in memory only, so after a
  restart a stop that fired is not reported and the position check blocks the symbol (Sprint 10
  persists the id).

## 5. Still open

1. **How a fired stop is reported.** ANSWERED (stop-fill probe, `docs/evidence/stop_fill_probe.json`,
   2026-12-03): a fired stop is a new order (`orderId`) whose `triggerOrderId` is the id the stop was
   placed with. Querying the placed id returns the fired row: `status` FILLED, `executedQty` 0.0001,
   `avgPrice` (fill price, slightly below the stop price), `commission` negative (paid), `updateTime`,
   `reduceOnly` true, `closePosition` empty. `pop_stop_fill` parses that row (replay test in
   `tests/execution/test_stop_fill_probe.py`). The position went flat before the order showed FILLED:
   the first read after the flat position returned nothing, the next one returned the fill. The
   gateway keeps the stop id until a fill is seen, so the report is late, not lost. The Order Manager
   must keep reading after a flat position, not block on the first empty read. The probe's settle
   reads do this; the Order Manager's reconcile path has not been checked for it yet.
2. **Does a `closePosition` stop follow the position when it grows?** ANSWERED, NO (end-to-end run 1,
   `docs/evidence/e2e_run1_stop_does_not_follow.json`): after a second lot was bought the stop still
   showed `origQty` 0.0002 for a 0.0004 position, and it stayed 0.0004 after the position shrank to
   0.0002. The Order Manager used to replace a stop only when its price changed, so half of the
   position was unprotected. Fixed: `ExchangeStop` now carries `quantity` (not part of identity),
   `target_exchange_stop` sets it to the whole net position, `plan_stop_update` returns REPLACE when
   the price matches but the quantity does not, and `replace_stop` refuses a result whose quantity is
   not the position. Confirmed on VST by end-to-end run 2 (`docs/evidence/e2e_run2_after_fix.json`):
   the stop was 0.0004 after the position grew to 0.0004 and 0.0002 after it shrank to 0.0002, at an
   unchanged price (the replace is a `cancelReplace` with the same price and a new quantity).
3. **Reduce-only with no position.** Not tested (the simulator refuses, VST is unknown). The contract
   test only requires that the position stays flat.
4. **Fills of a market order arriving in several parts.** Every observed market order filled at once.
   Partial fills are exercised only in the simulator and the fake.
5. **Rate limits under load.** Not exercised: the run places a handful of orders with a 0.5 s spacing.

## 6a. End-to-end run of the Order Manager on VST

`scripts/vst_e2e_demo.py` runs the real Order Manager, Risk Engine and ledger over the VST gateway
with two virtual bots (50 VST each, so about 0.0002 BTC per entry; hard cap 0.0005 BTC per bot).
Steps: reconcile an empty book, bot A enters, bot B enters with the same stop (reads the stop's
quantity: this answers open item 2), both tighten the stop (`cancelReplace`), A exits, B exits,
reconcile, then compare exchange, ledger, order store and a ledger rebuilt from the store. Without
`--i-approve-vst-demo-orders` it is read-only (preflight, sizing, empty-book reconcile). The same
steps run offline against the fake in `tests/execution/test_e2e_script.py`, including the abort and
clean-up paths. Two live runs on 2026-12-02: run 1 found the stop-size gap (all other checks passed),
run 2 after the fix passed every check and ended flat. Raw results: `docs/evidence/e2e_run1_*.json`
and `e2e_run2_after_fix.json`.

## 6b. Stop-fill probe (built and tested offline, not yet run live)

`scripts/vst_stop_fill_probe.py` answers open item 1: how VST reports a protective stop that fires.
It buys 0.0001 BTC through the real gateway, places one `closePosition` stop 0.1% below the market
(`--distance`, allowed 0.05% to 0.5%), and polls every 10 s for up to 15 min (`--wait`, max 30 min).
The gateway's `pop_stop_fill` is the reading under test; the raw position, open orders and the stop
order by its exchange id are recorded beside it. Outcomes: `fired_reported`, `fired_not_reported`
(position flat but no fill reported: the gap stays open), `not_fired` (cancelled and closed). The
clean-up always runs. Without `--i-approve-vst-demo-orders` it is read-only. It cannot force a fill:
a stop fires only when the price trades through it, so the wait may end with `not_fired`.
The same branches run offline in `tests/execution/test_stop_fill_probe.py` against the fake.

Live run 1 (2026-12-03, default settings, approved): the stop was at 59312.7 and fired; the position
went flat at poll 62 (about 10 min). The first read after the flat position was empty, so that run
labelled the outcome `fired_not_reported`. The raw record (`stop_by_id`, the fired row) shows the
fill, and the second read returned it. The probe now keeps reading after a flat position (up to six
settle reads, field `late_reads`) before calling a fill unreported. That run's JSON predates the
settle reads; it is kept as recorded.

## 6. Running the verification again

```
python scripts/verify_vst_orders.py                    # preflight only, places nothing
python scripts/verify_vst_orders.py --basic --i-approve-vst-demo-orders --out docs/evidence/x.json
```

Preflight aborts unless the account is in One-way mode and BTC-USDT has no position and no open
order. The script only touches BTC-USDT at 0.0001 BTC (about 6 VST per lot), always cancels the stops
it created and closes what it opened with reduce-only orders, and ends by checking BTC-USDT is flat.
