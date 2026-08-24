"""Postgres implementation of the gateway repository (SQLAlchemy Core on asyncpg)."""

from __future__ import annotations

from dataclasses import asdict
from decimal import Decimal
from typing import Any
from uuid import UUID

from sqlalchemy import func, select, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.engine import RowMapping
from sqlalchemy.ext.asyncio import AsyncConnection, AsyncEngine

from desk.domain.enums import OrderStatus
from desk.domain.models import Fill, FundingPayment, Order, Position
from desk.domain.risk.kill_switch import KillSwitchState, KillSwitchTransition
from desk.gateway.records import OrderEventRecord, RiskEventRecord, Snapshot
from desk.persistence import tables as t

OPEN = [OrderStatus.NEW.value, OrderStatus.ACKED.value, OrderStatus.PARTIALLY_FILLED.value]


def order_row(order: Order) -> dict[str, Any]:
    return {
        "order_id": order.order_id,
        "client_order_id": order.client_order_id,
        "strategy_id": order.strategy_id,
        "symbol": order.symbol,
        "side": order.side.value,
        "order_type": order.order_type.value,
        "tif": order.tif.value,
        "qty": order.qty,
        "limit_price": order.limit_price,
        "status": order.status.value,
        "filled_qty": order.filled_qty,
        "avg_fill_price": order.avg_fill_price,
        "arrival_mid": order.arrival_mid,
        "reject_reason": order.reject_reason.value if order.reject_reason else None,
        "reject_detail": order.reject_detail,
        "cancel_requested": order.cancel_requested,
        "version": order.version,
        "sim_created_ts": order.created_ts,
        "sim_updated_ts": order.updated_ts,
    }


def row_to_order(row: RowMapping) -> Order:
    return Order(
        order_id=row["order_id"],
        client_order_id=row["client_order_id"],
        strategy_id=row["strategy_id"],
        symbol=row["symbol"],
        side=row["side"],
        order_type=row["order_type"],
        tif=row["tif"],
        qty=row["qty"],
        limit_price=row["limit_price"],
        status=row["status"],
        filled_qty=row["filled_qty"],
        avg_fill_price=row["avg_fill_price"],
        arrival_mid=row["arrival_mid"],
        reject_reason=row["reject_reason"],
        reject_detail=row["reject_detail"],
        cancel_requested=row["cancel_requested"],
        created_ts=row["sim_created_ts"],
        updated_ts=row["sim_updated_ts"],
        version=row["version"],
    )


def position_row(position: Position, sim_ts: object) -> dict[str, Any]:
    return {
        "strategy_id": position.strategy_id,
        "symbol": position.symbol,
        "qty": position.qty,
        "avg_price": position.avg_price,
        "realized_pnl": position.realized_pnl,
        "fees": position.fees,
        "funding": position.funding,
        "cash_flow": position.cash_flow,
        "last_ledger_seq": position.last_fill_seq,
        "sim_updated_ts": sim_ts,
        "wall_updated_ts": func.now(),
    }


def row_to_position(row: RowMapping) -> Position:
    return Position(
        strategy_id=row["strategy_id"],
        symbol=row["symbol"],
        qty=row["qty"],
        avg_price=row["avg_price"],
        realized_pnl=row["realized_pnl"],
        fees=row["fees"],
        funding=row["funding"],
        cash_flow=row["cash_flow"],
        last_fill_seq=row["last_ledger_seq"],
    )


def _event_row(e: OrderEventRecord) -> dict[str, Any]:
    return asdict(e)


def _risk_row(r: RiskEventRecord) -> dict[str, Any]:
    row = asdict(r)
    row["metrics"] = dict(r.metrics)
    return row


