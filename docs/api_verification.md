# BingX API Verification Record (Sprint 2)

- **Date checked:** 2026-12-02 (UTC+7 local date; server time confirmed 2026-12-02 ~09:07 UTC)
- **Environment:** BingX Production Simulated (VST), USDT-M Perpetual Futures
- **Primary VST host:** `https://open-api-vst.bingx.com`
- **Scope of this record:** what was verified, how, and what still needs a VST API key.

## 1. Sources

| # | Source | Used for | Notes |
|---|---|---|---|
| S1 | `https://github.com/BingX-API/api-ai-skills/blob/main/skills/swap-trade/api-reference.md` (raw form used) | Trade endpoints, position mode, error codes | Official BingX-API organisation repo. Fetched 2026-12-02. |
| S2 | `.../skills/swap-account/api-reference.md` | Balance, positions, income, commission | Same repo. |
| S3 | `.../skills/swap-market/api-reference.md` | Contracts, klines, funding, ticker, server time | Same repo. |
| S4 | `.../skills/swap-trade/SKILL.md` | Domain/fallback policy (`.com` primary, `.pro` fallback), prod-vst rules | Same repo. |
| S5 | `https://bingx-api.github.io/docs-v3/` | Primary docs site | **Returned empty content** to the fetch tool on 2026-12-02. Cross-check manually in a browser before relying on any parameter. |
| S6 | Live GET requests to the VST host (public endpoints only, no key) | Confirms response shape and values | See section 3. |

The `references/authentication.md` and `references/base-urls.md` pages referenced by S1 returned 404 on the raw path. The signing rules below are taken from the TypeScript example in S4 and are **not yet verified against the server**.

## 2. Environment and host policy

| Item | Finding | Status |
|---|---|---|
| VST primary host | `https://open-api-vst.bingx.com` | Verified live (HTTP 200) |
| VST fallback host | `https://open-api-vst.bingx.pro` documented in S4 as fallback for GET network/timeout errors only; writes use primary once | Reachable (HTTP 200 on server time). **Not allowlisted** in code, see decision D-1 |
| Production host | `https://open-api.bingx.com` | Never used, not in code (guarded by tests) |
| Environment naming | S4 calls VST `prod-vst` ("Production Simulated"). Our `BINGX_ENV=vst` maps to it | Consistent |

## 3. Endpoint verification matrix

Legend: **LIVE-OK** = called against the VST host on 2026-12-02 and parsed by our client. **DOC** = documented in S1-S3 only. **KEY** = needs a VST API key (not yet done).

