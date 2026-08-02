"""Value objects the gateway hands to its repository."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import datetime
from decimal import Decimal
from uuid import UUID

from desk.domain.enums import KillSwitchStatus


@dataclass(frozen=True, slots=True)
class RiskEventRecord:
    sim_ts: datetime
    event: str  # ORDER_CHECK, BREAKER_TRIP, VENUE_REJECT
    decision: str  # ACCEPT, REJECT, INFO
    reason: str | None = None
    failed_check: str | None = None
    detail: str | None = None
    latency_us: int | None = None
    order_id: UUID | None = None
    client_order_id: str | None = None
    strategy_id: str | None = None
    symbol: str | None = None
    metrics: Mapping[str, float] = field(default_factory=dict)


@dataclass(frozen=True, slots=True)
class OrderEventRecord:
    order_id: UUID
    event_type: str
    from_status: str | None
    to_status: str
    version: int
    sim_ts: datetime
    qty: int = 0
    price: Decimal | None = None
    detail: str | None = None


@dataclass(frozen=True, slots=True)
class BookSnapshot:
    book: str  # strategy id or DESK
    realized: Decimal
    unrealized: Decimal
    fees: Decimal
    funding: Decimal
    total: Decimal
    gross_notional: Decimal
    net_notional: Decimal
    var_99: Decimal
    gross_util: float
    net_util: float
    var_util: float
    equity: Decimal | None = None
    peak_equity: Decimal | None = None
    drawdown: Decimal | None = None
    kill_switch: KillSwitchStatus | None = None
    cov_source: str | None = None


@dataclass(frozen=True, slots=True)
class PositionSnapshot:
    strategy_id: str
    symbol: str
    qty: int
    mark: Decimal | None
    notional: Decimal
    limit_util: float


@dataclass(frozen=True, slots=True)
class Snapshot:
    sim_ts: datetime
    ledger_seq: int
    books: tuple[BookSnapshot, ...]
    positions: tuple[PositionSnapshot, ...]