class PostgresRepository:
    def __init__(self, engine: AsyncEngine) -> None:
        self._engine = engine

    async def load_positions(self) -> list[Position]:
        async with self._engine.connect() as conn:
            rows = (await conn.execute(select(t.positions))).mappings().all()
        return [row_to_position(r) for r in rows]

    async def load_open_orders(self) -> list[Order]:
        query = select(t.orders).where(t.orders.c.status.in_(OPEN))
        async with self._engine.connect() as conn:
            rows = (await conn.execute(query)).mappings().all()
        return [row_to_order(r) for r in rows]

    async def max_ledger_seq(self) -> int:
        async with self._engine.connect() as conn:
            fills = await conn.scalar(select(func.coalesce(func.max(t.fills.c.ledger_seq), 0)))
            funding = await conn.scalar(
                select(func.coalesce(func.max(t.funding_payments.c.ledger_seq), 0))
            )
        return max(int(fills or 0), int(funding or 0))

    async def latest_kill_switch(self) -> KillSwitchState | None:
        query = select(t.kill_switch_events.c.state).order_by(t.kill_switch_events.c.id.desc())
        async with self._engine.connect() as conn:
            state = await conn.scalar(query.limit(1))
        return None if state is None else KillSwitchState.model_validate(state)

    async def latest_desk_peak(self) -> Decimal | None:
        query = (
            select(t.pnl_snapshots.c.peak_equity)
            .where(t.pnl_snapshots.c.book == "DESK")
            .order_by(t.pnl_snapshots.c.id.desc())
            .limit(1)
        )
        async with self._engine.connect() as conn:
            peak = await conn.scalar(query)
        return None if peak is None else Decimal(peak)

    async def get_order(self, order_id: UUID) -> Order | None:
        query = select(t.orders).where(t.orders.c.order_id == order_id)
        async with self._engine.connect() as conn:
            row = (await conn.execute(query)).mappings().first()
        return None if row is None else row_to_order(row)

    async def get_order_by_client_id(self, strategy_id: str, client_order_id: str) -> Order | None:
        query = select(t.orders).where(
            t.orders.c.strategy_id == strategy_id, t.orders.c.client_order_id == client_order_id
        )
        async with self._engine.connect() as conn:
            row = (await conn.execute(query)).mappings().first()
        return None if row is None else row_to_order(row)

    async def list_orders(
        self, *, strategy_id: str | None, open_only: bool, limit: int
    ) -> list[Order]:
        query = select(t.orders).order_by(t.orders.c.wall_created_ts.desc()).limit(limit)
        if strategy_id is not None:
            query = query.where(t.orders.c.strategy_id == strategy_id)
        if open_only:
            query = query.where(t.orders.c.status.in_(OPEN))
        async with self._engine.connect() as conn:
            rows = (await conn.execute(query)).mappings().all()
        return [row_to_order(r) for r in rows]

    async def insert_order(
        self, order: Order, events: list[OrderEventRecord], risk: RiskEventRecord, latency_us: int
    ) -> None:
        async with self._engine.begin() as conn:
            await conn.execute(
                t.orders.insert().values(**order_row(order), gateway_latency_us=latency_us)
            )
            if events:
                await conn.execute(t.order_events.insert(), [_event_row(e) for e in events])
            await conn.execute(t.risk_events.insert().values(**_risk_row(risk)))

    async def _update_order(
        self, conn: AsyncConnection, order: Order, ack_latency_ms: float | None = None
    ) -> None:
        values = order_row(order)
        values.pop("order_id")
        values["wall_updated_ts"] = func.now()
        if ack_latency_ms is not None:
            values["ack_latency_ms"] = ack_latency_ms
        # Optimistic concurrency: the in-memory state assigns versions in order; a write that
        # arrives late (a cancel flag persisted after a fill) must not overwrite a newer row.
        await conn.execute(
            update(t.orders)
            .where(t.orders.c.order_id == order.order_id, t.orders.c.version < order.version)
            .values(**values)
        )

    async def update_order(
        self, order: Order, event: OrderEventRecord, ack_latency_ms: float | None = None
    ) -> None:
        async with self._engine.begin() as conn:
            await self._update_order(conn, order, ack_latency_ms)
            await conn.execute(t.order_events.insert().values(**_event_row(event)))

    async def _upsert_position(self, conn: AsyncConnection, position: Position, ts: object) -> None:
        row = position_row(position, ts)
        stmt = insert(t.positions).values(**row)
        keys = ("strategy_id", "symbol")
        stmt = stmt.on_conflict_do_update(
            index_elements=list(keys), set_={k: v for k, v in row.items() if k not in keys}
        )
        await conn.execute(stmt)

    async def record_fill(
        self, seq: int, fill: Fill, order: Order, position: Position, event: OrderEventRecord
    ) -> bool:
        stmt = (
            insert(t.fills)
            .values(
                ledger_seq=seq,
                exec_id=fill.exec_id,
                order_id=fill.order_id,
                strategy_id=fill.strategy_id,
                symbol=fill.symbol,
                side=fill.side.value,
                qty=fill.qty,
                price=fill.price,
                fee=fill.fee,
                liquidity=fill.liquidity.value,
                sim_ts=fill.ts,
            )
            .on_conflict_do_nothing(index_elements=["exec_id"])
            .returning(t.fills.c.ledger_seq)
        )
        async with self._engine.begin() as conn:
            inserted = await conn.scalar(stmt)
            if inserted is None:
                return False
            await self._update_order(conn, order)
            await self._upsert_position(conn, position, fill.ts)
            await conn.execute(t.order_events.insert().values(**_event_row(event)))
        return True

    async def record_funding(self, seq: int, payment: FundingPayment, position: Position) -> bool:
        stmt = (
            insert(t.funding_payments)
            .values(ledger_seq=seq, **payment.model_dump())
            .on_conflict_do_nothing(index_elements=["funding_id"])
            .returning(t.funding_payments.c.ledger_seq)
        )
        async with self._engine.begin() as conn:
            inserted = await conn.scalar(stmt)
            if inserted is None:
                return False
            await self._upsert_position(conn, position, payment.settlement_ts)
        return True

    async def fill_exists(self, exec_id: str) -> bool:
        query = select(t.fills.c.ledger_seq).where(t.fills.c.exec_id == exec_id)
        async with self._engine.connect() as conn:
            return (await conn.scalar(query)) is not None

    async def record_risk_event(self, record: RiskEventRecord) -> None:
        async with self._engine.begin() as conn:
            await conn.execute(t.risk_events.insert().values(**_risk_row(record)))

    async def record_kill_switch(
        self, transition: KillSwitchTransition, state: KillSwitchState
    ) -> None:
        values = transition.model_dump()
        values["sim_ts"] = values.pop("ts")
        values["from_status"] = transition.from_status.value
        values["to_status"] = transition.to_status.value
        values["state"] = state.model_dump(mode="json")
        async with self._engine.begin() as conn:
            await conn.execute(t.kill_switch_events.insert().values(**values))

    async def insert_snapshot(self, snapshot: Snapshot) -> None:
        books = [
            {
                **asdict(b),
                "kill_switch": b.kill_switch.value if b.kill_switch else None,
                "sim_ts": snapshot.sim_ts,
                "ledger_seq": snapshot.ledger_seq,
            }
            for b in snapshot.books
        ]
        positions = [
            {**asdict(p), "sim_ts": snapshot.sim_ts, "ledger_seq": snapshot.ledger_seq}
            for p in snapshot.positions
        ]
        async with self._engine.begin() as conn:
            if books:
                await conn.execute(t.pnl_snapshots.insert(), books)
            if positions:
                await conn.execute(t.position_snapshots.insert(), positions)

    async def list_risk_events(self, *, rejects_only: bool, limit: int) -> list[dict[str, object]]:
        query = select(t.risk_events).order_by(t.risk_events.c.id.desc()).limit(limit)
        if rejects_only:
            query = query.where(t.risk_events.c.decision == "REJECT")
        async with self._engine.connect() as conn:
            rows = (await conn.execute(query)).mappings().all()
        return [dict(r) for r in rows]
