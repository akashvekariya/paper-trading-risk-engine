"""DeskService behaviour beyond the HTTP layer: recovery, kill switch on marks, snapshots."""

from __future__ import annotations

from datetime import timedelta
from decimal import Decimal

import pytest

from desk.domain.enums import ExecType, KillSwitchStatus, OrderStatus, Side
from desk.domain.models import ExecReport, OrderRequest
from desk.domain.risk.limits import RiskLimits
from desk.gateway.marketdata import MarketData
from desk.gateway.publisher import MemoryVenuePublisher
from desk.gateway.repository import MemoryRepository
from tests.factories import T0, make_quote
from tests.gateway_fixtures import FakeClock, ack, base_quotes, build_service, fill


def req(cid: str, *, qty: int = 1000, side: Side = Side.BUY, price: str = "100.01") -> OrderRequest:
    return OrderRequest(
        client_order_id=cid, strategy_id="trend_vt", symbol="ETFX", side=side, qty=qty,
        limit_price=Decimal(price),
    )  # fmt: skip


async def test_restart_rebuilds_state_and_resends_unacked(limits: RiskLimits) -> None:
    repo, pub = MemoryRepository(), MemoryVenuePublisher()
    svc = build_service(limits, repo=repo, publisher=pub)
    filled = (await svc.submit(req("a"))).order
    await svc.on_exec_report(ack(filled.order_id))
    await svc.on_exec_report(fill(filled.order_id, 1000, "100.01", "e1"))
    unacked = (await svc.submit(req("b", price="99.90"))).order

    pub2 = MemoryVenuePublisher()
    restarted = build_service(limits, repo=repo, publisher=pub2)
    await restarted.start()
    assert restarted.state.position("trend_vt", "ETFX").qty == 1000
    assert restarted.state.ledger_seq == 1
    assert list(restarted.state.open_orders) == [unacked.order_id]
    assert [(k, o.order_id) for k, o in pub2.sent] == [("NEW", unacked.order_id)]
    # idempotency survives the restart (falls back to the repository)
    again = await restarted.submit(req("a"))
    assert again.duplicate
    assert again.order.status is OrderStatus.FILLED


async def test_drawdown_on_marks_trips_kill_switch_and_cancels(limits: RiskLimits) -> None:
    repo, pub = MemoryRepository(), MemoryVenuePublisher()
    svc = build_service(limits, repo=repo, publisher=pub)
    o = (await svc.submit(req("big", qty=29_000))).order
    await svc.on_exec_report(ack(o.order_id))
    await svc.on_exec_report(fill(o.order_id, 29_000, "100.01", "e1"))
    resting = (await svc.submit(req("rest", qty=100, price="99.00"))).order
    for q in base_quotes(seconds=1):
        await svc.on_quote(q)
    assert svc.kill_switch_state().status is KillSwitchStatus.ARMED
    # ETFX falls 4%: 29k shares * 4 = 116k loss > 100k drawdown limit
    await svc.on_quote(make_quote("ETFX", "95.99", "96.01", seconds=2))
    state = svc.kill_switch_state()
    assert state.status is KillSwitchStatus.COOLDOWN
    assert repo.kill_switch[-1][0].trigger == "drawdown"
    assert ("CANCEL", resting.order_id) in [(k, o.order_id) for k, o in pub.sent]
    blocked = await svc.submit(req("more"))
    assert blocked.order.reject_reason is not None
    reduce = await svc.submit(req("cut", qty=10_000, side=Side.SELL, price="95.99"))
    assert reduce.order.status is OrderStatus.NEW  # reduce-only still allowed


async def test_snapshots_follow_sim_time(limits: RiskLimits) -> None:
    repo = MemoryRepository()
    svc = build_service(limits, repo=repo)
    for second in (0, 5, 10, 15, 20):
        await svc.on_quote(make_quote("ETFX", seconds=second))
    assert len(repo.snapshots) == 3  # t=0, 10, 20
    desk = repo.snapshots[-1].books[0]
    assert desk.book == "DESK"
    assert desk.equity == limits.desk.capital


async def test_illegal_and_unknown_reports_are_ignored(limits: RiskLimits) -> None:
    svc = build_service(limits)
    o = (await svc.submit(req("x"))).order
    await svc.on_exec_report(fill(o.order_id, 10, "100", "early"))  # fill before ack
    assert svc.state.open_orders[o.order_id].status is OrderStatus.NEW
    await svc.on_exec_report(ack(o.order_id))
    await svc.on_exec_report(ack(o.order_id))  # replayed ack
    assert svc.state.open_orders[o.order_id].status is OrderStatus.ACKED
    from uuid import uuid4

    await svc.on_exec_report(ack(uuid4()))  # unknown order: logged, no crash
    await svc.on_exec_report(
        ExecReport(exec_type=ExecType.CANCEL_REJECTED, ts=T0, order_id=o.order_id, reason="late")
    )


