"""HTTP request and response bodies."""

from __future__ import annotations

from datetime import datetime
from decimal import Decimal
from typing import Literal
from uuid import UUID

from pydantic import BaseModel, Field

from desk.domain.enums import KillSwitchStatus, OrderStatus, OrderType, Side, TimeInForce
from desk.domain.models import Order
from desk.domain.risk.engine import RiskDecision
from desk.domain.risk.kill_switch import KillSwitchState


class RiskOut(BaseModel):
    accepted: bool
    reason: str | None
    failed_check: str | None
    detail: str
    reduce_only: bool
    metrics: dict[str, float]

    @classmethod
    def of(cls, d: RiskDecision) -> RiskOut:
        return cls(
            accepted=d.accepted,
            reason=d.reason.value if d.reason else None,
            failed_check=d.failed_check,
            detail=d.detail,
            reduce_only=d.reduce_only,
            metrics=dict(d.metrics),
        )


class OrderOut(BaseModel):
    order_id: UUID
    client_order_id: str
    strategy_id: str
    symbol: str
    side: Side
    order_type: OrderType
    tif: TimeInForce
    qty: int
    limit_price: Decimal | None
    status: OrderStatus
    filled_qty: int
    leaves_qty: int
    avg_fill_price: Decimal | None
    arrival_mid: Decimal | None
    reject_reason: str | None
    reject_detail: str | None
    cancel_requested: bool
    created_ts: datetime
    updated_ts: datetime
    version: int
    duplicate: bool = False
    risk: RiskOut | None = None

    @classmethod
    def of(
        cls, o: Order, *, duplicate: bool = False, decision: RiskDecision | None = None
    ) -> OrderOut:
        return cls(
            **o.model_dump(exclude={"reject_reason"}),
            reject_reason=o.reject_reason.value if o.reject_reason else None,
            leaves_qty=o.leaves_qty,
            duplicate=duplicate,
            risk=RiskOut.of(decision) if decision else None,
        )


class PositionOut(BaseModel):
    strategy_id: str
    symbol: str
    qty: int
    avg_price: Decimal
    mark: Decimal | None
    notional: Decimal
    realized_pnl: Decimal
    unrealized_pnl: Decimal
    fees: Decimal
    funding: Decimal
    total_pnl: Decimal


class BookOut(BaseModel):
    book: str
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


class PnlOut(BaseModel):
    sim_ts: datetime
    equity: Decimal | None
    peak_equity: Decimal | None
    drawdown: Decimal | None
    kill_switch: KillSwitchStatus | None
    covariance: str | None
    books: list[BookOut]


class KillSwitchOut(BaseModel):
    status: KillSwitchStatus
    allows_new_risk: bool
    peak_equity: Decimal
    day_start_equity: Decimal
    cooldown_until: datetime | None
    reason: str | None
    since: datetime | None

    @classmethod
    def of(cls, s: KillSwitchState) -> KillSwitchOut:
        return cls(**s.model_dump(exclude={"day"}), allows_new_risk=s.allows_new_risk)


class KillSwitchIn(BaseModel):
    action: Literal["engage", "release"]
    reason: str = Field(default="", max_length=200)


class QuoteOut(BaseModel):
    symbol: str
    ts: datetime
    bid: Decimal
    ask: Decimal
    mid: Decimal
    bid_size: int
    ask_size: int
    regime: str
    funding_rate: Decimal | None
