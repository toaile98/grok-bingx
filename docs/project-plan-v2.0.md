# Grok Bot -- BingX AI Hedge Fund

## Project Plan v2.0 -- One VST Account, Five Independent Bots

> **Version:** 2.0\
> **Status:** Implementation specification -- Demo/Paper only\
> **Exchange:** BingX\
> **Market:** USDT-M Perpetual Futures\
> **Execution environment:** BingX Demo Trading (VST)\
> **Account model:** 1 BingX VST account + 5 internal Virtual Accounts\
> **Portfolio simulation capital:** = total USDT-M Futures balance of the BingX VST account (snapshot at initialization), split equally across 5 bots\
> **Language / IDE:** Python / VS Code\
> **Coding assistant:** Grok\
> **Live trading:** Prohibited by design

------------------------------------------------------------------------

## 0. Executive decision

### 0.1. Chosen account model

Version 2.0 adopts **one BingX VST account shared by five strategy
bots**. Each bot has an internal Virtual Account and independent
strategy ledger, but all real exchange orders and positions belong to
the same BingX demo account.

This is the preferred MVP architecture because it reduces: - API
credentials and account setup; - operational complexity; - duplicated
monitoring and reconciliation; - the effort required to compare
strategies under one common market/account environment.

It does **not** provide exchange-level isolation between bots. The
system must enforce isolation in its own ledger and risk controls.

### 0.2. Important distinction

**Total virtual capital = the total USDT-M Futures balance granted to the
BingX VST account.** At first initialization (once, in `SAFE_STARTUP`),
the system reads the Futures wallet balance from the VST account, stores
it as `initial_portfolio_equity` together with the timestamp, and splits
it equally across the five Virtual Accounts (20% each). The sum of
virtual allocations must never exceed the real VST available margin.
After initialization the value is frozen; later changes in the exchange
balance (PnL, fees, funding, manual top-up by the operator) do not
silently change allocations, and a mismatch is reported by reconciliation.

For paper simulation without an exchange connection, use the fixed
fallback `paper_initial_equity` from `system.yaml` (default 10,000).

The five virtual allocations (shown for an example balance of 10,000;
each bot always receives 20% of the actual balance):

  Virtual account   Strategy          Share    Example (balance 10,000)
  ----------------- ----------------- ------- -------------------------
  VA-TR             Trend Rider           20%               2,000 VUSDT
  VA-DB             Dip Buyer             20%               2,000 VUSDT
  VA-FH             Funding Hunter        20%               2,000 VUSDT
  VA-SB             Squeeze Breaker       20%               2,000 VUSDT
  VA-ROT            Rotator               20%               2,000 VUSDT
  **Total**                              **100%**         **10,000 VUSDT**

VUSDT means an internal accounting unit. Reports must never present it
as actual BingX VST or withdrawable money.

### 0.3. Non-negotiable safety scope

-   Demo VST and internal paper simulation only.
-   No production/live exchange endpoint.
-   No live execution adapter or live trading mode in this project.
-   No withdrawal or transfer functions.
-   No automatic account funding.
-   No order without Risk Engine approval.
-   If environment, risk state, or exchange state is uncertain, block
    new entries.
-   Grok is a development/research assistant, not a runtime trading
    decision-maker.

------------------------------------------------------------------------

## 1. Goals and non-goals

### Goals

1.  Run five strategy modules independently.
2.  Give each strategy its own Virtual Account, balance, positions, PnL
    and trade history.
3.  Use one shared BingX VST account for demo execution after VST API
    verification.
4.  Prevent conflicting or duplicated orders through a shared Portfolio
    Manager and Order Manager.
5.  Support historical backtesting, paper simulation and VST demo
    testing.
6.  Provide risk controls, kill switch, reconciliation, logs, alerts and
    reports.
7.  Make every strategy version and parameter change traceable.

### Non-goals

-   Making or promising profits.
-   Trading real money.
-   Copy trading or managing external users' accounts.
-   AI changing strategy/risk parameters autonomously.
-   High-frequency trading.
-   Supporting multiple exchanges in the MVP.
-   Using five BingX subaccounts in the MVP.

------------------------------------------------------------------------

## 2. One account / five bots: design and trade-offs

### 2.1. Comparison

  -----------------------------------------------------------------------
  Dimension               1 account / 5 bots      5 subaccounts / 5 bots
  ----------------------- ----------------------- -----------------------
  Initial setup           Simpler                 More involved

  API credentials         One set                 Five sets

  Internal capital        Virtual ledger required Exchange balances can
  allocation                                      separate funds

  Exchange-level          No                      Better
  isolation                                       

  Shared-symbol conflicts Must be centrally       More isolated, but
                          netted/allocated        still account-specific

  Monitoring              Centralized             More account states

  Failure blast radius    Shared account          More contained per
                                                  account

  MVP operating cost      Lower                   Higher

  Strategy comparison     Same exchange account   Different account
                          conditions              balances/conditions
                                                  possible
  -----------------------------------------------------------------------

**Decision:** use one VST account for MVP. Consider subaccounts only if
later experiments require exchange-level separation or independent
account settings.

### 2.2. Critical limitation: exchange positions are not bot positions

BingX sees positions and orders for the single account. It does not
automatically know that part of a BTC position belongs to Trend Rider
and another part belongs to Dip Buyer.

The application must maintain an internal allocation ledger: - Strategy
intent; - approved virtual quantity; - exchange order and client order
IDs; - exchange fills; - allocated fill quantity per bot; - fees and
funding allocation; - virtual position and realized/unrealized PnL.

