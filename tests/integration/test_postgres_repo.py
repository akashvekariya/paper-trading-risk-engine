"""PostgresRepository against a real, freshly migrated database."""

from __future__ import annotations

from decimal import Decimal

import pytest
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine

from desk.domain.enums import OrderStatus, Side
from desk.domain.models import OrderRequest
from desk.domain.risk.limits import RiskLimits
from desk.gateway.postgres_repo import PostgresRepository
from desk.gateway.publisher import MemoryVenuePublisher
from tests.factories import make_quote
from tests.gateway_fixtures import ack, build_service, fill, funding

pytestmark = pytest.mark.integration


def req(cid: str, qty: int = 100, price: str = "100.01") -> OrderRequest:
    return OrderRequest(
        client_order_id=cid, strategy_id="pg-test", symbol="ETFX", side=Side.BUY, qty=qty,
        limit_price=Decimal(price),
    )  # fmt: skip


async def test_full_order_lifecycle_round_trips(engine: AsyncEngine, limits: RiskLimits) -> None:
    repo = PostgresRepository(engine)
    svc = build_service(limits, repo=repo)  # type: ignore[arg-type]
    placed = (await svc.submit(req("pg-1"))).order
    rejected = (await svc.submit(req("pg-2", qty=50_000))).order
    assert rejected.status is OrderStatus.REJECTED
    await svc.on_exec_report(ack(placed.order_id))
    await svc.on_exec_report(fill(placed.order_id, 40, "100.01", "pg-e1", fee="0.1"))
    await svc.on_exec_report(fill(placed.order_id, 40, "100.01", "pg-e1", fee="0.1"))  # dup
    await svc.on_exec_report(fill(placed.order_id, 60, "100.00", "pg-e2", fee="0.1"))
    await svc.on_exec_report(funding("pg-test", 100, "-0.60"))
    for q in (make_quote("ETFX", seconds=s) for s in (0, 10)):
        await svc.on_quote(q)

    stored = await repo.get_order(placed.order_id)
    assert stored is not None
    assert stored.status is OrderStatus.FILLED
    assert stored.avg_fill_price == Decimal("100.004")
    positions = sorted(await repo.load_positions(), key=lambda p: p.symbol)
    assert [(p.symbol, p.qty, p.funding, p.last_fill_seq) for p in positions] == [
        ("ETFX", 100, Decimal(0), 2),
        ("PERPX", 0, Decimal("-0.60"), 0),
    ]
    assert await repo.max_ledger_seq() == 3
    assert await repo.get_order_by_client_id("pg-test", "pg-2") is not None
    assert len(await repo.list_orders(strategy_id="pg-test", open_only=False, limit=10)) == 2
    assert (await repo.list_risk_events(rejects_only=True, limit=5))[0]["reason"] == (
        "MAX_ORDER_QTY"
    )
    assert await repo.latest_desk_peak() is not None
    async with engine.connect() as conn:
        n_events = await conn.scalar(text("select count(*) from order_events"))
        n_snaps = await conn.scalar(text("select count(*) from pnl_snapshots where book='DESK'"))
        latency = await conn.scalar(text("select ack_latency_ms from orders where filled_qty>0"))
    assert n_events == 6  # created, created+reject, ack, fill, fill
    assert n_snaps == 2
    assert latency is not None

    # a restarted gateway rebuilds the same state from Postgres
    restarted = build_service(limits, repo=repo, publisher=MemoryVenuePublisher())  # type: ignore[arg-type]
    await restarted.start()
    assert restarted.state.position("pg-test", "ETFX").qty == 100
    assert restarted.state.ledger_seq == 3


async def test_kill_switch_state_is_restored(engine: AsyncEngine, limits: RiskLimits) -> None:
    repo = PostgresRepository(engine)
    svc = build_service(limits, repo=repo)  # type: ignore[arg-type]
    await svc.engage_kill_switch("pg test")
    restored = await repo.latest_kill_switch()
    assert restored is not None
    assert restored.status.value == "MANUAL"
    await svc.release_kill_switch("done")
