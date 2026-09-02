"""The gateway's in-memory working set, rebuilt from Postgres on start-up.

The gateway is the single writer of order and position state, so this cache is authoritative
between restarts; every change is persisted before it is applied here.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from uuid import UUID

from desk.domain.models import Order, Position
from desk.domain.risk.breaker import BreakerState
from desk.domain.risk.exposure import Book
from desk.domain.risk.kill_switch import KillSwitchState
from desk.domain.risk.rate_limit import RateWindow


@dataclass
class DeskState:
    positions: dict[tuple[str, str], Position] = field(default_factory=dict)
    open_orders: dict[UUID, Order] = field(default_factory=dict)
    by_client: dict[tuple[str, str], Order] = field(default_factory=dict)
    latest: dict[UUID, Order] = field(default_factory=dict)  # newest version seen, by order id
    created_mono: dict[UUID, float] = field(default_factory=dict)
    kill_switch: KillSwitchState | None = None
    rate: dict[str, RateWindow] = field(default_factory=dict)
    breakers: dict[str, BreakerState] = field(default_factory=dict)
    ledger_seq: int = 0

    def position(self, strategy_id: str, symbol: str) -> Position:
        return self.positions.get((strategy_id, symbol)) or Position(
            strategy_id=strategy_id, symbol=symbol
        )

    def put_order(self, order: Order) -> None:
        current = self.latest.get(order.order_id)
        if current is not None and current.version > order.version:
            return  # never let an older copy replace a newer one
        self.latest[order.order_id] = order
        self.by_client[(order.strategy_id, order.client_order_id)] = order
        if order.status.is_open:
            self.open_orders[order.order_id] = order
        else:
            self.open_orders.pop(order.order_id, None)
            self.created_mono.pop(order.order_id, None)

    def forget(self, order: Order) -> None:
        """Undo `put_order` for an order whose persistence failed."""
        self.by_client.pop((order.strategy_id, order.client_order_id), None)
        self.latest.pop(order.order_id, None)
        self.open_orders.pop(order.order_id, None)
        self.created_mono.pop(order.order_id, None)

    def books(self, strategy_id: str | None = None) -> dict[str, Book]:
        """Positions plus working quantity per symbol, for one strategy or the whole desk."""
        acc: dict[str, list[int]] = {}
        for (sid, sym), pos in self.positions.items():
            if strategy_id is None or sid == strategy_id:
                acc.setdefault(sym, [0, 0, 0])[0] += pos.qty
        for order in self.open_orders.values():
            if strategy_id is None or order.strategy_id == strategy_id:
                slot = acc.setdefault(order.symbol, [0, 0, 0])
                slot[1 if order.side.sign > 0 else 2] += order.leaves_qty
        return {sym: Book(q, b, s) for sym, (q, b, s) in acc.items()}
