"""Handling of execution reports from the venue: acks, fills, cancels, rejects and funding.

Delivery is at-least-once (Redis consumer groups replay un-acked entries after a restart), so
every handler is idempotent: duplicate fills are caught by the exec_id unique key, duplicate
funding by funding_id, and a replayed ack or cancel shows up as an illegal transition, which is
logged and ignored.
"""

from __future__ import annotations

import asyncio
from collections.abc import Callable, Coroutine
from typing import TYPE_CHECKING, Any
from uuid import UUID

from desk.domain.enums import ExecType, Liquidity, OrderEventType
from desk.domain.models import ExecReport, Fill, Order
from desk.domain.positions import apply_fill, apply_funding
from desk.domain.state_machine import IllegalTransition, OrderEvent, apply_event
from desk.gateway.records import OrderEventRecord, RiskEventRecord
from desk.logs import get_logger

if TYPE_CHECKING:
    from desk.domain.risk.limits import RiskLimits
    from desk.gateway.publisher import VenuePublisher
    from desk.gateway.repository import Repository
    from desk.gateway.state import DeskState

log = get_logger(__name__)


class ExecReportsMixin:
    repo: Repository
    publisher: VenuePublisher
    limits: RiskLimits
    state: DeskState
    lock: asyncio.Lock
    _wall: Callable[[], float]

    def _count_reject(self, strategy_id: str, now_wall: float) -> bool:
        raise NotImplementedError

    async def on_exec_report(self, report: ExecReport) -> None:
        """Apply one venue report. Ledger events (fills, funding) are written under the lock,
        because they take the next ledger sequence number and move positions. Pure status
        changes (ack, cancel, reject) update memory under the lock and write afterwards: the
        orders table keeps the highest version, so a late write cannot overwrite a newer one."""
        deferred: list[Coroutine[Any, Any, None]] = []
        async with self.lock:
            if report.exec_type is ExecType.FUNDING:
                await self._on_funding(report)
                return
            if report.exec_type is ExecType.CANCEL_REJECTED:
                log.info("cancel_rejected", order_id=str(report.order_id), reason=report.reason)
                return
            order = await self._load_order(report.order_id)
            if order is None:
                log.error("report_for_unknown_order", order_id=str(report.order_id))
                return
            try:
                deferred = await self._dispatch(order, report)
            except IllegalTransition as exc:
                await self._on_illegal(order, report, exc)
        for write in deferred:
            await write

    async def _load_order(self, order_id: UUID | None) -> Order | None:
        if order_id is None:
            return None
        return self.state.open_orders.get(order_id) or await self.repo.get_order(order_id)

    async def _dispatch(self, order: Order, report: ExecReport) -> list[Coroutine[Any, Any, None]]:
        if report.exec_type is ExecType.ACK:
            return [self._transition(order, OrderEvent(type=OrderEventType.ACK, ts=report.ts))]
        if report.exec_type is ExecType.FILL:
            await self._on_fill(order, report)
            return []
        if report.exec_type is ExecType.CANCELLED:
            event = OrderEvent(type=OrderEventType.CANCEL, ts=report.ts, detail=report.reason)
            return [self._transition(order, event)]
        if report.exec_type is ExecType.REJECTED:
            event = OrderEvent(type=OrderEventType.REJECT, ts=report.ts, detail=report.reason)
            return [self._transition(order, event), self._venue_reject(order, report)]
        return []

    def _transition(self, order: Order, event: OrderEvent) -> Coroutine[Any, Any, None]:
        """Apply the event in memory now (raises IllegalTransition); return the deferred write."""
        new = apply_event(order, event)
        ack_ms = None
        if event.type is OrderEventType.ACK and order.order_id in self.state.created_mono:
            ack_ms = (self._wall() - self.state.created_mono[order.order_id]) * 1000.0
        record = OrderEventRecord(
            order_id=order.order_id, event_type=event.type.value, from_status=order.status.value,
            to_status=new.status.value, version=new.version, sim_ts=event.ts, detail=event.detail,
        )  # fmt: skip
        self.state.put_order(new)
        return self.repo.update_order(new, record, ack_latency_ms=ack_ms)

    async def _on_fill(self, order: Order, report: ExecReport) -> None:
        if report.exec_id is None or report.price is None:
            log.error("malformed_fill", order_id=str(order.order_id))
            return
        fill = Fill(
            exec_id=report.exec_id, order_id=order.order_id, strategy_id=order.strategy_id,
            symbol=order.symbol, side=order.side, qty=report.qty, price=report.price,
            fee=report.fee, liquidity=report.liquidity or Liquidity.TAKER, ts=report.ts,
        )  # fmt: skip
        new = apply_event(
            order,
            OrderEvent(type=OrderEventType.FILL, ts=report.ts, qty=fill.qty, price=fill.price),
        )
        seq = self.state.ledger_seq + 1
        position = apply_fill(self.state.position(order.strategy_id, order.symbol), fill, seq=seq)
        record = OrderEventRecord(
            order_id=order.order_id, event_type="FILL", from_status=order.status.value,
            to_status=new.status.value, version=new.version, sim_ts=report.ts, qty=fill.qty,
            price=fill.price, detail=report.exec_id,
        )  # fmt: skip
        if not await self.repo.record_fill(seq, fill, new, position, record):
            log.info("duplicate_fill_ignored", exec_id=report.exec_id)
            return
        self.state.ledger_seq = seq
        self.state.positions[(position.strategy_id, position.symbol)] = position
        self.state.put_order(new)

    async def _on_funding(self, report: ExecReport) -> None:
        payment = report.funding
        if payment is None:
            return
        seq = self.state.ledger_seq + 1
        position = apply_funding(self.state.position(payment.strategy_id, payment.symbol), payment)
        if not await self.repo.record_funding(seq, payment, position):
            log.info("duplicate_funding_ignored", funding_id=payment.funding_id)
            return
        self.state.ledger_seq = seq
        self.state.positions[(position.strategy_id, position.symbol)] = position
        log.info("funding_settled", funding_id=payment.funding_id, amount=str(payment.amount))

    def _venue_reject(self, order: Order, report: ExecReport) -> Coroutine[Any, Any, None]:
        self._count_reject(order.strategy_id, self._wall())
        return self.repo.record_risk_event(
            RiskEventRecord(
                sim_ts=report.ts, event="VENUE_REJECT", decision="REJECT",
                reason="VENUE_REJECT", detail=report.reason, order_id=order.order_id,
                client_order_id=order.client_order_id, strategy_id=order.strategy_id,
                symbol=order.symbol,
            )
        )  # fmt: skip

    async def _on_illegal(self, order: Order, report: ExecReport, exc: IllegalTransition) -> None:
        is_fill = report.exec_type is ExecType.FILL and report.exec_id is not None
        if is_fill and await self.repo.fill_exists(str(report.exec_id)):
            log.info("duplicate_fill_ignored", exec_id=report.exec_id)
            return
        log.warning(
            "illegal_transition_refused", order_id=str(order.order_id), status=order.status,
            exec_type=report.exec_type, error=str(exc),
        )  # fmt: skip