The internal virtual positions are accounting records, not separate
exchange positions.

### 2.3. Netting example

  Strategy             Intent             Target notional
  -------------------- ---------------- -----------------
  Trend Rider          Long BTC-USDT                  100
  Dip Buyer            Long BTC-USDT                   50
  Funding Hunter       Short BTC-USDT                  80
  **Gross exposure**                              **230**
  **Net target**       Long                        **70**

Gross exposure is 230, while directional net exposure is 70. The risk
system must assess both. A small net position does not erase gross
exposure, fees, funding, execution risk or the possibility that one
strategy exits while another remains open.

The Portfolio Manager aggregates strategy intents by symbol and position
side. The Order Manager then decides whether to: - increase the shared
net position; - reduce the shared net position; - close or reverse
exposure; - defer/reject an intent because it conflicts with risk
policy.

Every exchange fill must be allocated to virtual strategy ledgers using
a deterministic, persisted allocation policy. Never infer bot ownership
from the exchange position alone.

### 2.4. Position mode policy

Before implementation, query the account's supported/current position
mode and verify the VST behavior. Do not assume One-way or Hedge mode.

For MVP: - Prefer a single documented position mode and use it
consistently. - Query mode at startup and after reconnect. - Do not
automatically switch mode while positions or open orders exist. -
Validate `positionSide`, `reduceOnly`, close semantics and TP/SL
behavior against the current BingX API documentation and VST account. -
If the mode is unknown or inconsistent, block new entries.

BingX API references describe `dualSidePosition=true` as Hedge Mode and
`false` as One-way Mode. In One-way mode, `positionSide=BOTH` and
reduce-only behavior differ from Hedge Mode. These details must be
encoded in the adapter and integration-tested, not guessed.

------------------------------------------------------------------------

## 3. System architecture

``` text
                         GROK / VS CODE
                    (coding and research only)
                               |
                      reviewed code changes
                               |
                    PYTHON TRADING ENGINE
                               |
       +-----------------------+-----------------------+
       |                       |                       |
 MARKET DATA              STRATEGY ENGINE          DATABASE
       |                       |
       |             +---------+---------+---------+---------+
       |             |         |         |         |         |
       |            Bot 1     Bot 2     Bot 3     Bot 4     Bot 5
       |             |         |         |         |         |
       +-------------+---------+---------+---------+---------+
                               |
                       PORTFOLIO MANAGER
                  (5 Virtual Accounts / allocation)
                               |
                         RISK ENGINE
                               |
                         ORDER MANAGER
                 (state machine / idempotency)
                               |
                    DEMO EXECUTION ADAPTER
                               |
                       BINGX VST ACCOUNT
                               |
                    RECONCILIATION SERVICE
                               |
                   VIRTUAL LEDGER + REPORTING
```

### Shared services

  -----------------------------------------------------------------------
  Service                             Responsibility
  ----------------------------------- -----------------------------------
  Market Data Engine                  Fetch, normalize, validate and
                                      persist market data

  Strategy Engine                     Run five independent strategies and
                                      emit intents

  Portfolio Manager                   Virtual accounts, capital
                                      allocation, gross/net exposure

  Risk Engine                         Per-trade, per-bot and
                                      portfolio-level checks

  Order Manager                       Order lifecycle, idempotency,
                                      aggregation and execution

  BingX VST Adapter                   Demo-only REST/WebSocket
                                      integration

  Reconciliation                      Compare exchange
                                      orders/fills/positions with
                                      internal records

  Backtesting Engine                  Historical simulation and
                                      validation

  Monitoring                          Health checks, alerts, metrics and
                                      reports

  Learning/Research                   Trade analysis and strategy
                                      research; no autonomous deployment
  -----------------------------------------------------------------------

### Mandatory architecture rules

1.  Bots never call exchange order endpoints directly.
2.  Bots emit `TradeIntent` objects only.
3.  Portfolio Manager aggregates and allocates intents.
4.  Risk Engine approves or rejects every order proposal.
5.  Order Manager is the only component allowed to submit/cancel demo
    orders.
6.  Exchange fills are the source of truth for actual VST execution.
7.  Virtual ledgers are the source of truth for strategy attribution.
8.  Timeout means `UNKNOWN`, not automatically failed.
9.  Reconcile before retrying an uncertain order.
10. If reconciliation or risk service is unhealthy, block new entries.
11. Never change leverage, margin mode or position mode automatically as
    part of a strategy signal.
12. Keep the demo adapter and paper simulator separate.
13. No live endpoint, live adapter, withdrawal or transfer capability is
    implemented.

------------------------------------------------------------------------

## 4. Account and capital model

### 4.1. BingX account

One dedicated BingX VST account is used for exchange integration tests.
Confirm: - VST API key eligibility; - correct demo base URL for each
required API; - USDT-M Swap endpoint coverage in VST; - account mode and
position mode; - contract availability and minimum quantity; - order,
TP/SL, cancel and position query behavior; - rate limits and API
permission scopes.

Do not assume that a subaccount's VST balance or demo API behavior is
identical to the main account. Subaccounts are out of MVP scope.

### 4.2. Internal virtual accounts

Each Virtual Account contains: - `virtual_account_id`; -
`strategy_id`; - initial and current virtual balance; - reserved
margin; - realized PnL; - unrealized PnL; - allocated fees; - allocated
funding; - virtual positions; - trade and fill allocation ledger; - risk
counters and drawdown state.

