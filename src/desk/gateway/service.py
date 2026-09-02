"""DeskService: order entry, pre-trade risk, kill switch, marks and snapshots.

Concurrency model: one asyncio lock serialises everything that reads and then changes desk state
(risk check + reserve + persist, fills, kill-switch transitions, snapshots). The gateway is the
single writer, so the lock is enough; there is no cross-process race to handle. Publishing to the
venue happens after the database commit; orders left in NEW by a crash in between are re-sent on
start-up and the venue de-duplicates by order id.
"""

from __future__ import annotations

import asyncio
import time
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from uuid import UUID, uuid4

from desk.domain.enums import KillSwitchStatus, OrderEventType, OrderStatus
from desk.domain.models import Order, OrderRequest, Quote
from desk.domain.positions import book_pnl
from desk.domain.risk import breaker, rate_limit
from desk.domain.risk.checks import RiskContext
from desk.domain.risk.engine import RiskDecision, evaluate
from desk.domain.risk.kill_switch import (
    KillSwitchState,
    KillSwitchTransition,
    engage,
    initial_state,
    on_equity,
    release,
)
from desk.domain.risk.limits import RiskLimits
from desk.domain.state_machine import OrderEvent, apply_event, request_cancel
from desk.gateway.execution import ExecReportsMixin
from desk.gateway.marketdata import MarketData
from desk.gateway.publisher import VenuePublisher
from desk.gateway.records import OrderEventRecord, RiskEventRecord, Snapshot
from desk.gateway.repository import Repository
from desk.gateway.snapshots import build_snapshot
from desk.gateway.state import DeskState
from desk.logs import get_logger

log = get_logger(__name__)


class IdempotencyConflictError(Exception):
    """Same client order id, different order: refuse rather than guess which one was meant."""


class OrderNotFoundError(Exception):
    pass


class OrderNotCancellableError(Exception):
    pass


@dataclass(frozen=True, slots=True)
class SubmitResult:
    order: Order
    duplicate: bool
    decision: RiskDecision | None