| Endpoint | Method | Auth | Status | Evidence / notes |
|---|---|---|---|---|
| `/openApi/swap/v2/server/time` | GET | none | LIVE-OK | `serverTime` ms, fixture `server_time.json` |
| `/openApi/swap/v2/quote/contracts` | GET | none | LIVE-OK | 1,263 contracts, 906 `status=1`; fixture `contracts_btc_usdt.json` |
| `/openApi/swap/v3/quote/klines` | GET | none | LIVE-OK | Fixture `klines_btc_usdt_1h.json`. Param `interval` (`1m`..`1d`). Newest first. Max 1,000 bars. `startTime`/`endTime` honored (verified: 24 bars for one day). Used by Sprint 3 downloads |
| `/openApi/swap/v2/quote/fundingRate` | GET | none | LIVE-OK | Fixture `funding_rate_btc_usdt.json` |
| `/openApi/swap/v2/quote/ticker` | GET | none | LIVE-OK | Fixture `ticker_btc_usdt.json` |
| `/openApi/swap/v1/tradingRules` | GET | none (needs `timestamp`) | LIVE-OK | BTC-USDT: `minSizeCoin` 0.0001, `minSizeUsd` 2.0, `maxNumOrder` 200, buy price band 0.2x to 1.1x, sell band 0.9x to 5x. Consistent with contracts `tradeMinUSDT` 2 |
| `/openApi/swap/v2/quote/depth`, `bookTicker`, `openInterest`, `premiumIndex` | GET | none | DOC | Not needed for Sprint 3 yet |
| `/openApi/swap/v3/user/balance` | GET | HMAC | KEY | Fields: `balance`, `equity`, `availableMargin`, `usedMargin`, `unrealizedProfit`. Rate limit 5/s |
| `/openApi/swap/v2/user/positions` | GET | HMAC | KEY | `positionSide` LONG/SHORT, `positionAmt`, `avgPrice`, `liquidationPrice`. Rate limit 10/s |
| `/openApi/swap/v1/positionSide/dual` | GET | HMAC | KEY | `dualSidePosition` true = Hedge, false = One-way. Rate limit 2/s |
| `/openApi/swap/v1/positionSide/dual` | POST | HMAC | KEY (write) | Fails with `104103` if any position or pending order exists. **Never called by the bot** |
| `/openApi/swap/v2/trade/order/test` | POST | HMAC | LIVE-OK (write-free) | Signed BUY LIMIT BTC-USDT at 0.5x last, qty 0.0001: accepted (`code 0`). Open orders and positions unchanged before and after. Response echoes an `orderId` but the order does not exist (not in `openOrders`). Validation is weaker than the real endpoint, per the docs |
| `/openApi/swap/v2/trade/openOrders` | GET | HMAC | LIVE-OK | Returns `{"orders": [...]}` on VST (docs describe a bare array). Client normalises both. Rate limit 5/s |
| `/openApi/swap/v2/trade/order` | POST | HMAC | DOC (write) | `positionSide` required (`BOTH` in One-way). `reduceOnly` only in One-way. `clientOrderID` must be unique (`101481`). Not called in Sprint 2 |
| `/openApi/swap/v2/trade/leverage` | GET/POST | HMAC | DOC (write) | POST sets leverage. **Never changed automatically by a strategy** (plan rule 11) |
| `/openApi/swap/v2/user/income` | GET | HMAC | DOC | Funding/fee history, 7-day default window, 3-month retention |
| `/openApi/swap/v2/user/commissionRate` | GET | HMAC | DOC | Account-level maker/taker rates. Compare with contract fee rates |
| `/openApi/swap/v2/trade/getVst` | POST | HMAC | DOC (**funds-related write**) | Applies for or adjusts the VST balance (`adjustType` 0 increase / 1 decrease). **Must never be called by the application.** Operator uses the BingX UI |

## 4. Contract facts observed on VST (BTC-USDT, 2026-12-02)

| Field | Value |
|---|---|
| `contractId` / `size` | `100` / `0.0001` BTC |
| `tradeMinQuantity` | `0.0001` BTC |
| `tradeMinUSDT` (minimum notional) | `2` USDT |
| `quantityPrecision` / `pricePrecision` | `4` / `1` |
| `makerFeeRate` / `takerFeeRate` | `0.0002` / `0.0005` |
| `apiStateOpen` / `apiStateClose` | `"true"` / `"true"` |
| `status` | `1` (active) |

Across all 1,263 VST USDT-M contracts, `tradeMinUSDT` is **2 USDT for every contract**. Sampled majors (ETH, SOL, XRP, DOGE, BNB) also have `tradeMinUSDT = 2`.

**Correction to earlier analysis:** the first review said the minimum order notional was "a few to about 10 USDT". On VST the API reports **2 USDT** for every contract. The sizing conflict with the 1% risk budget is therefore much smaller on VST than first estimated. Production values and the `tradingRules.minSizeUsd` field still need checking in Sprint 2 with a key before any conclusion is applied to live-like assumptions.

## 5. Error codes relevant to this design

| Code | Meaning | Design response |
|---|---|---|
| `100001` | Signature verification failed | Log (redacted), do not retry blindly |
| `100004` | Key lacks trading permission | Fail closed; check key permissions |
| `100410` | Rate limit exceeded | Backoff, shared limiter (plan 8.4) |
| `100413` | API key missing or incorrect | Block signed calls |
| `100419` | IP not in whitelist | Block signed calls |
| `100421` | Timestamp mismatch | **Verified live** (local clock 60 s behind). `SignedHTTP` re-syncs the exchange clock offset and retries once |
| `101204` / `101206` | Insufficient margin / balance | Reject intent, risk event |
| `101400` | Parameter validation failed (amount below min, TP/SL mismatch, duplicate client ID) | Reject intent |
| `101415` | Pair suspended from opening | Block entries on that symbol |
| `101481` | Duplicate `clientOrderID` | Treat as "already submitted": **reconcile before any retry** (plan rule 8/9) |
| `104103` | Cannot switch position mode with open positions/orders | Never auto-switch (plan 2.4) |
| `109400` | Invalid parameters (symbol format, mode mismatch) | Reject, log |
| `109421` | Order lookup failed for its current state | Do **not** infer fill or cancel from this code alone |
| `109425` | Pair not found or unsupported | Refresh contract list |
| `110400` | Order parameters do not meet requirements | Reject intent |