The per-bot allocation (20% of the Futures balance read at
initialization, e.g. 2,000 VUSDT for a 10,000 balance) is an initial
research allocation.
Define whether profits/losses remain in the bot account or are
periodically rebalanced. MVP default: **no automatic rebalancing**;
preserve each bot's equity history.

### 4.3. Shared account constraints

The sum of bot virtual allocations equals the Futures balance at
initialization, but actual exchange
margin is held in one VST account. Before an order is sent, validate: -
exchange available balance and margin; - internal virtual account
available allocation; - portfolio gross and net exposure; - symbol/side
concentration; - minimum notional and quantity precision; - fees,
funding and slippage budget.

A virtual account cannot spend another bot's allocation unless an
explicit, logged portfolio allocation policy permits it. MVP default: no
cross-bot borrowing.

------------------------------------------------------------------------

## 5. Five strategies

The five strategies remain research candidates, not proven profitable
systems.

  ------------------------------------------------------------------------
  Bot               Style             Initial timeframe Distinct role
  ----------------- ----------------- ----------------- ------------------
  Trend Rider       Trend following / 4h                Participate in
                    breakout                            established
                                                        directional trends

  Dip Buyer         Pullback in       1h                Buy retracements
                    primary uptrend                     only when
                                                        higher-timeframe
                                                        trend remains
                                                        valid

  Funding Hunter    Funding-rate      1h                Evaluate funding
                    research                            opportunity net of
                                                        fees, basis and
                                                        adverse price
                                                        movement

  Squeeze Breaker   Volatility        1h                Trade confirmed
                    contraction /                       volatility
                    expansion                           expansion

  Rotator           Momentum ranking  Daily             Rank a defined
                                                        eligible universe
                                                        and rotate on
                                                        schedule
  ------------------------------------------------------------------------

### Required strategy specification

Create one specification per bot under `docs/strategies/`. Each must
define: 1. Purpose and market regime. 2. Eligible symbols and
exclusions. 3. Data inputs and timeframe. 4. Entry conditions with exact
formulas. 5. Exit conditions. 6. Stop-loss and invalidation. 7. Position
sizing interface. 8. Cooldown and maximum holding period. 9. Conditions
that prohibit trading. 10. Fees, funding and slippage assumptions. 11.
Backtest acceptance criteria. 12. Known failure modes.

### Avoid strategy overlap

-   Trend Rider: breakout after trend confirmation; not every local
    price breakout.
-   Dip Buyer: pullback entry only while higher-timeframe trend remains
    valid.
-   Squeeze Breaker: volatility compression/expansion signal; must be
    distinct from Trend Rider's trend filter.
-   Funding Hunter: evaluate net expected funding benefit against
    directional risk and costs; do not assume extreme funding is a
    standalone entry signal.
-   Rotator: portfolio-level ranking and scheduled rebalance; exclude
    assets already held or handle them through a defined allocation
    policy.

No strategy should be coded from its name alone. Final formulas and
thresholds require a separate reviewed strategy specification.

------------------------------------------------------------------------

## 6. Risk Engine -- formal requirements

The earlier YAML values are provisional test parameters, not validated
risk recommendations. As an example, for a 10,000 VUSDT portfolio (the actual figure is the Futures balance read at initialization), 1% of total
equity is 100 VUSDT per trade before costs; a 1% risk on a 2,000 VUSDT
virtual account is 20 VUSDT. Choose one explicit basis. MVP default:
**risk per trade is calculated against the individual Virtual Account
equity, while portfolio caps are checked against total portfolio
equity**.

### 6.1. Position sizing

For a linear USDT-margined contract, a simplified quantity estimate is:

``` text
risk_budget = virtual_account_equity * risk_rate
price_risk_per_unit = abs(entry_price - stop_price)
estimated_cost_per_unit = entry_fee + exit_fee + slippage + funding_buffer
quantity = risk_budget / (price_risk_per_unit + estimated_cost_per_unit)
```

The actual implementation must account for contract specifications,
quantity step, tick size, min quantity/notional, fee schedule and the
exchange's quantity units. Round quantity down, then recalculate risk.
Reject if minimum order constraints cause risk to exceed the budget.

#### Risk budget, maximum loss and derived leverage (v2.1 decision)

-   `risk_per_trade` (the risk budget, default **1%** of the Virtual
    Account equity) is configurable per bot, with an absolute ceiling of
    **5%** (`risk_per_trade_config_max`). The Risk Engine rejects any
    config above the ceiling at startup.
-   The **maximum acceptable loss per trade is 200% of the risk budget**
    (`max_loss_multiple: 2.0`). With the 1% default this is 2% of the
    Virtual Account equity (40 VUSDT on a 2,000 VUSDT account). The
    extra headroom covers stop slippage, gaps, fees and funding. The
    stop-loss distance is still used to size the trade at 1x risk
    budget; the 2x figure is a hard cap on realized loss, not a target.
-   If the realized loss of a closed trade exceeds the 200% cap, record a
    `risk_event`, pause that bot and require manual review.
-   Leverage is **derived, not chosen by the strategy**:
    `required_leverage = position_notional / virtual_account_equity`.
    It is limited by `max_leverage` (10x test cap) and by the exchange's
    leverage/margin limits. If the required leverage exceeds the cap,
    reduce quantity; if the reduced trade violates minimum order or
    risk constraints, reject it.