class DeskService(ExecReportsMixin):
    def __init__(
        self,
        *,
        repo: Repository,
        publisher: VenuePublisher,
        limits: RiskLimits,
        market: MarketData,
        snapshot_interval_s: float = 10.0,
        wall_clock: Callable[[], float] = time.monotonic,
        id_factory: Callable[[], UUID] = uuid4,
    ) -> None:
        self.repo = repo
        self.publisher = publisher
        self.limits = limits
        self.market = market
        self.state = DeskState()
        self.lock = asyncio.Lock()
        self._wall = wall_clock
        self._ids = id_factory
        self._snapshot_every = timedelta(seconds=snapshot_interval_s)
        self._next_snapshot: datetime | None = None

    # ---- lifecycle --------------------------------------------------------------------------

    async def start(self) -> None:
        """Rebuild state from Postgres and re-send orders the venue may never have seen."""
        for pos in await self.repo.load_positions():
            self.state.positions[(pos.strategy_id, pos.symbol)] = pos
        for order in await self.repo.load_open_orders():
            self.state.put_order(order)
        self.state.ledger_seq = await self.repo.max_ledger_seq()
        self.state.kill_switch = await self._restore_kill_switch()
        unsent = [o for o in self.state.open_orders.values() if o.status is OrderStatus.NEW]
        for order in unsent:
            await self.publisher.send_new(order)
        log.info(
            "gateway_state_loaded",
            positions=len(self.state.positions),
            open_orders=len(self.state.open_orders),
            resent=len(unsent),
            ledger_seq=self.state.ledger_seq,
            kill_switch=self.state.kill_switch.status if self.state.kill_switch else None,
        )

    async def _restore_kill_switch(self) -> KillSwitchState | None:
        """Last persisted state; the peak may have risen since, so take the snapshot peak too."""
        state = await self.repo.latest_kill_switch()
        peak = await self.repo.latest_desk_peak()
        if state is not None and peak is not None and state.status is KillSwitchStatus.ARMED:
            state = state.model_copy(update={"peak_equity": max(state.peak_equity, peak)})
        return state

    def sim_now(self) -> datetime:
        return self.market.now or datetime.now(UTC)

    # ---- order entry ------------------------------------------------------------------------

    async def submit(self, req: OrderRequest) -> SubmitResult:
        """Check, reserve and record an order.

        The critical section is in-memory only: the risk decision and the reservation of the
        order's exposure happen under the lock, the database write after it. Concurrent orders
        therefore see each other's reservations (never a stale book), while Postgres round trips
        run in parallel. If the write fails, the reservation is rolled back.
        """
        started = time.perf_counter()
        key = (req.strategy_id, req.client_order_id)
        stored = None
        if key not in self.state.by_client:  # orders from before a restart live only in Postgres
            stored = await self.repo.get_order_by_client_id(*key)
        async with self.lock:
            existing = self.state.by_client.get(key) or stored
            if existing is not None:
                return self._replay(existing, req)
            order, decision = self._decide(req)
            self.state.put_order(order)
            if decision.accepted:
                self.state.created_mono[order.order_id] = self._wall()
        latency_us = int((time.perf_counter() - started) * 1e6)
        try:
            await self._persist_new(order, decision, latency_us)
        except Exception:
            self.state.forget(order)
            raise
        if decision.accepted:
            await self.publisher.send_new(order)
        return SubmitResult(order, duplicate=False, decision=decision)

    def _replay(self, existing: Order, req: OrderRequest) -> SubmitResult:
        if not existing.to_request().same_economics(req):
            raise IdempotencyConflictError(
                f"client_order_id {req.client_order_id} already used for another order"
            )
        return SubmitResult(existing, duplicate=True, decision=None)

    def risk_context(self, strategy_id: str) -> RiskContext:
        ks = self.state.kill_switch
        return RiskContext(
            now_sim=self.sim_now(),
            now_wall=self._wall(),
            quotes=self.market.quotes,
            sigma_1m=self.market.sigma_1m(),
            covariance=self.market.covariance(),
            strategy_books=self.state.books(strategy_id),
            desk_books=self.state.books(),
            kill_switch=ks.status if ks else KillSwitchStatus.ARMED,
            breaker=self.state.breakers.get(strategy_id, breaker.BreakerState()),
            rate=self.state.rate.get(strategy_id, rate_limit.RateWindow()),
        )

    def _decide(self, req: OrderRequest) -> tuple[Order, RiskDecision]:
        ctx = self.risk_context(req.strategy_id)
        decision = evaluate(req, ctx, self.limits)
        sid = req.strategy_id
        self.state.rate[sid] = rate_limit.record(ctx.rate, ctx.now_wall)
        now = ctx.now_sim
        order = Order(
            order_id=self._ids(),
            **req.model_dump(),
            arrival_mid=decision.arrival_mid,
            created_ts=now,
            updated_ts=now,
        )
        if not decision.accepted:
            reject = OrderEvent(
                type=OrderEventType.REJECT, ts=now, reason=decision.reason, detail=decision.detail
            )
            order = apply_event(order, reject)
            self._count_reject(sid, ctx.now_wall)
        return order, decision

    def _count_reject(self, strategy_id: str, now_wall: float) -> bool:
        current = self.state.breakers.get(strategy_id, breaker.BreakerState())
        new, tripped = breaker.record_reject(current, now_wall, self.limits.breaker)
        self.state.breakers[strategy_id] = new
        if tripped:
            log.warning("reject_storm_breaker_tripped", strategy_id=strategy_id)
        return tripped

    async def _persist_new(self, order: Order, decision: RiskDecision, latency_us: int) -> None:
        events = [
            OrderEventRecord(
                order_id=order.order_id, event_type="CREATED", from_status=None,
                to_status=OrderStatus.NEW.value, version=1, sim_ts=order.created_ts,
            )
        ]  # fmt: skip
        if order.status is OrderStatus.REJECTED:
            events.append(
                OrderEventRecord(
                    order_id=order.order_id, event_type=OrderEventType.REJECT.value,
                    from_status=OrderStatus.NEW.value, to_status=order.status.value,
                    version=order.version, sim_ts=order.updated_ts, detail=order.reject_detail,
                )
            )  # fmt: skip
        risk = RiskEventRecord(
            sim_ts=order.created_ts,
            event="ORDER_CHECK",
            decision="ACCEPT" if decision.accepted else "REJECT",
            reason=decision.reason.value if decision.reason else None,
            failed_check=decision.failed_check,
            detail=decision.detail,
            latency_us=latency_us,
            order_id=order.order_id,
            client_order_id=order.client_order_id,
            strategy_id=order.strategy_id,
            symbol=order.symbol,
            metrics=decision.metrics,
        )
        await self.repo.insert_order(order, events, risk, latency_us)
        sid = order.strategy_id
        if breaker.is_tripped(self.state.breakers.get(sid, breaker.BreakerState()), self._wall()):
            await self._record_breaker_trip_once(order)

    async def _record_breaker_trip_once(self, order: Order) -> None:
        state = self.state.breakers[order.strategy_id]
        if state.reject_times:  # only the reject that tripped it leaves an empty window
            return
        await self.repo.record_risk_event(
            RiskEventRecord(
                sim_ts=order.created_ts, event="BREAKER_TRIP", decision="INFO",
                reason="REJECT_STORM", strategy_id=order.strategy_id,
                detail=f"{self.limits.breaker.max_rejects} rejects in "
                f"{self.limits.breaker.window_s}s; blocked {self.limits.breaker.cooldown_s}s",
            )
        )  # fmt: skip

    # ---- cancels ----------------------------------------------------------------------------

    async def get_order(self, order_id: UUID) -> Order:
        """Newest version: memory first (it can be ahead of a deferred database write)."""
        order = self.state.latest.get(order_id) or await self.repo.get_order(order_id)
        if order is None:
            raise OrderNotFoundError(str(order_id))
        return order

    async def cancel(self, order_id: UUID) -> Order:
        known = await self.get_order(order_id)
        async with self.lock:
            # Re-read under the lock: a fill or cancel may have landed while we waited, and
            # acting on the stale copy would put a finished order back in the open book.
            order = self.state.latest.get(order_id) or known
            if order.status.is_terminal:
                raise OrderNotCancellableError(f"order is {order.status}")
            if order.cancel_requested:
                return order
            flagged = request_cancel(order)
            self.state.put_order(flagged)
        await self.repo.update_order(flagged, self._cancel_event(order, flagged, "client cancel"))
        await self.publisher.send_cancel(flagged)
        return flagged

    def _cancel_event(self, order: Order, flagged: Order, why: str) -> OrderEventRecord:
        return OrderEventRecord(
            order_id=order.order_id,
            event_type="CANCEL_REQUESTED",
            from_status=order.status.value,
            to_status=order.status.value,
            version=flagged.version,
            sim_ts=self.sim_now(),
            detail=why,
        )

    async def _request_cancel_locked(self, order: Order, why: str) -> Order:
        flagged = request_cancel(order)
        await self.repo.update_order(flagged, self._cancel_event(order, flagged, why))
        self.state.put_order(flagged)
        return flagged

    async def _cancel_all_locked(self, why: str) -> list[Order]:
        flagged = []
        for order in list(self.state.open_orders.values()):
            if not order.cancel_requested:
                flagged.append(await self._request_cancel_locked(order, why))
        return flagged

    # ---- kill switch ------------------------------------------------------------------------

    def equity(self) -> Decimal:
        pnl = book_pnl(self.state.positions.values(), self.market.mids())
        return self.limits.desk.capital + pnl.total

    def _ks(self) -> KillSwitchState:
        if self.state.kill_switch is None:
            self.state.kill_switch = initial_state(self.equity(), self.sim_now())
        return self.state.kill_switch

    async def _apply_ks(
        self, new: KillSwitchState, transition: KillSwitchTransition | None
    ) -> None:
        self.state.kill_switch = new
        if transition is None:
            return
        log.warning(
            "kill_switch_transition", frm=transition.from_status, to=transition.to_status,
            trigger=transition.trigger, equity=str(transition.equity), detail=transition.detail,
        )  # fmt: skip
        await self.repo.record_kill_switch(transition, new)
        if not new.allows_new_risk:
            cancelled = await self._cancel_all_locked(f"kill switch {new.status}")
            for order in cancelled:
                await self.publisher.send_cancel(order)

    async def engage_kill_switch(self, reason: str) -> KillSwitchState:
        async with self.lock:
            new, transition = engage(self._ks(), self.sim_now(), self.equity(), reason)
            await self._apply_ks(new, transition)
            return new

    async def release_kill_switch(self, reason: str) -> KillSwitchState:
        async with self.lock:
            new, transition = release(self._ks(), self.sim_now(), self.equity(), reason)
            await self._apply_ks(new, transition)
            return new

    def kill_switch_state(self) -> KillSwitchState:
        return self._ks()

    # ---- market data and snapshots ------------------------------------------------------------

    async def on_quote(self, quote: Quote) -> None:
        self.market.update(quote)
        now = self.sim_now()
        new, transition = on_equity(self._ks(), self.equity(), now, self.limits.kill_switch)
        if transition is not None:
            async with self.lock:
                await self._apply_ks(new, transition)
        else:
            self.state.kill_switch = new
        if self._next_snapshot is None:
            self._next_snapshot = now
        if now >= self._next_snapshot:
            self._next_snapshot = now + self._snapshot_every
            await self.take_snapshot()

    def current_snapshot(self) -> Snapshot:
        return build_snapshot(
            now=self.sim_now(),
            ledger_seq=self.state.ledger_seq,
            positions=self.state.positions.values(),
            marks=self.market.mids(),
            limits=self.limits,
            cov=self.market.covariance(),
            kill_switch=self.state.kill_switch,
        )

    async def take_snapshot(self) -> Snapshot:
        async with self.lock:  # a consistent cut: positions and ledger watermark together
            snap = self.current_snapshot()
        await self.repo.insert_snapshot(snap)
        return snap
