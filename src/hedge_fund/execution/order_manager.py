"""Order Manager (plan section 7, docs/order_manager.md).

One batch = the risk-approved requests of several bots for ONE symbol. The manager nets them,
sends at most one market order to the exchange, and allocates the fills back to the bots.

Hard rules implemented here:
* a request cannot be built without an approved Risk Engine decision;
* the order record (and with it the client order id) is committed BEFORE any network call;
* a timeout is never retried: the order becomes UNKNOWN and is resolved by querying the exchange;
* fills are applied as increments from the exchange's cumulative state, so repeating a query
  can never apply a fill twice;
* anything the manager cannot explain blocks entries for that symbol until it is resolved.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from decimal import Decimal
from typing import Any, Literal

from hedge_fund.backtesting.models import InstrumentRules
from hedge_fund.execution.gateway import (
    ExchangeGateway,
    ExchangeOrder,
    GatewayRejectedError,
    GatewayTimeoutError,
    OrderRequest,
    OrderSide,
    StopFill,
)
from hedge_fund.execution.states import TRANSITIONS, OrderState
from hedge_fund.execution.store import (
    AllocationRecord,
    LedgerEventRecord,
    OrderRecord,
    OrderStore,
    RequestRecord,
)
from hedge_fund.portfolio.ledger import ClosedTrade, LedgerError, PortfolioLedger
from hedge_fund.portfolio.netting import (
    FillAllocation,
    NettingPlan,
    allocate_exchange_stop_trigger,
    allocate_increment,
    internal_allocations,
    plan_netting,
    plan_stop_update,
    split_amount,
    target_exchange_stop,
)
from hedge_fund.risk.engine import Decision
from hedge_fund.risk.state import RiskState

ZERO = Decimal(0)
S = OrderState


@dataclass(frozen=True)
class BotRequest:
    """A bot's wish for one symbol, together with the Risk Engine decision that approved it."""

    strategy_id: str
    symbol: str
    signed_quantity: Decimal  # positive = buy
    kind: Literal["ENTRY", "EXIT"]
    decision: Decision
    stop_price: Decimal | None = None

    def __post_init__(self) -> None:
        if self.signed_quantity == 0:
            raise ValueError("request quantity is zero")
        if not self.decision.approved:
            raise ValueError("no order without Risk Engine approval")
        if abs(self.signed_quantity) > self.decision.quantity:
            raise ValueError("request is larger than the approved quantity")
        if self.kind == "ENTRY" and (self.stop_price is None or self.decision.risk_budget <= 0):
            raise ValueError("an entry needs a stop and a positive risk budget")

    @property
    def risk_budget(self) -> Decimal | None:
        if self.kind != "ENTRY":
            return None
        return self.decision.risk_budget * abs(self.signed_quantity) / self.decision.quantity


@dataclass(frozen=True)
class BatchResult:
    client_order_id: str
    state: OrderState
    reasons: tuple[str, ...] = ()
    closed_trades: tuple[ClosedTrade, ...] = ()


@dataclass
class ReconciliationReport:
    ok: bool
    differences: dict[str, str] = field(default_factory=dict)
    resolved_orders: list[str] = field(default_factory=list)
    closed_trades: list[ClosedTrade] = field(default_factory=list)


