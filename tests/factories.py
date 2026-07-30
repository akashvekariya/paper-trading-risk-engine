"""Small builders for domain objects used across the test suite."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from decimal import Decimal
from itertools import count
from uuid import UUID, uuid4

from desk.domain.enums import Liquidity, OrderType, Regime, Side, TimeInForce
from desk.domain.models import Fill, Order, Quote

T0 = datetime(2026, 3, 2, 8, 0, tzinfo=UTC)
_exec_ids = count(1)


def make_order(
    *,
    qty: int = 10,
    side: Side = Side.BUY,
    symbol: str = "ETFX",
    strategy_id: str = "s1",
    limit_price: str | None = "100",
    order_type: OrderType = OrderType.LIMIT,
    tif: TimeInForce = TimeInForce.GTC,
    order_id: UUID | None = None,
    client_order_id: str | None = None,
) -> Order:
    return Order(
        order_id=order_id or uuid4(),
        client_order_id=client_order_id or f"c-{uuid4().hex[:12]}",
        strategy_id=strategy_id,
        symbol=symbol,
        side=side,
        order_type=order_type,
        tif=tif,
        qty=qty,
        limit_price=Decimal(limit_price) if limit_price is not None else None,
        created_ts=T0,
        updated_ts=T0,
    )


def make_fill(
    *,
    qty: int,
    price: str | Decimal,
    side: Side = Side.BUY,
    symbol: str = "ETFX",
    strategy_id: str = "s1",
    fee: str | Decimal = "0",
    order_id: UUID | None = None,
    ts: datetime = T0,
) -> Fill:
    return Fill(
        exec_id=f"e-{next(_exec_ids)}",
        order_id=order_id or uuid4(),
        strategy_id=strategy_id,
        symbol=symbol,
        side=side,
        qty=qty,
        price=Decimal(price),
        fee=Decimal(fee),
        liquidity=Liquidity.TAKER,
        ts=ts,
    )


def make_quote(
    symbol: str = "ETFX",
    bid: str = "99.99",
    ask: str = "100.01",
    *,
    ts: datetime = T0,
    size: int = 500,
    buy_volume: int = 0,
    sell_volume: int = 0,
    regime: Regime = Regime.NORMAL,
    funding_rate: str | None = None,
    seconds: int = 0,
) -> Quote:
    return Quote(
        symbol=symbol,
        ts=ts + timedelta(seconds=seconds),
        bid=Decimal(bid),
        ask=Decimal(ask),
        bid_size=size,
        ask_size=size,
        buy_volume=buy_volume,
        sell_volume=sell_volume,
        regime=regime,
        funding_rate=Decimal(funding_rate) if funding_rate is not None else None,
    )