Observed live: a request missing `timestamp` returns `{"code":109400,"msg":"Invalid parameters, err timestamp: This field is required."}`. The client maps any non-zero `code` to `BingXAPIError`.

## 6. Signing (verified against the VST server, 2026-12-02)

Verified: signed GETs return `code 0`; wrong secret gives `100001`; missing key gives `100413`; a signed POST to the test endpoint with parameters in the query string is accepted (no form body needed); `recvWindow=5000` is accepted. Rules as originally taken from S4:

From S4 (TypeScript reference):
1. Build params, add `timestamp` (ms). Optional `recvWindow` (max 5000).
2. Sort keys alphabetically, join as `k=v&...` (objects as JSON strings).
3. `signature = HMAC_SHA256(secret, querystring)`, lowercase hex.
4. Send `X-BX-APIKEY` header. GET: signature in query. POST: body is the signed form string with `Content-Type: application/x-www-form-urlencoded`.
5. Reject any value containing `& = ? # \r \n` before signing.
6. Keep the timestamp fresh; regenerate it and the signature after any change.

**Verification plan:** sign one read-only request (`/openApi/swap/v3/user/balance`) with the VST key and confirm HTTP 200 with `code: 0`. Expected failures to test deliberately: wrong secret (`100001`), missing key (`100413`).

## 7. Decisions opened by this sprint

| ID | Question | Recommendation | Owner |
|---|---|---|---|
| **D-1** | Allowlist `open-api-vst.bingx.pro` as a GET-only fallback? | **DECIDED 2026-12-02: OFF.** Only `open-api-vst.bingx.com` is allowed. Enabling `.pro` later needs a new decision, GET-only, and a test proving writes never use it | Owner (decided) |
| **D-2** | Position mode: One-way or Hedge? | **DECIDED 2026-12-02: One-way** (`dualSidePosition=false`, `positionSide=BOTH`). Still query the mode at startup and never switch with positions or orders open | Owner (decided) |
| **D-3** | Per-bot stop-loss mechanism | **DECIDED 2026-12-02: virtual stops per bot enforced by the app, plus an exchange stop on the aggregate net position only.** Sprint 6 must specify: how the exchange stop is updated when the net position changes, and how a triggered exchange stop is allocated back to bot ledgers (`docs/account_model.md`) | You (decided) |
| **D-4** | VST balance source | **DECIDED 2026-12-02: read once via `/v3/user/balance` at init** (about 70,225 VST at check time), split 20% per bot. Operator uses the BingX UI to top up VST. The app never calls `getVst`. `config/system.yaml` fallback of 10,000 applies only when the balance cannot be read, and the mismatch with the real balance is recorded | You (decided) |
| **D-5** | Verify min notional on production and in `tradingRules` before any production-like sizing | Yes, read-only, in Sprint 2 with a key | Me, after key |

## 8. What is still needed to finish Sprint 2

1. **You** create a BingX **VST** API key (read/trade permission as needed). Enable IP whitelist if available. Store it in the local `.env` only. **Do not paste the key or secret into chat.**
2. Run the signed read-only checks: balance, positions, position mode, open orders, `tradingRules`.
3. Verify the signing algorithm (section 6) and the failure codes.
4. Decide D-1 to D-5 and record the answers here.
5. Check the production docs (S5) by hand against the endpoints above.

## 9. Changes made in this sprint

- `src/hedge_fund/exchange/bingx_rest.py`: read-only public client (server time, contracts, klines, funding, ticker). No base URL parameter, no signing, no write methods.
- `src/hedge_fund/exchange/environment_guard.py`: exposes `VST_PRIMARY_BASE_URL`. Allowlist unchanged (`.com` only).
- `tests/fixtures/bingx_vst/`: 5 real VST responses used as fixtures.
- `tests/unit/test_bingx_rest.py`: fixture-based parsing and error tests, plus one live test skipped unless `HEDGE_FUND_LIVE_VST_TESTS=1`.