-   Worked example (Trend Rider, 2,000 VUSDT equity, 1% risk): risk
    budget 20 VUSDT; if the stop is 3% from entry, notional is about
    667 VUSDT, required leverage about 0.33x. With a 0.5% stop, notional
    is about 4,000 VUSDT, required leverage 2x. Max loss at stop with
    slippage must stay at or below 40 VUSDT.
-   Leverage, margin mode and position mode are still never changed
    automatically by a strategy signal (see architecture rule 11).

### 6.2. Separate risk dimensions

Track independently: - per-trade loss-at-stop estimate; - virtual
account gross notional; - portfolio gross notional; - portfolio net
directional exposure; - symbol concentration; - correlated asset/sector
exposure; - initial and maintenance margin; - daily realized +
unrealized drawdown; - peak-to-trough equity drawdown; - funding and fee
drag.

Do not use net exposure as a substitute for gross exposure.

### 6.3. Provisional configuration

``` yaml
risk:
  basis: virtual_account_equity
  risk_per_trade: 0.01              # risk budget, 1% of virtual account equity
  risk_per_trade_config_max: 0.05   # ceiling for any configured value (5%)
  max_loss_multiple: 2.0            # max realized loss = 200% of risk budget
  hard_max_risk_per_trade: 0.10     # absolute guard: 5% budget x 2.0
  max_leverage: 10                  # test cap; actual leverage derived from sizing
  max_positions_per_bot: 2
  require_stop_loss: true
  allow_martingale: false
  allow_averaging_down: false
  allow_widening_stop: false

  portfolio:
    daily_loss_limit: 0.03
    bot_drawdown_limit: 0.08
    portfolio_drawdown_kill_switch: 0.15
    max_gross_exposure: 5.0       # gross notional / portfolio equity (500%)
    max_net_exposure: 3.0         # net notional / portfolio equity (300%)
    max_symbol_concentration: 2.0 # per-symbol notional / portfolio equity

execution:
  reject_if_exchange_state_unknown: true
  reject_if_risk_service_unavailable: true
  reject_if_minimum_order_exceeds_risk: true
```

All ratios above are **initial test settings only**. Before coding,
define their denominator and measurement: - Daily loss uses start-of-day
portfolio equity, including realized/unrealized PnL, fees and funding. -
Bot drawdown uses that Virtual Account's equity high-water mark. -
Portfolio drawdown uses portfolio equity high-water mark. - Gross/net
exposure are measured in notional divided by portfolio equity. -
Correlation/concentration rules require a documented lookback and
threshold.

Exposure values are now **multiples of portfolio equity** (notional /
equity), not fractions. Consistency check: 5 bots x 10x leverage cap would
allow 50x gross, so `max_gross_exposure: 5.0` is the binding portfolio
limit. Note that the 200% max-loss rule means several simultaneous
worst-case trades (5 bots x 2% = 10% of portfolio) can exceed
`daily_loss_limit: 0.03`; the daily limit will normally halt trading
first, which is intended. The `max_gross_exposure` and `max_net_exposure`
values must still be reviewed against intended leverage and position
sizing before any demo order is enabled. Do not silently interpret a percentage as margin, notional and
stop-risk interchangeably.

### 6.4. Kill switch behavior

Kill switch is a stateful safety workflow, not just process termination.

When triggered: 1. Block all new entry intents immediately. 2. Cancel
eligible opening orders. 3. Preserve or verify protective stop orders.
4. Reconcile current exchange positions and open orders. 5. Apply a
separately configured and tested policy for existing positions; do not
assume that stopping the Python process closes positions. 6. Alert the
operator. 7. Require manual review to resume.

The MVP must not autonomously change risk limits or disable safety
checks to resume.

------------------------------------------------------------------------

## 7. Order Manager and execution state machine

### 7.1. Order lifecycle

``` text
CREATED
  -> VALIDATING
      -> REJECTED
      -> APPROVED
          -> SUBMITTED
              -> ACKNOWLEDGED
                  -> PARTIALLY_FILLED
                  -> FILLED
                  -> CANCELED
              -> UNKNOWN (timeout / connection loss)
                  -> RECONCILING
                      -> ACKNOWLEDGED / PARTIALLY_FILLED / FILLED / CANCELED
```

### 7.2. Required controls

-   Unique internal intent ID and `clientOrderId`.
-   Idempotency key persisted before network submission.
-   No blind retry after timeout.
-   Query order by exchange ID/client ID during reconciliation.
-   Partial-fill accounting.
-   Cancel/replace safety.
-   Separate entry and reduce/close intent validation.
-   TP/SL association and verification.
-   Fill allocation across strategy virtual accounts.
-   Fee and funding allocation.
-   Exchange-vs-database position reconciliation.
-   Audit trail for every state transition.

### 7.3. Shared position allocation

Use a persisted allocation policy. MVP proposal: - Every bot submits
target virtual position changes, not raw exchange orders. - Portfolio
Manager computes aggregate target per symbol and side. - Order Manager
computes delta between current exchange position and approved aggregate
target. - Fills are allocated to strategy intents using deterministic
proportional allocation, subject to approved quantities. - Exits reduce
only the originating strategy's virtual allocation unless an explicit
portfolio-level risk action requires otherwise. - If a shared exchange
position cannot be safely mapped to virtual allocations, block new
entries and require reconciliation.

Do not allow a bot to close another bot's virtual position accidentally.

------------------------------------------------------------------------

## 8. BingX VST integration

### 8.1. Environment isolation

BingX simulated trading base URL documented by BingX API materials:

``` text
https://open-api-vst.bingx.com
```