async def test_venue_reject_counts_toward_breaker(limits: RiskLimits) -> None:
    repo, clock = MemoryRepository(), FakeClock()
    svc = build_service(limits, repo=repo, clock=clock)
    o = (await svc.submit(req("v"))).order
    await svc.on_exec_report(
        ExecReport(exec_type=ExecType.REJECTED, ts=T0, order_id=o.order_id, reason="halted")
    )
    assert svc.state.by_client[("trend_vt", "v")].status is OrderStatus.REJECTED
    assert svc.state.breakers["trend_vt"].reject_times == (clock.now,)
    assert repo.risk_events[-1].event == "VENUE_REJECT"


def test_marketdata_covariance_warms_up() -> None:
    md = MarketData(sample_s=30, halflife_samples=5, min_obs=3)
    assert md.covariance().source == "prior"
    price = Decimal("100")
    for i in range(6):
        price = price * Decimal("1.001") if i % 2 else price * Decimal("0.999")
        p = str(price.quantize(Decimal("0.01")))
        for sym, bid in (("FUTA", "5000"), ("FUTB", "2000"), ("PERPX", "60000")):
            md.update(make_quote(sym, bid, bid, ts=T0 + timedelta(seconds=30 * i)))
        md.update(make_quote("ETFX", p, p, ts=T0 + timedelta(seconds=30 * i)))
    assert md.observations >= 3
    assert md.covariance().source == "ewma"
    assert md.sigma_1m()["ETFX"] > 0


async def test_late_cancel_flag_write_does_not_overwrite_a_fill(limits: RiskLimits) -> None:
    repo = MemoryRepository()
    svc = build_service(limits, repo=repo)
    o = (await svc.submit(req("race", qty=100))).order
    await svc.on_exec_report(ack(o.order_id))
    acked = svc.state.open_orders[o.order_id]
    from desk.domain.state_machine import request_cancel

    stale = request_cancel(acked)  # version n+1, computed before the fill below
    await svc.on_exec_report(fill(o.order_id, 100, "100.01", "race-1"))
    from desk.gateway.records import OrderEventRecord

    event = OrderEventRecord(
        order_id=o.order_id, event_type="CANCEL_REQUESTED", from_status="ACKED",
        to_status="ACKED", version=stale.version, sim_ts=T0,
    )  # fmt: skip
    await repo.update_order(stale, event)
    assert repo.orders[o.order_id].status is OrderStatus.FILLED


async def test_cancel_racing_a_fill_does_not_resurrect_the_order(limits: RiskLimits) -> None:
    """Regression: cancel() read the order, waited for the lock while a fill finished it, then
    flagged the stale copy and put a FILLED order back in the open book (found by a multi-seed
    run: the zombie blocked the strategy's instrument for the rest of the session)."""
    import asyncio

    svc = build_service(limits)
    o = (await svc.submit(req("zombie", qty=100))).order
    await svc.on_exec_report(ack(o.order_id))
    await svc.lock.acquire()
    task = asyncio.create_task(svc.cancel(o.order_id))
    await asyncio.sleep(0)  # cancel() has read the ACKED order and now waits for the lock
    acked = svc.state.open_orders[o.order_id]
    from desk.domain.enums import OrderEventType
    from desk.domain.state_machine import OrderEvent, apply_event

    filled = apply_event(
        acked, OrderEvent(type=OrderEventType.FILL, ts=T0, qty=100, price=Decimal("100.01"))
    )
    svc.state.put_order(filled)  # the fill lands while cancel() waits
    svc.lock.release()
    from desk.gateway.service import OrderNotCancellableError

    with pytest.raises(OrderNotCancellableError):
        await task
    assert o.order_id not in svc.state.open_orders
    assert svc.state.latest[o.order_id].status is OrderStatus.FILLED


def test_state_ignores_an_older_copy(limits: RiskLimits) -> None:
    from desk.gateway.state import DeskState
    from tests.factories import make_order

    state = DeskState()
    order = make_order()
    newer = order.model_copy(update={"version": 3})
    state.put_order(newer)
    state.put_order(order)
    assert state.latest[order.order_id].version == 3