- Funding history on VST (Sprint 4 finding): 30 days of BTC-USDT returned 51 settlements vs about 90 expected at 8h cadence, with a 320h hole. A 7-day window returned `data: null`. Client now treats `null` as an empty list. Funding in backtests is understated for VST data until this is resolved or flagged. Not a production signal.

- Signed read-only check on VST (2026-12-02): balance, positions and position mode returned code 0; wrong secret gave 100001 and missing key gave 100413. Observations: VST balance asset VST with balance about 70,225 (not 10,000); one open ETH-USDT LONG 5.318 position; position mode reports dualSidePosition true (Hedge), while D-2 specifies One-way. Signing rules in section 6 are now verified against the server. Open-orders and tradingRules not yet checked. No orders were placed or changed.

## 10. Lessons taken from a reference project (read-only review, 2026-12-02)

A separate project of the operator (`Desktop\trade`, a signal-driven BingX bot) was read for its BingX connection layer. Nothing was copied wholesale and its `.env` was not opened. Its code supports a production host and Hedge mode; this project does neither.

**Adopted in `exchange/signed_http.py`, `exchange/order_status.py`, `bingx_readonly_account.py`:**

| Lesson | Result here |
|---|---|
| Sign with exchange time: local clock plus measured offset (RTT midpoint); re-sync and retry once on a timestamp rejection | Done. Live test: local clock 60 s behind, call succeeded, learned offset 60,175 ms. **The code VST returned was `100421`**, not `109400` as the reference assumed. Both trigger one re-sync |
| GET retries with backoff on transport errors, 429, 5xx and transient codes `109500`/`110500`; POST never retried | Done, unit tested |
| `100410`: parse "unblocked after <ms>" from the message and block that path locally until then | Done, unit tested. Not triggered live |
| Minimum spacing between signed requests (default 0.5 s) | Done |
| JSON/array parameters are signed raw and percent-encoded only in the URL (needed for `stopLoss`/`takeProfit`) | Done, unit tested. Not exercised live yet |
| VST may ignore the `symbol` filter on `openOrders`; VST returns `{"orders": [...]}` | Client filters by symbol itself. The ignore-filter behaviour could not be reproduced with 0 open orders |
| Status names vary (`PARTIALLYFILLED`, `CANCELLED`...) | `classify_order_status`; unknown values map to `UNKNOWN`, never filled or terminal |

**Deliberately not adopted:** production host and LIVE mode; automatically forcing Hedge mode (conflicts with D-2 and the rule never to auto-switch); automatically setting margin type; `closeAllPositions` / `allOpenOrders` (kill-switch candidates, to be designed in Sprint 10); Telegram and AI driven execution.

**Open items for Sprint 7 / 9 (need a real order, so not verifiable with the test endpoint):**
- Client-order-id parameter name. The docs say `clientOrderID`; the reference sends `clientOrderId`. On the test endpoint, `clientOrderID` is echoed in one field only, while `clientOrderId` is echoed in both. Lookup by id (`GET /trade/order`) is unverified. BingX caps the id at 40 characters (per the reference).
- Whether VST really returns account-wide `openOrders` when `symbol` is given.
- Protective orders: the reference places `STOP_MARKET` with `closePosition=true` and replaces them with `cancelReplace`. Relevant to D-3 (exchange stop on the net position).

## 11. Order endpoints verified on VST (Sprint 9, 2026-12-02)

`POST/GET/DELETE /openApi/swap/v2/trade/order`, `POST /openApi/swap/v1/trade/cancelReplace`,
`GET /openApi/swap/v2/trade/openOrders` and `GET /openApi/swap/v2/user/positions` were exercised with
minimum-size BTC-USDT orders (two approved runs of `scripts/verify_vst_orders.py`, raw responses in
`docs/evidence/`). The open items of section 10 are answered in `docs/vst_integration.md` section 2:
the id parameter is `clientOrderId`, the lookup by id works, `reduceOnly` works in One-way mode but
clips instead of rejecting, and only one `closePosition` stop can exist per position, which is why
stops are moved with `cancelReplace`. Not verified: how a fired stop is reported.
