"""Repository interface for the gateway, plus an in-memory implementation for tests.

The Postgres implementation lives in `postgres_repo.py`. Every method that changes state is one
transaction: an order and its risk decision, a fill with its order and position update, and so
on. That is what lets the gateway rebuild its in-memory state from the database after a crash.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from decimal import Decimal
from typing import Protocol
from uuid import UUID

from desk.domain.models import Fill, FundingPayment, Order, Position
from desk.domain.risk.kill_switch import KillSwitchState, KillSwitchTransition
from desk.gateway.records import OrderEventRecord, RiskEventRecord, Snapshot


class Repository(Protocol):
    async def load_positions(self) -> list[Position]: ...
    async def load_open_orders(self) -> list[Order]: ...
    async def max_ledger_seq(self) -> int: ...
    async def latest_kill_switch(self) -> KillSwitchState | None: ...
    async def latest_desk_peak(self) -> Decimal | None: ...
    async def get_order(self, order_id: UUID) -> Order | None: ...
    async def get_order_by_client_id(
        self, strategy_id: str, client_order_id: str
    ) -> Order | None: ...
    async def list_orders(
        self, *, strategy_id: str | None, open_only: bool, limit: int
    ) -> list[Order]: ...
    async def insert_order(
        self, order: Order, events: list[OrderEventRecord], risk: RiskEventRecord, latency_us: int
    ) -> None: ...
    async def update_order(
        self, order: Order, event: OrderEventRecord, ack_latency_ms: float | None = None
    ) -> None: ...
    async def record_fill(
        self, seq: int, fill: Fill, order: Order, position: Position, event: OrderEventRecord
    ) -> bool: ...
    async def record_funding(
        self, seq: int, payment: FundingPayment, position: Position
    ) -> bool: ...
    async def fill_exists(self, exec_id: str) -> bool: ...
    async def record_risk_event(self, record: RiskEventRecord) -> None: ...
    async def record_kill_switch(
        self, transition: KillSwitchTransition, state: KillSwitchState
    ) -> None: ...
    async def insert_snapshot(self, snapshot: Snapshot) -> None: ...
    async def list_risk_events(
        self, *, rejects_only: bool, limit: int
    ) -> list[dict[str, object]]: ...


@dataclass
class MemoryRepository:
    """Dict-backed repository with the same contract (used by unit and API tests)."""

    orders: dict[UUID, Order] = field(default_factory=dict)
    order_events: list[OrderEventRecord] = field(default_factory=list)
    fills: dict[int, Fill] = field(default_factory=dict)
    funding: dict[int, FundingPayment] = field(default_factory=dict)
    positions: dict[tuple[str, str], Position] = field(default_factory=dict)
    risk_events: list[RiskEventRecord] = field(default_factory=list)
    kill_switch: list[tuple[KillSwitchTransition, KillSwitchState]] = field(default_factory=list)
    snapshots: list[Snapshot] = field(default_factory=list)
    latencies: dict[UUID, int] = field(default_factory=dict)

    async def load_positions(self) -> list[Position]:
        return list(self.positions.values())

    async def load_open_orders(self) -> list[Order]:
        return [o for o in self.orders.values() if o.status.is_open]

    async def max_ledger_seq(self) -> int:
        return max([0, *self.fills, *self.funding])

    async def latest_kill_switch(self) -> KillSwitchState | None:
        return self.kill_switch[-1][1] if self.kill_switch else None

    async def latest_desk_peak(self) -> Decimal | None:
        for snap in reversed(self.snapshots):
            for book in snap.books:
                if book.book == "DESK":
                    return book.peak_equity
        return None

    async def get_order(self, order_id: UUID) -> Order | None:
        return self.orders.get(order_id)

    async def get_order_by_client_id(self, strategy_id: str, client_order_id: str) -> Order | None:
        for order in self.orders.values():
            if (order.strategy_id, order.client_order_id) == (strategy_id, client_order_id):
                return order
        return None

    async def list_orders(
        self, *, strategy_id: str | None, open_only: bool, limit: int
    ) -> list[Order]:
        rows = [
            o
            for o in self.orders.values()
            if (strategy_id is None or o.strategy_id == strategy_id)
            and (not open_only or o.status.is_open)
        ]
        return rows[-limit:]

    async def insert_order(
        self, order: Order, events: list[OrderEventRecord], risk: RiskEventRecord, latency_us: int
    ) -> None:
        if await self.get_order_by_client_id(order.strategy_id, order.client_order_id):
            raise ValueError("duplicate client order id")
        self.orders[order.order_id] = order
        self.order_events.extend(events)
        self.risk_events.append(risk)
        self.latencies[order.order_id] = latency_us

    async def update_order(
        self, order: Order, event: OrderEventRecord, ack_latency_ms: float | None = None
    ) -> None:
        current = self.orders.get(order.order_id)
        if current is None or current.version < order.version:
            self.orders[order.order_id] = order
        self.order_events.append(event)

    async def record_fill(
        self, seq: int, fill: Fill, order: Order, position: Position, event: OrderEventRecord
    ) -> bool:
        if await self.fill_exists(fill.exec_id):
            return False
        self.fills[seq] = fill
        current = self.orders.get(order.order_id)
        if current is None or current.version < order.version:
            self.orders[order.order_id] = order
        self.positions[(position.strategy_id, position.symbol)] = position
        self.order_events.append(event)
        return True

    async def record_funding(self, seq: int, payment: FundingPayment, position: Position) -> bool:
        if any(p.funding_id == payment.funding_id for p in self.funding.values()):
            return False
        self.funding[seq] = payment
        self.positions[(position.strategy_id, position.symbol)] = position
        return True

    async def fill_exists(self, exec_id: str) -> bool:
        return any(f.exec_id == exec_id for f in self.fills.values())

    async def record_risk_event(self, record: RiskEventRecord) -> None:
        self.risk_events.append(record)

    async def record_kill_switch(
        self, transition: KillSwitchTransition, state: KillSwitchState
    ) -> None:
        self.kill_switch.append((transition, state))

    async def insert_snapshot(self, snapshot: Snapshot) -> None:
        self.snapshots.append(snapshot)

    async def list_risk_events(self, *, rejects_only: bool, limit: int) -> list[dict[str, object]]:
        rows = [r for r in self.risk_events if not rejects_only or r.decision == "REJECT"]
        return [
            {"event": r.event, "decision": r.decision, "reason": r.reason, "detail": r.detail}
            for r in rows[-limit:]
        ]
