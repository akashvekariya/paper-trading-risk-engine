"""Persists the venue's own state in Redis so an exchange restart keeps resting orders,
pending requests, positions (for funding) and the set of order ids already received."""

from __future__ import annotations

from datetime import datetime
from typing import Any, Literal
from uuid import UUID

from pydantic import BaseModel
from redis.asyncio import Redis

from desk.domain.models import Order
from desk.exchange.venue import Pending, Resting, Venue

STATE_KEY = "venue:state"
SEEN_KEY = "venue:seen"


class _RestingRow(BaseModel):
    order: Order
    leaves: int
    queue_ahead: int


class _PendingRow(BaseModel):
    kind: Literal["NEW", "CANCEL"]
    order: Order
    active_ts: datetime


class VenueSnapshot(BaseModel):
    now: datetime | None
    resting: list[_RestingRow]
    pending: list[_PendingRow]
    positions: list[tuple[str, str, int]]
    fills_by_order: dict[str, int]


def snapshot(venue: Venue) -> VenueSnapshot:
    live = set(venue.resting) | {p.order.order_id for p in venue.pending}
    return VenueSnapshot(
        now=venue.now,
        resting=[
            _RestingRow(order=r.order, leaves=r.leaves, queue_ahead=r.queue_ahead)
            for r in venue.resting.values()
        ],
        pending=[
            _PendingRow(kind=p.kind, order=p.order, active_ts=p.active_ts) for p in venue.pending
        ],
        positions=[(s, sym, q) for (s, sym), q in venue.positions.items()],
        fills_by_order={str(k): v for k, v in venue.fills_by_order.items() if k in live},
    )


def restore(venue: Venue, snap: VenueSnapshot, seen: set[str]) -> None:
    venue.now = snap.now
    venue.resting = {
        r.order.order_id: Resting(r.order, r.leaves, r.queue_ahead) for r in snap.resting
    }
    venue.pending = [Pending(p.kind, p.order, p.active_ts) for p in snap.pending]
    venue.positions = {(s, sym): q for s, sym, q in snap.positions}
    venue.fills_by_order = {UUID(k): v for k, v in snap.fills_by_order.items()}
    venue.seen = {UUID(s) for s in seen}


async def save(redis: Redis, venue: Venue) -> None:
    await redis.set(STATE_KEY, snapshot(venue).model_dump_json())
    venue.dirty = False


async def load(redis: Redis, venue: Venue) -> bool:
    raw = await redis.get(STATE_KEY)
    if raw is None:
        return False
    seen: Any = await redis.smembers(SEEN_KEY)
    restore(venue, VenueSnapshot.model_validate_json(raw), {str(s) for s in seen})
    return True