Production base URL, shown only to explain the distinction and never to
be configured in this application:

``` text
https://open-api.bingx.com
```

Implementation requirements: - Hardcode/allowlist the verified VST host
in the demo adapter. - Do not accept arbitrary base URLs from YAML, CLI
or environment variables. - Reject every host not matching the VST
allowlist. - Assert demo environment at application startup and
immediately before each signed request. - No production URL fallback. -
No generic `LIVE` mode enum. - No withdrawal or transfer client
methods. - Redact API secrets and signatures from logs. - Use read-only
permissions where possible; enable only required demo Futures trading
permission. - Use IP restrictions if supported. - Keep credentials in
`.env` locally or a secret manager; never commit them.

The environment guard is defense-in-depth, not proof that a remote
endpoint is a demo environment. Validate host, account mode and returned
account state.

### 8.2. API verification checklist

Before implementing trading calls, verify current official documentation
and VST behavior for: - server time and signing; - contract metadata; -
ticker and klines; - funding rate and open interest; - account
balance; - current position mode; - positions and open orders; - test
order endpoint; - create/cancel/query order; - fills/trade history; -
attached TP/SL; - rate limits and error codes.

BingX API references currently document Swap order, position query,
position-mode and VST-related operations. Exact endpoints and behavior
can change; maintain an API verification record with date, documentation
version/link, environment, request and sanitized response.

### 8.3. CCXT policy

Do not assume `set_sandbox_mode(True)` configures BingX VST correctly.
Use the dedicated BingX VST adapter for the verified demo endpoint. CCXT
may be used only for functions whose endpoint, response and environment
behavior have been tested. Log the resolved host for every integration
test.

### 8.4. API rate limiting

Use a shared rate limiter for the single account/API UID. Respect
per-endpoint limits, retry-after behavior and exchange error codes.
Avoid five bots independently polling the same account endpoint. Market
data should be shared and cached.

------------------------------------------------------------------------

## 9. Database design

Use SQLite for the first single-process MVP, with SQLAlchemy and Alembic
migrations. Use PostgreSQL only when deployment/concurrency requirements
justify the move. Do not add Redis until a concrete need exists.

### Required entities

  -----------------------------------------------------------------------
  Table                               Key fields / purpose
  ----------------------------------- -----------------------------------
  `strategies`                        strategy ID, name, version, enabled
                                      state

  `virtual_accounts`                  virtual account ID, strategy ID,
                                      initial/current equity

  `market_candles`                    symbol, timeframe, open time, OHLCV

  `signals`                           strategy, symbol, direction,
                                      timestamp, rationale

  `trade_intents`                     virtual account, target position,
                                      intent ID

  `orders`                            client ID, exchange ID, state,
                                      symbol, side

  `fills`                             order, quantity, price, fee,
                                      exchange timestamp

  `positions_exchange`                observed exchange position
                                      snapshots

  `virtual_positions`                 per-strategy allocated position

  `ledger_entries`                    balance, fee, funding, realized PnL
                                      movements

  `equity_snapshots`                  bot and portfolio equity history

  `risk_events`                       approvals, rejections, limits and
                                      kill switch

  `reconciliation_runs`               comparison results and unresolved
                                      differences

  `system_events`                     startup, shutdown, errors and
                                      operator actions

  `backtest_runs`                     data range, strategy version,
                                      parameters and metrics
  -----------------------------------------------------------------------

Use UTC timestamps in storage; convert to Asia/Ho_Chi_Minh only for
display. Use decimal-safe numeric types for money, quantity and prices;
avoid binary floating-point for ledger accounting.

------------------------------------------------------------------------

## 10. Python project structure

``` text
grok-bingx-hedge-fund/
├── README.md
├── pyproject.toml
├── requirements.txt
├── .env.example
├── .gitignore
├── config/
│   ├── system.yaml
│   ├── exchange_demo.yaml
│   ├── risk.yaml
│   └── bots/
│       ├── trend_rider.yaml
│       ├── dip_buyer.yaml
│       ├── funding_hunter.yaml
│       ├── squeeze_breaker.yaml
│       └── rotator.yaml
├── docs/
│   ├── architecture.md
│   ├── risk_policy.md
│   ├── order_lifecycle.md
│   ├── account_model.md
│   ├── api_verification.md
│   ├── deployment.md
│   └── strategies/
│       ├── trend_rider.md
│       ├── dip_buyer.md
│       ├── funding_hunter.md
│       ├── squeeze_breaker.md
│       └── rotator.md
├── src/hedge_fund/
│   ├── main.py
│   ├── bootstrap.py
│   ├── config/
│   │   └── loader.py
│   ├── exchange/
│   │   ├── bingx_vst_adapter.py
│   │   ├── bingx_rest.py
│   │   ├── bingx_websocket.py
│   │   ├── environment_guard.py
│   │   ├── contract_specs.py
│   │   └── rate_limiter.py
│   ├── market_data/
│   │   ├── collector.py
│   │   ├── normalizer.py
│   │   └── repository.py
│   ├── bots/
│   │   ├── base_bot.py
│   │   ├── trend_rider/
│   │   ├── dip_buyer/
│   │   ├── funding_hunter/
│   │   ├── squeeze_breaker/
│   │   └── rotator/
│   ├── portfolio/
│   │   ├── portfolio_manager.py
│   │   ├── virtual_account.py
│   │   ├── allocation.py
│   │   ├── netting.py
│   │   └── ledger.py
│   ├── risk/
│   │   ├── risk_engine.py
│   │   ├── position_sizing.py
│   │   ├── exposure_manager.py
│   │   ├── correlation_manager.py
│   │   ├── drawdown_monitor.py
│   │   └── kill_switch.py
│   ├── execution/
│   │   ├── order_manager.py
│   │   ├── order_state_machine.py
│   │   ├── order_validator.py
│   │   ├── fill_allocator.py
│   │   ├── reconciliation.py
│   │   └── paper_execution.py
│   ├── backtesting/
│   │   ├── engine.py
│   │   ├── costs.py
│   │   ├── metrics.py
│   │   └── walk_forward.py
│   ├── research/
│   │   ├── indicators.py
│   │   ├── market_scanner.py
│   │   └── regime_detector.py
│   ├── monitoring/
│   │   ├── health_check.py
│   │   ├── alert_manager.py
│   │   ├── telegram_bot.py
│   │   └── reporter.py
│   └── database/
│       ├── models.py
│       ├── connection.py
│       └── repositories/
├── tests/
│   ├── unit/
│   ├── integration/
│   ├── strategies/
│   ├── portfolio/
│   ├── risk/
│   ├── execution/
│   └── safety/
├── scripts/
│   ├── download_market_data.py
│   ├── run_backtest.py
│   ├── run_paper.py
│   ├── run_vst_demo.py
│   └── health_check.py
├── data/
│   ├── raw/
│   ├── processed/
│   └── backtests/
└── logs/
```

