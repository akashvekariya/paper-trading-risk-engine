"""Immutable domain objects.

Every model is frozen: state changes produce a new object (`model_copy(update=...)`), never an
in-place mutation. That keeps the pure functions in this package easy to test and makes the
gateway's event log a faithful history of values rather than of references.
"""

from __future__ import annotations

from decimal import Decimal
from typing import Annotated, Self
from uuid import UUID

from pydantic import AwareDatetime, BaseModel, ConfigDict, Field, model_validator

from desk.domain.enums import (
    ExecType,
    Liquidity,
    OrderStatus,
    OrderType,
    Regime,
    RejectReason,
    Side,
    TimeInForce,
)

Identifier = Annotated[str, Field(min_length=1, max_length=64, pattern=r"^[A-Za-z0-9_.:\-]+$")]


class Frozen(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")


class Quote(Frozen):
    """Top of book for one instrument at one simulated instant."""

    symbol: str
    ts: AwareDatetime
    bid: Decimal
    ask: Decimal
    bid_size: int = Field(ge=0)
    ask_size: int = Field(ge=0)
    buy_volume: int = Field(default=0, ge=0)  # aggressive buys this step (lift the ask)
    sell_volume: int = Field(default=0, ge=0)  # aggressive sells this step (hit the bid)
    regime: Regime = Regime.NORMAL
    stress_event: bool = False
    funding_rate: Decimal | None = None  # perps: rate that fixes at the next settlement

    @property
    def mid(self) -> Decimal:
        return (self.bid + self.ask) / 2

    @property
    def spread(self) -> Decimal:
        return self.ask - self.bid


class OrderRequest(Frozen):
    """What a strategy (or a person) asks the gateway to do."""

    client_order_id: Identifier
    strategy_id: Identifier
    symbol: str
    side: Side
    qty: int = Field(gt=0)
    order_type: OrderType = OrderType.LIMIT
    limit_price: Decimal | None = Field(default=None, gt=0)
    tif: TimeInForce = TimeInForce.GTC

    @model_validator(mode="after")
    def _check_price_and_tif(self) -> Self:
        if self.order_type is OrderType.LIMIT and self.limit_price is None:
            raise ValueError("LIMIT orders need a limit_price")
        if self.order_type is OrderType.MARKET:
            if self.limit_price is not None:
                raise ValueError("MARKET orders must not carry a limit_price")
            if self.tif is not TimeInForce.IOC:
                raise ValueError("MARKET orders must be IOC")
        return self

    def same_economics(self, other: OrderRequest) -> bool:
        """True when a retried request is the same order (idempotency check)."""
        return self.model_dump() == other.model_dump()


class Order(Frozen):
    order_id: UUID
    client_order_id: Identifier
    strategy_id: Identifier
    symbol: str
    side: Side
    order_type: OrderType
    tif: TimeInForce
    qty: int = Field(gt=0)
    limit_price: Decimal | None = None
    status: OrderStatus = OrderStatus.NEW
    filled_qty: int = Field(default=0, ge=0)
    avg_fill_price: Decimal | None = None
    arrival_mid: Decimal | None = None
    reject_reason: RejectReason | None = None
    reject_detail: str | None = None
    cancel_requested: bool = False
    created_ts: AwareDatetime
    updated_ts: AwareDatetime
    version: int = Field(default=1, ge=1)

    @property
    def leaves_qty(self) -> int:
        """Quantity still working in the market (0 once the order is terminal)."""
        return 0 if self.status.is_terminal else self.qty - self.filled_qty

    @property
    def signed_leaves(self) -> int:
        return self.side.sign * self.leaves_qty

    def to_request(self) -> OrderRequest:
        return OrderRequest(
            client_order_id=self.client_order_id,
            strategy_id=self.strategy_id,
            symbol=self.symbol,
            side=self.side,
            qty=self.qty,
            order_type=self.order_type,
            limit_price=self.limit_price,
            tif=self.tif,
        )


class Fill(Frozen):
    exec_id: str
    order_id: UUID
    strategy_id: str
    symbol: str
    side: Side
    qty: int = Field(gt=0)
    price: Decimal = Field(gt=0)
    fee: Decimal = Decimal("0")
    liquidity: Liquidity = Liquidity.TAKER
    ts: AwareDatetime

    @property
    def signed_qty(self) -> int:
        return self.side.sign * self.qty


class FundingPayment(Frozen):
    """Perp funding exchanged at a settlement. amount > 0 means the desk received cash."""

    funding_id: str
    strategy_id: str
    symbol: str
    position_qty: int
    mark_price: Decimal
    rate: Decimal
    amount: Decimal
    settlement_ts: AwareDatetime


class ExecReport(Frozen):
    """One message from the exchange simulator."""

    exec_type: ExecType
    ts: AwareDatetime
    order_id: UUID | None = None
    strategy_id: str | None = None
    symbol: str | None = None
    exec_id: str | None = None
    side: Side | None = None
    qty: int = 0
    price: Decimal | None = None
    fee: Decimal = Decimal("0")
    liquidity: Liquidity | None = None
    leaves_qty: int = 0
    cum_qty: int = 0
    reason: str | None = None
    funding: FundingPayment | None = None


class Position(Frozen):
    """Average-cost position for one (strategy, instrument) book."""

    strategy_id: str
    symbol: str
    qty: int = 0
    avg_price: Decimal = Decimal("0")
    realized_pnl: Decimal = Decimal("0")  # trading P&L locked in by reducing trades, gross of fees
    fees: Decimal = Decimal("0")  # cumulative fees paid (negative when rebates dominate)
    funding: Decimal = Decimal("0")  # cumulative funding received (negative = paid)
    cash_flow: Decimal = Decimal("0")  # -sum(signed qty * price * multiplier), gross of fees
    last_fill_seq: int = 0  # highest fill sequence number applied (recon watermark)

    @property
    def is_flat(self) -> bool:
        return self.qty == 0