class OrderManager:
    def __init__(
        self,
        *,
        ledger: PortfolioLedger,
        risk_state: RiskState,
        gateway: ExchangeGateway,
        store: OrderStore,
        rules: Mapping[str, InstrumentRules],
        slippage_rate: Decimal,
        clock_ms: Callable[[], int],
        max_not_found_attempts: int = 3,
    ) -> None:
        self._ledger = ledger
        self._risk = risk_state
        self._gateway = gateway
        self._store = store
        self._rules = dict(rules)
        self._slippage = slippage_rate
        self._clock = clock_ms
        self._max_not_found = max_not_found_attempts
        # (symbol, kind) -> reason. kinds: "stop" and "position" clear themselves when the
        # condition is gone; "anomaly" needs an operator.
        self.blocks: dict[tuple[str, str], str] = {}

    # ------------------------------------------------------------------------------ read access
    @property
    def ledger(self) -> PortfolioLedger:
        return self._ledger

    @property
    def risk_state(self) -> RiskState:
        return self._risk

    @property
    def store(self) -> OrderStore:
        return self._store

    @property
    def rules(self) -> Mapping[str, InstrumentRules]:
        return dict(self._rules)

    def tracked_symbols(self) -> list[str]:
        """Every symbol the manager must keep an eye on: configured ones and any with a position."""
        held = {p.symbol for a in self._ledger.accounts.values() for p in a.positions.values()}
        return sorted(set(self._rules) | held)

    # ----------------------------------------------------------------------------- blocks
    def is_blocked(self, symbol: str) -> bool:
        return any(sym == symbol for sym, _ in self.blocks)

    def _block(self, symbol: str, kind: str, reason: str) -> None:
        if self.blocks.get((symbol, kind)) != reason:
            self.blocks[(symbol, kind)] = reason
            self._store.system_event("block", f"{symbol} [{kind}]: {reason}", self._clock())

    def _unblock(self, symbol: str, kind: str) -> None:
        if self.blocks.pop((symbol, kind), None) is not None:
            self._store.system_event("unblock", f"{symbol} [{kind}]", self._clock())

    def clear_anomaly(self, symbol: str, *, operator: str, reason: str) -> None:
        """Manual only: an operator has looked at the symbol and accepts the current books."""
        if not operator.strip() or not reason.strip():
            raise ValueError("clearing an anomaly needs an operator name and a reason")
        if (symbol, "anomaly") not in self.blocks:
            raise ValueError(f"{symbol} has no anomaly block")
        del self.blocks[(symbol, "anomaly")]
        self._store.system_event(
            "anomaly_cleared", f"{symbol}: {operator}: {reason}", self._clock()
        )

    def _anomaly(self, symbol: str, reason: str) -> None:
        self._block(symbol, "anomaly", reason)
        self._risk.set_exchange_state_known(False)

    # ------------------------------------------------------------------------- submitting
    def submit_batch(
        self, symbol: str, requests: Sequence[BotRequest], marks: Mapping[str, Decimal]
    ) -> BatchResult:
        now = self._clock()
        self._check_structure(symbol, requests)
        rules = self._rules.get(symbol)
        if rules is None:
            raise ValueError(f"no instrument rules for {symbol}")
        signed = {r.strategy_id: r.signed_quantity for r in requests}
        plan = plan_netting(signed, rules.quantity_step)
        delta = plan.external_sign * plan.external_quantity
        net_before = self._ledger.net_quantity(symbol)
        reduce_only = bool(delta) and net_before * delta < 0 and abs(delta) <= abs(net_before)
        side = "NONE" if plan.external_sign == 0 else ("BUY" if plan.external_sign > 0 else "SELL")
        client_order_id = f"hf-{now}-{self._store.next_sequence():05d}"
        records = {
            r.strategy_id: RequestRecord(
                r.strategy_id,
                r.signed_quantity,
                r.kind,
                r.stop_price,
                r.risk_budget,
                plan.external_capacity.get(r.strategy_id, ZERO),
            )
            for r in requests
        }
        self._store.create_order(
            client_order_id=client_order_id,
            symbol=symbol,
            side=side,
            quantity=plan.external_quantity,
            reduce_only=reduce_only,
            requests=list(records.values()),
            now_ms=now,
        )
        self._store.transition(client_order_id, S.VALIDATING, now)
        reasons = self._validate(client_order_id, symbol, requests, plan, rules, marks.get(symbol))
        if reasons:
            self._store.transition(client_order_id, S.REJECTED, now, detail={"reasons": reasons})
            return BatchResult(client_order_id, S.REJECTED, tuple(reasons))
        self._store.transition(client_order_id, S.APPROVED, now)

        reference = marks[symbol]
        internal = internal_allocations(
            plan,
            reference_price=reference,
            slippage_rate=self._slippage,
            taker_fee_rate=rules.taker_fee_rate,
        )
        persisted, closed = self._apply_to_ledger(symbol, client_order_id, internal, records, now)
        if plan.external_quantity == 0:
            self._store.transition(
                client_order_id,
                S.FILLED,
                now,
                detail={"netted": "fully internal"},
                allocations=persisted,
            )
        else:
            self._store.transition(client_order_id, S.SUBMITTED, now, allocations=persisted)
            order_side: OrderSide = "BUY" if plan.external_sign > 0 else "SELL"
            closed += self._send(
                OrderRequest(
                    client_order_id, symbol, order_side, plan.external_quantity, reduce_only
                )
            )
        self.sync_exchange_stop(symbol)
        return BatchResult(
            client_order_id, self._store.get(client_order_id).state, (), tuple(closed)
        )

    def cancel_order(self, client_order_id: str) -> list[ClosedTrade]:
        """Cancel one of our own open orders. The result is whatever the exchange reports back.

        Fills that happened before the cancel are allocated; nothing is assumed. If the cancel
        fails or times out the order keeps its state and reconcile() resolves it.
        """
        order = self._store.get(client_order_id)
        if order.state not in (S.ACKNOWLEDGED, S.PARTIALLY_FILLED):
            raise ValueError(f"cannot cancel an order in state {order.state}")
        try:
            exchange_order = self._gateway.cancel_order(order.symbol, client_order_id)
        except (GatewayRejectedError, GatewayTimeoutError) as exc:
            self._store.system_event("cancel_failed", f"{client_order_id}: {exc}", self._clock())
            return []
        closed = self._apply_exchange(client_order_id, exchange_order)
        self.sync_exchange_stop(order.symbol)
        return closed

    @staticmethod
    def _check_structure(symbol: str, requests: Sequence[BotRequest]) -> None:
        if not requests:
            raise ValueError("empty batch")
        if any(r.symbol != symbol for r in requests):
            raise ValueError("a batch covers exactly one symbol")
        if len({r.strategy_id for r in requests}) != len(requests):
            raise ValueError("one request per bot per batch")

    def _validate(
        self,
        client_order_id: str,
        symbol: str,
        requests: Sequence[BotRequest],
        plan: NettingPlan,
        rules: InstrumentRules,
        reference: Decimal | None,
    ) -> list[str]:
        reasons: list[str] = []
        if reference is None or reference <= 0:
            return ["no valid reference price"]
        entries = [r for r in requests if r.kind == "ENTRY"]
        if entries:
            if not self._risk.exchange_state_known:
                reasons.append("exchange state is unknown")
            if self._risk.kill_switch_active:
                reasons.append("kill switch is active")
            if self.is_blocked(symbol):
                reasons.append(f"{symbol} is blocked: {self._block_text(symbol)}")
            reasons += [
                f"{r.strategy_id} is paused" for r in entries if r.strategy_id in self._risk.paused
            ]
        busy = [
            o.client_order_id
            for o in self._store.active_orders()
            if o.symbol == symbol and o.client_order_id != client_order_id
        ]
        if busy:
            reasons.append(f"unresolved order in {symbol}: {busy[0]}")
        for r in requests:
            position = self._ledger.account(r.strategy_id).positions.get(symbol)
            if r.kind == "ENTRY" and position is not None:
                reasons.append(f"{r.strategy_id} already holds {symbol}")
            if r.kind == "EXIT":
                if position is None:
                    reasons.append(f"{r.strategy_id} has no position to exit in {symbol}")
                elif position.signed_quantity * r.signed_quantity >= 0:
                    reasons.append(f"{r.strategy_id} exit is not opposite to its position")
                elif abs(r.signed_quantity) > position.quantity:
                    reasons.append(f"{r.strategy_id} exit is larger than its position")
        external = plan.external_quantity
        if external > 0 and (
            external < rules.min_quantity or external * reference < rules.min_notional_usdt
        ):
            reasons.append(f"net order {external} is below the exchange minimum")
        return reasons

    def _block_text(self, symbol: str) -> str:
        return "; ".join(f"[{k}] {v}" for (s, k), v in self.blocks.items() if s == symbol)

    def _send(self, request: OrderRequest) -> list[ClosedTrade]:
        cid = request.client_order_id
        try:
            exchange_order = self._gateway.submit_market_order(request)
        except GatewayRejectedError as exc:
            self._store.transition(cid, S.REJECTED, self._clock(), detail={"error": str(exc)})
            return []
        except GatewayTimeoutError as exc:
            # No retry. The order may exist; reconcile() resolves it by querying the exchange.
            self._store.transition(cid, S.UNKNOWN, self._clock(), detail={"error": str(exc)})
            return []
        return self._apply_exchange(cid, exchange_order)

    # ----------------------------------------------------------------- applying exchange state
    def _apply_exchange(self, client_order_id: str, ex: ExchangeOrder) -> list[ClosedTrade]:
        now = self._clock()
        order = self._store.get(client_order_id)
        symbol = order.symbol
        delta = ex.filled_quantity - order.filled_quantity
        fee_increment = ex.fee - order.fee_total
        if (
            delta < 0
            or ex.filled_quantity > order.quantity
            or (delta > 0 and (fee_increment < 0 or ex.avg_price <= 0))
        ):
            self._anomaly(symbol, f"inconsistent exchange report for {client_order_id}")
            return []
        new_state = self._state_for(order, ex)
        if new_state is None:
            self._anomaly(symbol, f"unusable exchange status for {client_order_id}")
            return []
        if new_state not in TRANSITIONS[order.state]:
            if delta == 0:
                return []  # nothing new (for example OPEN again for an acknowledged order)
            self._anomaly(
                symbol, f"{order.state} -> {new_state} with a new fill on {client_order_id}"
            )
            return []

        updates: dict[str, Any] = {}
        if ex.exchange_order_id:
            updates["exchange_order_id"] = ex.exchange_order_id
        persisted: list[AllocationRecord] = []
        closed: list[ClosedTrade] = []
        if delta > 0:
            rules = self._rules[symbol]
            records = {r.strategy_id: r for r in self._store.requests(client_order_id)}
            done: dict[str, Decimal] = {}
            for a in self._store.allocations(client_order_id):
                if not a.internal:
                    done[a.strategy_id] = done.get(a.strategy_id, ZERO) + abs(a.signed_quantity)
            remaining = {
                sid: r.external_capacity - done.get(sid, ZERO)
                for sid, r in records.items()
                if r.external_capacity > 0
            }
            parts = allocate_increment(remaining, delta, rules.quantity_step)
            price = (
                ex.avg_price * ex.filled_quantity - order.avg_price * order.filled_quantity
            ) / delta
            fees = split_amount(fee_increment, parts)
            sign = 1 if order.side == "BUY" else -1
            fills = [
                FillAllocation(sid, sign * parts[sid], price, fees[sid], False)
                for sid in sorted(parts)
                if parts[sid] > 0
            ]
            persisted, closed = self._apply_to_ledger(symbol, client_order_id, fills, records, now)
            updates.update(
                filled_quantity=ex.filled_quantity, avg_price=ex.avg_price, fee_total=ex.fee
            )
        self._store.transition(
            client_order_id,
            new_state,
            now,
            detail={"status": ex.status, "filled": str(ex.filled_quantity)},
            updates=updates,
            allocations=persisted,
        )
        return closed

    @staticmethod
    def _state_for(order: OrderRecord, ex: ExchangeOrder) -> OrderState | None:
        filled = ex.filled_quantity
        if order.quantity > 0 and filled >= order.quantity:
            return S.FILLED
        if ex.status == "FILLED":
            return None  # claims filled but the quantity says otherwise
        if ex.status == "TERMINAL":
            return S.CANCELED
        if ex.status == "PARTIAL" or filled > 0:
            return S.PARTIALLY_FILLED
        if ex.status == "OPEN":
            return S.ACKNOWLEDGED
        return None

    def _apply_to_ledger(
        self,
        symbol: str,
        client_order_id: str,
        fills: Sequence[FillAllocation],
        records: Mapping[str, RequestRecord],
        now: int,
        reason: str = "signal",
    ) -> tuple[list[AllocationRecord], list[ClosedTrade]]:
        persisted: list[AllocationRecord] = []
        closed: list[ClosedTrade] = []
        for fill in fills:
            record = records[fill.strategy_id]
            stop: Decimal | None = None
            budget: Decimal | None = None
            if record.kind == "ENTRY":
                stop = record.stop_price
                if record.risk_budget is not None:
                    budget = (
                        record.risk_budget * abs(fill.signed_quantity) / abs(record.signed_quantity)
                    )
            try:
                trade = self._ledger.apply_fill(
                    fill.strategy_id,
                    symbol,
                    fill.signed_quantity,
                    fill.price,
                    fill.fee,
                    now,
                    stop_price=stop,
                    risk_budget=budget,
                    reason=reason,
                )
            except LedgerError as exc:
                self._anomaly(symbol, f"ledger refused a fill of {client_order_id}: {exc}")
                raise
            persisted.append(
                AllocationRecord(
                    client_order_id,
                    fill.strategy_id,
                    symbol,
                    fill.signed_quantity,
                    fill.price,
                    fill.fee,
                    fill.internal,
                    stop,
                    budget,
                    reason,
                    now,
                )
            )
            if trade is not None:
                closed.append(trade)
                self._risk.on_trade_closed(trade, now)
        return persisted, closed

    # --------------------------------------------------------------------- exchange stop (D-3)
    def sync_exchange_stop(self, symbol: str) -> None:
        """Make the exchange stop match the rule in docs/account_model.md section 4."""
        try:
            target = target_exchange_stop(self._ledger, symbol)
            current = self._gateway.get_stop(symbol)
            action = plan_stop_update(symbol, current, target)
            if action.kind == "PLACE" and target is not None:
                self._gateway.place_stop(target)
            elif action.kind == "REPLACE" and current is not None and target is not None:
                self._gateway.replace_stop(current, target)
            elif action.kind == "CANCEL":
                self._gateway.cancel_stop(symbol)
        except (GatewayRejectedError, GatewayTimeoutError, LedgerError) as exc:
            self._block(symbol, "stop", f"protective stop not in place: {exc}")
            return
        self._unblock(symbol, "stop")

    # ------------------------------------------------------------ non-fill changes to the books
    def move_stop(self, strategy_id: str, symbol: str, new_stop: Decimal) -> None:
        """Tighten one bot's virtual stop, persist it, and bring the exchange stop in line."""
        self._ledger.move_stop(strategy_id, symbol, new_stop)  # refuses widening
        self._persist_ledger_event(
            "stop_move", symbol, new_stop, strategy_id=strategy_id, label=f"stop of {strategy_id}"
        )
        self.sync_exchange_stop(symbol)

    def apply_funding(self, symbol: str, rate: Decimal, mark_price: Decimal) -> Decimal:
        """Charge or credit one funding payment to the bots holding ``symbol``, and persist it."""
        total = self._ledger.apply_funding(symbol, rate, mark_price)
        self._persist_ledger_event(
            "funding", symbol, rate, mark_price=mark_price, label=f"funding of {symbol}"
        )
        return total

    def _persist_ledger_event(
        self,
        kind: str,
        symbol: str,
        value: Decimal,
        *,
        strategy_id: str | None = None,
        mark_price: Decimal | None = None,
        label: str,
    ) -> None:
        try:
            self._store.record_ledger_event(
                kind, symbol, value, self._clock(), strategy_id=strategy_id, mark_price=mark_price
            )
        except Exception as exc:
            # The books changed in memory but not on disk: a restart would lose this change.
            self._anomaly(symbol, f"{label} was applied but could not be saved: {exc}")
            raise

    # ------------------------------------------------------------------------ reconciliation
    def recover(self) -> None:
        """After a restart: settle orders that never left the process, mark in-flight UNKNOWN."""
        now = self._clock()
        for order in self._store.active_orders():
            cid = order.client_order_id
            if order.state == S.CREATED:
                self._store.transition(cid, S.VALIDATING, now, detail={"recovered": True})
                self._store.transition(cid, S.REJECTED, now, detail={"recovered": "not validated"})
            elif order.state == S.VALIDATING:
                self._store.transition(cid, S.REJECTED, now, detail={"recovered": "not approved"})
            elif order.state == S.APPROVED:
                self._store.transition(cid, S.CANCELED, now, detail={"recovered": "never sent"})
            elif order.state == S.SUBMITTED:
                self._store.transition(cid, S.UNKNOWN, now, detail={"recovered": "in flight"})
        self._risk.set_exchange_state_known(False)

    def reconcile(self) -> ReconciliationReport:
        started = self._clock()
        report = ReconciliationReport(ok=True)
        for order in self._store.active_orders():
            if order.state in (S.CREATED, S.VALIDATING, S.APPROVED):
                continue  # not in flight; recover() handles these after a restart
            before = order.state
            self._refresh_order(order, report)
            if self._store.get(order.client_order_id).state != before:
                report.resolved_orders.append(order.client_order_id)

        pending = {o.symbol for o in self._store.active_orders()}
        symbols = set(self._rules) | {
            p.symbol for a in self._ledger.accounts.values() for p in a.positions.values()
        }
        for symbol in sorted(symbols):
            if symbol in pending:
                report.differences[symbol] = "unresolved order in flight"
                continue
            self._check_position(symbol, report)

        unresolved = bool(self._store.active_orders())
        anomaly = any(kind == "anomaly" for _, kind in self.blocks)
        report.ok = not report.differences and not unresolved and not anomaly
        self._risk.set_exchange_state_known(report.ok)
        self._store.record_reconciliation(
            started, self._clock(), "ok" if report.ok else "differences", report.differences
        )
        return report

    def _refresh_order(self, order: OrderRecord, report: ReconciliationReport) -> None:
        cid = order.client_order_id
        now = self._clock()
        state = order.state
        if state == S.SUBMITTED:
            order = self._store.transition(cid, S.UNKNOWN, now, detail={"reason": "in flight"})
            state = S.UNKNOWN
        if state == S.UNKNOWN:
            order = self._store.transition(cid, S.RECONCILING, now)
            state = S.RECONCILING
        try:
            ex = self._gateway.query_order(order.symbol, cid)
        except GatewayTimeoutError as exc:
            if state == S.RECONCILING:
                self._store.transition(cid, S.UNKNOWN, self._clock(), detail={"query": str(exc)})
            report.differences[order.symbol] = f"cannot query {cid}"
            return
        if ex is None:
            if state != S.RECONCILING:
                self._anomaly(order.symbol, f"exchange does not know {cid} ({state})")
                return
            attempts = order.recon_attempts + 1
            if attempts >= self._max_not_found and self._position_matches_booked_fills(
                order.symbol
            ):
                # "Not found" alone proves nothing: the exchange may have filled it
                # (VST, 2026-12-03). Reject only when the exchange position is exactly
                # what the books hold, so the order cannot have changed it.
                self._store.transition(
                    cid,
                    S.REJECTED,
                    self._clock(),
                    detail={"reason": f"not found at the exchange {attempts} times"},
                    updates={"recon_attempts": attempts},
                )
            elif attempts >= self._max_not_found:
                self._store.transition(
                    cid,
                    S.UNKNOWN,
                    self._clock(),
                    detail={"reason": f"not found {attempts} times, position differs"},
                    updates={"recon_attempts": attempts},
                )
                self._anomaly(
                    order.symbol,
                    f"{cid} is not found at the exchange, but the exchange position of "
                    f"{order.symbol} differs from the booked fills: it may have filled; "
                    "not rejected, operator review needed",
                )
            else:
                self._store.transition(
                    cid,
                    S.UNKNOWN,
                    self._clock(),
                    detail={"reason": "not found yet"},
                    updates={"recon_attempts": attempts},
                )
            return
        report.closed_trades += self._apply_exchange(cid, ex)

    def _position_matches_booked_fills(self, symbol: str) -> bool:
        """True when the exchange net position equals the sum of every external fill we booked.

        Internal crosses never reach the exchange, so they are left out. Stop fills booked by
        reconciliation are external (``internal=False``) and are included. Unknown or unreadable:
        False, so the caller fails closed.
        """
        try:
            exchange_net = self._gateway.net_position(symbol)
        except GatewayTimeoutError:
            return False
        booked = sum(
            (
                a.signed_quantity
                for a in self._store.allocations()
                if a.symbol == symbol and not a.internal
            ),
            ZERO,
        )
        return exchange_net == booked

    def _check_position(self, symbol: str, report: ReconciliationReport) -> None:
        try:
            exchange_net = self._gateway.net_position(symbol)
        except GatewayTimeoutError:
            report.differences[symbol] = "exchange position unavailable"
            return
        ledger_net = self._ledger.net_quantity(symbol)
        if exchange_net == ledger_net:
            self._unblock(symbol, "position")
        else:
            fill = self._gateway.pop_stop_fill(symbol) if exchange_net == 0 else None
            if fill is not None and fill.quantity == abs(ledger_net):
                report.closed_trades += self._book_stop_fill(symbol, fill)
                self._unblock(symbol, "position")
            else:
                text = f"exchange position {exchange_net} != ledger {ledger_net}"
                self._block(symbol, "position", text)
                report.differences[symbol] = text
                return
        self.sync_exchange_stop(symbol)

    def _book_stop_fill(self, symbol: str, fill: StopFill) -> list[ClosedTrade]:
        """The exchange stop fired while the app was not looking (account_model section 4)."""
        now = self._clock()
        positions = sorted(self._ledger.positions_in(symbol), key=lambda p: p.strategy_id)
        fees = split_amount(fill.fee, {p.strategy_id: p.quantity for p in positions})
        cid = f"hfs-{now}-{self._store.next_sequence():05d}"
        persisted = [
            AllocationRecord(
                cid,
                p.strategy_id,
                symbol,
                -p.signed_quantity,
                fill.price,
                fees[p.strategy_id],
                False,
                None,
                None,
                "exchange_stop",
                now,
            )
            for p in positions
        ]
        self._store.create_order(
            client_order_id=cid,
            symbol=symbol,
            side="NONE",
            quantity=ZERO,
            reduce_only=False,
            requests=[],
            now_ms=now,
        )
        self._store.transition(cid, S.VALIDATING, now)
        self._store.transition(cid, S.APPROVED, now)
        trades = allocate_exchange_stop_trigger(self._ledger, symbol, fill.price, fill.fee, now)
        self._store.transition(
            cid,
            S.FILLED,
            now,
            detail={"exchange_stop_fill": str(fill.price)},
            allocations=persisted,
        )
        self._risk.on_exchange_stop(trades, now)
        return trades