------------------------------------------------------------------------

## 11. Configuration examples

### `config/system.yaml`

``` yaml
system:
  name: grok-bingx-hedge-fund
  environment: demo
  timezone: Asia/Ho_Chi_Minh

exchange:
  name: bingx
  market: usdt_m_perpetual
  adapter: bingx_vst
  account_model: single_account_multi_strategy

portfolio:
  accounting_currency: VUSDT
  initial_virtual_equity: auto_from_vst_futures_balance  # read once at init, then frozen
  paper_initial_equity: 10000   # fallback only for paper/backtest without exchange
  allocation:                   # shares must sum to 1.0
    trend_rider: 0.20
    dip_buyer: 0.20
    funding_hunter: 0.20
    squeeze_breaker: 0.20
    rotator: 0.20
  allow_cross_bot_borrowing: false
  auto_rebalance: false

execution:
  mode: paper
  allow_live_trading: false
  require_risk_approval: true
  reject_unknown_exchange_state: true

bots:
  - trend_rider
  - dip_buyer
  - funding_hunter
  - squeeze_breaker
  - rotator
```

### `config/risk.yaml`

Use the provisional configuration in Section 6. Do not enable VST order
submission until the denominator, exposure definitions and safety tests
are approved.

### `.env.example`

``` env
APP_ENV=demo
BINGX_ENV=vst
BINGX_VST_API_KEY=
BINGX_VST_SECRET=

TELEGRAM_BOT_TOKEN=
TELEGRAM_CHAT_ID=
DATABASE_URL=sqlite:///./hedge_fund.db
```

Do not add a production API key variable. Do not store a Grok API key in
the trading runtime unless a separately approved research feature
genuinely requires it. If used for coding in the IDE, keep it in the
coding tool's own secure configuration.

### Environment guard requirements

The guard must: - accept only `APP_ENV=demo` and `BINGX_ENV=vst`; - use
a fixed VST host allowlist in code; - reject any user-supplied or
resolved non-VST host; - check the resolved request URL immediately
before sending; - fail closed if environment validation fails; - have
tests proving production host rejection; - expose no live adapter or
live execution function.

A string check alone is not a sufficient safety boundary. Verify the
final URL at the HTTP transport layer.

------------------------------------------------------------------------

## 12. Backtesting and research standards

### Required costs and realism

-   Maker/taker fees based on the configured fee assumption.
-   Slippage model.
-   Funding payments at correct timestamps and direction.
-   Contract quantity, tick and lot precision.
-   Partial fills or conservative fill assumptions.
-   Missing candles and stale data handling.
-   No look-ahead bias.
-   No survivorship bias in the eligible symbol universe.
-   Trading pauses and exchange constraints where historical data
    permits.

### Metrics

-   Net PnL after costs;
-   Profit Factor;
-   Expectancy per trade;
-   Sharpe and Sortino ratios;
-   Maximum drawdown;
-   Recovery Factor;
-   average win/loss;
-   exposure time;
-   turnover;
-   fee/funding contribution;
-   trade count and sample period.

### Validation process

1.  In-sample development.
2.  Out-of-sample validation.
3.  Walk-forward testing.
4.  Parameter sensitivity analysis.
5.  Compare to simple benchmark strategies.
6.  Test across trend, range and high-volatility regimes.
7.  Paper simulation before VST order execution.

Thirty closed trades per strategy is only an initial observation
threshold, not statistical proof of an edge. Avoid repeatedly tuning
parameters against the same test period.

------------------------------------------------------------------------

## 13. Monitoring, recovery and operations

### Required monitoring

-   Bot health and last signal time.
-   Market data freshness.
-   Exchange API latency/errors/rate limits.
-   Open orders and positions.
-   Virtual vs exchange position discrepancy.
-   Portfolio equity, gross/net exposure and drawdown.
-   Risk rejections and kill switch state.
-   Fee and funding totals.
-   Database backup and disk usage.

### Restart/recovery

