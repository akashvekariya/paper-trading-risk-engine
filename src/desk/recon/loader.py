"""Loads a consistent view of the ledgers from Postgres (one REPEATABLE READ transaction) and
writes reconciliation results back."""

from __future__ import annotations

import json
from dataclasses import asdict
from datetime import datetime
from decimal import Decimal
from typing import Any

from redis.asyncio import Redis
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncConnection, AsyncEngine

from desk.domain.models import Fill, FundingPayment, Order, Position
from desk.gateway.postgres_repo import row_to_order, row_to_position
from desk.persistence import tables as t
from desk.recon.core import ReconResult, SnapshotView


async def _fills(conn: AsyncConnection) -> list[tuple[int, Fill]]:
    rows = (await conn.execute(select(t.fills).order_by(t.fills.c.ledger_seq))).mappings()
    return [
        (
            r["ledger_seq"],
            Fill(
                exec_id=r["exec_id"],
                order_id=r["order_id"],
                strategy_id=r["strategy_id"],
                symbol=r["symbol"],
                side=r["side"],
                qty=r["qty"],
                price=r["price"],
                fee=r["fee"],
                liquidity=r["liquidity"],
                ts=r["sim_ts"],
            ),
        )
        for r in rows
    ]


async def _funding(conn: AsyncConnection) -> list[tuple[int, FundingPayment]]:
    rows = (await conn.execute(select(t.funding_payments))).mappings()
    cols = FundingPayment.model_fields
    return [(r["ledger_seq"], FundingPayment(**{k: r[k] for k in cols})) for r in rows]


async def _snapshot(conn: AsyncConnection) -> tuple[SnapshotView | None, datetime | None]:
    last = (
        await conn.execute(
            select(t.pnl_snapshots.c.sim_ts, t.pnl_snapshots.c.ledger_seq)
            .where(t.pnl_snapshots.c.book == "DESK")
            .order_by(t.pnl_snapshots.c.id.desc())
            .limit(1)
        )
    ).first()
    if last is None:
        return None, None
    sim_ts, seq = last
    books = (
        await conn.execute(
            select(t.pnl_snapshots.c.book, t.pnl_snapshots.c.total).where(
                t.pnl_snapshots.c.sim_ts == sim_ts, t.pnl_snapshots.c.ledger_seq == seq
            )
        )
    ).all()
    marks_rows = (
        await conn.execute(
            select(t.position_snapshots.c.symbol, t.position_snapshots.c.mark).where(
                t.position_snapshots.c.sim_ts == sim_ts, t.position_snapshots.c.ledger_seq == seq
            )
        )
    ).all()
    marks = {sym: Decimal(m) for sym, m in marks_rows if m is not None}
    return SnapshotView(seq, {b: Decimal(v) for b, v in books}, marks), sim_ts


async def load_ledgers(engine: AsyncEngine) -> dict[str, Any]:
    async with engine.connect() as raw:
        conn = await raw.execution_options(isolation_level="REPEATABLE READ")
        async with conn.begin():
            fills = await _fills(conn)
            funding = await _funding(conn)
            positions = {
                (p.strategy_id, p.symbol): p
                for p in (
                    row_to_position(r) for r in (await conn.execute(select(t.positions))).mappings()
                )
            }
            orders: list[Order] = [
                row_to_order(r) for r in (await conn.execute(select(t.orders))).mappings()
            ]
            snapshot, sim_ts = await _snapshot(conn)
    return {
        "fills": fills, "funding": funding, "positions": positions, "orders": orders,
        "snapshot": snapshot, "sim_asof": sim_ts,
    }  # fmt: skip


async def load_venue_positions(redis: Redis) -> dict[tuple[str, str], int] | None:
    raw = await redis.get("venue:state")
    if raw is None:
        return None
    state = json.loads(raw)
    return {(s, sym): int(q) for s, sym, q in state["positions"] if int(q) != 0}


async def save_result(engine: AsyncEngine, result: ReconResult, sim_asof: datetime | None) -> int:
    async with engine.begin() as conn:
        run_id = await conn.scalar(
            t.recon_runs.insert()
            .values(
                sim_asof=sim_asof,
                ledger_seq=result.ledger_seq,
                status="CLEAN" if result.clean else "BREAKS",
                breaks=len(result.breaks),
                summary=json.loads(json.dumps(result.summary, default=str)),
            )
            .returning(t.recon_runs.c.id)
        )
        if result.breaks:
            await conn.execute(
                t.recon_breaks.insert(), [{"run_id": run_id, **asdict(b)} for b in result.breaks]
            )
    return int(run_id or 0)


def positions_map(items: list[Position]) -> dict[tuple[str, str], Position]:
    return {(p.strategy_id, p.symbol): p for p in items}