def rebuild_ledger(store: OrderStore, initial_equity: Mapping[str, Decimal]) -> PortfolioLedger:
    """Rebuild bot positions and PnL by replaying fills, stop moves and funding in order.

    Stop moves and funding payments sit between fills according to ``after_allocation_id``.
    """
    ledger = PortfolioLedger(initial_equity)
    events: dict[int, list[LedgerEventRecord]] = {}
    for event in store.ledger_events():
        events.setdefault(event.after_allocation_id, []).append(event)

    def replay(after: int) -> None:
        for e in events.pop(after, []):
            if e.kind == "stop_move" and e.strategy_id is not None:
                ledger.move_stop(e.strategy_id, e.symbol, e.value)
            elif e.kind == "funding" and e.mark_price is not None:
                ledger.apply_funding(e.symbol, e.value, e.mark_price)

    replay(0)
    for a in store.allocations():
        ledger.apply_fill(
            a.strategy_id,
            a.symbol,
            a.signed_quantity,
            a.price,
            a.fee,
            a.time_ms,
            stop_price=a.stop_price,
            risk_budget=a.risk_budget,
            reason=a.reason,
        )
        replay(a.row_id)
    if events:
        raise LedgerError(
            f"ledger events refer to fills that do not exist: after ids {sorted(events)}"
        )
    return ledger