On startup or reconnect: 1. Start in `SAFE_STARTUP`; do not submit new
entries. 2. Load internal orders, fills and ledger. 3. Query exchange
open orders, positions and fills. 4. Reconcile exchange state with
internal state. 5. Resolve or quarantine unknown orders and
discrepancies. 6. Verify position mode and contract specs. 7. Require
healthy market data and risk services. 8. Transition to demo-enabled
state only when all checks pass.

### Kill switch

Support: - per-bot pause; - portfolio-wide entry halt; - cancel opening
orders; - alert operator; - explicit manual resume after reconciliation.

Protective orders and existing positions require a separately tested
handling policy. Never assume stopping the process closes positions.

------------------------------------------------------------------------

## 14. Grok + VS Code development workflow

Grok is used to generate and review code, not to make live runtime
decisions or autonomously deploy strategy changes.

### Development rules

1.  Work on one small issue at a time.
2.  Ask Grok to inspect existing files before editing.
3.  Request an implementation plan and list of files to change.
4.  Implement one module or sprint at a time.
5.  Run formatter, type checks and tests.
6.  Review the diff before accepting changes.
7.  Never paste API secrets into prompts.
8.  Do not let AI change risk limits or environment guards without
    explicit review.
9.  Record strategy version and parameter changes.
10. Require human approval before enabling a new strategy version.

### Prompt A -- Architecture analysis

``` text
Act as a senior Python architect.
Read README.md and the relevant docs/config files.
Explain the current architecture, dependencies, missing requirements,
security risks and test gaps.
Do not modify files.
Do not invent BingX API behavior; cite the exact project/API documentation
used and mark anything that needs live VST verification.
```

### Prompt B -- Implement one sprint

``` text
Implement only the requested sprint in this repository.
First inspect the existing code and explain the plan and files to change.
Follow the architecture and keep exchange execution disabled unless the
task explicitly concerns a separately approved BingX VST integration test.
Do not create a live adapter, production endpoint, withdrawal or transfer.
Add unit tests and safety tests.
Run the tests and report exact results, changed files and known limitations.
Do not claim tests passed unless you ran them.
```

### Prompt C -- Code review

``` text
Act as a senior Python reviewer and QA engineer.
Review architecture boundaries, decimal accounting, concurrency,
idempotency, order state transitions, reconciliation, risk calculations,
secret handling and demo endpoint isolation.
Do not modify files.
Report findings as Critical / High / Medium / Low with file and line references.
```

### Prompt D -- Safety review

``` text
Inspect every exchange network path and execution method.
Verify that only the fixed BingX VST host is accepted, non-VST hosts fail
closed, there is no live adapter, and there are no withdrawal or transfer
methods. Verify that every order requires risk approval and that unknown
order state blocks retries until reconciliation.
Add automated tests. Do not send exchange orders.
```

------------------------------------------------------------------------

## 15. Testing and CI

### Test layers

  -----------------------------------------------------------------------
  Layer                               Required tests
  ----------------------------------- -----------------------------------
  Unit                                Indicators, strategy rules, sizing,
                                      fee/funding calculations

  Portfolio                           Virtual balance, allocation,
                                      netting, gross/net exposure

  Risk                                Per-trade cap, bot cap, portfolio
                                      cap, kill switch

  Execution                           State transitions, duplicate
                                      request, partial fill, timeout

  Reconciliation                      Missing fill, unknown order,
                                      position mismatch

  Integration                         VST account read, market data,
                                      order test/cancel where supported

  Safety                              Non-VST host rejected, no live
                                      adapter, no withdraw/transfer

  Recovery                            Restart, disconnect, database
                                      unavailable, stale market data
  -----------------------------------------------------------------------

### CI pipeline

On every pull request: 1. Ruff lint and format check. 2. Pyright or mypy
type check. 3. Pytest unit and safety tests. 4. Coverage report. 5.
Dependency/security scan. 6. Build/package validation.

CI must never receive exchange API secrets and must never submit orders.

------------------------------------------------------------------------

## 16. Installation on Windows 10/11 / VS Code

