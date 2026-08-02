"""Sends accepted orders and cancel requests to the venue (exchange simulator)."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Protocol

from redis.asyncio import Redis

from desk.bus import streams
from desk.domain.models import Order


class VenuePublisher(Protocol):
    async def send_new(self, order: Order) -> None: ...
    async def send_cancel(self, order: Order) -> None: ...


class RedisVenuePublisher:
    def __init__(self, redis: Redis, maxlen: int = 200_000) -> None:
        self._redis = redis
        self._maxlen = maxlen

    async def _send(self, kind: str, order: Order) -> None:
        await self._redis.xadd(
            streams.VENUE_REQUESTS,
            streams.encode(kind, order),  # type: ignore[arg-type]
            maxlen=self._maxlen,
            approximate=True,
        )

    async def send_new(self, order: Order) -> None:
        await self._send("NEW", order)

    async def send_cancel(self, order: Order) -> None:
        await self._send("CANCEL", order)


@dataclass
class MemoryVenuePublisher:
    sent: list[tuple[str, Order]] = field(default_factory=list)

    async def send_new(self, order: Order) -> None:
        self.sent.append(("NEW", order))

    async def send_cancel(self, order: Order) -> None:
        self.sent.append(("CANCEL", order))
