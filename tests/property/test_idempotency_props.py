"""Property: client order ids are idempotent. Any sequence of (re)submissions books each
distinct client order id exactly once and never double-sends it to the venue."""

from __future__ import annotations

import asyncio
from decimal import Decimal

import pytest
from hypothesis import given, settings
from hypothesis import strategies as st

from desk.domain.enums import Side
from desk.domain.models import OrderRequest
from desk.domain.risk.limits import RiskLimits
from desk.gateway.publisher import MemoryVenuePublisher
from desk.gateway.repository import MemoryRepository
from desk.gateway.service import IdempotencyConflictError
from tests.gateway_fixtures import build_service

submissions = st.lists(
    st.tuples(st.sampled_from(["a", "b", "c", "d"]), st.sampled_from([10, 20])),
    min_size=1,
    max_size=25,
)


@given(subs=submissions)
@settings(max_examples=150, deadline=None)
def test_each_client_order_id_is_booked_once(limits: RiskLimits, subs: list) -> None:
    asyncio.run(_run(limits, subs))


async def _run(limits: RiskLimits, subs: list[tuple[str, int]]) -> None:
    repo, pub = MemoryRepository(), MemoryVenuePublisher()
    svc = build_service(limits, repo=repo, publisher=pub)
    first: dict[str, tuple[int, object]] = {}
    for cid, qty in subs:
        request = OrderRequest(
            client_order_id=cid, strategy_id="api-test", symbol="ETFX", side=Side.BUY,
            qty=qty, limit_price=Decimal("99.00"),
        )  # fmt: skip
        if cid in first and first[cid][0] != qty:
            with pytest.raises(IdempotencyConflictError):
                await svc.submit(request)
            continue
        result = await svc.submit(request)
        if cid in first:
            assert result.duplicate
            assert result.order.order_id == first[cid][1]
        else:
            assert not result.duplicate
            first[cid] = (qty, result.order.order_id)
    assert len(repo.orders) == len(first)
    sent_ids = [o.order_id for kind, o in pub.sent if kind == "NEW"]
    assert len(sent_ids) == len(set(sent_ids))