Prerequisites: Python 3.11+ (python.org installer, tick "Add python.exe
to PATH"), Git for Windows, VS Code.

### Create project and virtual environment (PowerShell)

``` powershell
mkdir $HOME\projects\grok-bingx-hedge-fund
cd $HOME\projects\grok-bingx-hedge-fund

py -3.11 -m venv .venv
.\.venv\Scripts\Activate.ps1

python -m pip install --upgrade pip
```

If activation is blocked by execution policy, run once:
`Set-ExecutionPolicy -Scope CurrentUser RemoteSigned`.

### Dependencies

Start with a reviewed `pyproject.toml` and lock file. Candidate
libraries: - `httpx` -- HTTP client; - `pydantic` / `pydantic-settings`
-- configuration validation; - `PyYAML` -- YAML config; - `SQLAlchemy`
and `alembic` -- database and migrations; - `pandas` / `numpy` --
research data; - `pytest` / `pytest-asyncio` -- tests; - `tenacity` --
carefully scoped retries; - `loguru` or standard `logging` -- logs; -
`ruff` -- lint/format; - `pyright` or `mypy` -- type checks.

Pin exact tested versions in the lock file. Do not rely on unpinned
`requirements.txt` for reproducible deployments.

### VS Code

1.  Open project with `code .`.
2.  Select `.venv\Scripts\python.exe` using `Python: Select Interpreter`.
3.  Install Python, Pylance, Ruff and Git extensions.
4.  Configure test discovery for `pytest`.
5.  Configure Grok through an approved coding assistant/API integration.
6.  Ensure `.env` is excluded from Git.

### `.gitignore`

``` gitignore
.env
.venv/
__pycache__/
.pytest_cache/
.ruff_cache/
.mypy_cache/
*.pyc
*.db
logs/
data/raw/
data/processed/
Thumbs.db
desktop.ini
```

------------------------------------------------------------------------

## 17. Implementation roadmap

Do not implement five trading bots simultaneously. Build one end-to-end
strategy first.

  ------------------------------------------------------------------------------------
  Sprint                  Scope                   Exit criteria
  ----------------------- ----------------------- ------------------------------------
  1                       Foundation              Config, DB, logging, types, CI, demo
                                                  guard

  2                       BingX API research      VST
                                                  endpoint/permissions/mode/contract
                                                  verification report

  3                       Market data             Validated candles, ticker, funding
                                                  data and freshness checks

  4                       Backtesting             Cost-aware engine, metrics,
                                                  out-of-sample tests

  5                       Trend Rider             One fully specified strategy emits
                                                  tested intents

  6                       Portfolio + Risk        Five virtual ledgers, allocation,
                                                  netting and risk approval

  7                       Order Manager           State machine, idempotency, fill
                                                  allocation, reconciliation

  8                       Remaining strategies    Add one at a time, compare and test
                                                  overlap

  9                       VST integration         Read-only checks, test order,
                                                  controlled demo order/cancel after
                                                  safety approval

  10                      Monitoring/recovery     Alerts, restart reconciliation, kill
                                                  switch

  11                      Demo stability          Multi-day controlled run and
                                                  fault-injection tests
  ------------------------------------------------------------------------------------

### Sprint 1 detailed tasks

-   Create repository and virtual environment.
-   Create package layout.
-   Add typed config models.
-   Add SQLite schema and migration.
-   Add structured logging and secret redaction.
-   Add fixed demo host guard and tests.
-   Add CI.
-   Do not connect API keys or submit orders.

### Sprint 2 detailed tasks

Create `docs/api_verification.md` recording: - official documentation
URL and date checked; - VST base host and fallback policy; -
endpoint/method; - whether supported in VST; - required permission; -
rate limit; - sanitized request/response; - test result and unresolved
issues.

------------------------------------------------------------------------

## 18. Acceptance checklist

### Architecture and account model

-   [ ] One BingX VST account configured.
-   [ ] Five internal Virtual Accounts total the USDT-M Futures balance read from the VST account at initialization (frozen afterwards).
-   [ ] Virtual ledgers are independent and auditable.
-   [ ] No cross-bot borrowing by default.
-   [ ] Gross and net exposure are calculated separately.
-   [ ] Fill allocation is deterministic and persisted.

### BingX VST

-   [ ] VST host and required endpoints verified.
-   [ ] Position mode queried and validated.
-   [ ] Contract precision/minimums verified.
-   [ ] Balance, positions, open orders and fills can be queried.
-   [ ] Timeout/reconnect behavior tested.
-   [ ] API rate limiting implemented.

### Risk and execution

-   [ ] Every intent passes Risk Engine.
-   [ ] Position sizing includes costs and contract specs.
-   [ ] Unknown order state blocks retry.
-   [ ] Partial fills are allocated correctly.
-   [ ] Reconciliation detects mismatches.
-   [ ] Kill switch blocks entries and alerts.
-   [ ] Existing position/protective-order handling is tested.

### Research

-   [ ] Five strategy specifications reviewed.
-   [ ] Backtest includes fees, funding and slippage.
-   [ ] No look-ahead bias.
-   [ ] Out-of-sample and walk-forward tests completed.
-   [ ] Strategy versions and parameters are recorded.

### Security and operations

-   [ ] No production endpoint accepted.
-   [ ] No live execution adapter exists.
-   [ ] No withdrawal or transfer functions exist.
-   [ ] Secrets are not committed or logged.
-   [ ] CI uses no exchange credentials.
-   [ ] Restart recovery and backups tested.

------------------------------------------------------------------------

## 19. References

Verify current behavior against official documentation before
implementation:

-   BingX API documentation: https://bingx-api.github.io/docs-v3/
-   BingX API AI Skills: https://github.com/BingX-API/api-ai-skills
-   BingX Subaccount introduction:
    https://bingx.com/en/support/articles/20255260567065
-   CCXT documentation: https://docs.ccxt.com/
-   xAI API documentation: https://docs.x.ai/
-   VS Code Python: https://code.visualstudio.com/docs/languages/python

Useful BingX API reference material for development: - Swap trade API
reference:
https://github.com/BingX-API/api-ai-skills/blob/main/skills/swap-trade/api-reference.md -
Swap account API reference:
https://github.com/BingX-API/api-ai-skills/blob/main/skills/swap-account/api-reference.md

API documentation and exchange behavior may change. The project must
store the date and test evidence for every VST endpoint it relies on. A
documented production endpoint is not proof that the same operation
works in VST.

------------------------------------------------------------------------

## 20. Final implementation decision

**Build v2.0 with one BingX VST account and five internal Virtual
Accounts.**

This is the simplest practical MVP for comparing five strategies while
keeping one shared account under centralized risk and execution control.
It is not equivalent to five exchange-isolated accounts. Portfolio
Manager, netting, fill allocation and reconciliation are mandatory, not
optional enhancements.

Start with paper simulation and one strategy. Verify BingX VST behavior
before enabling demo order submission. Keep all real-money trading paths
absent from the codebase.
