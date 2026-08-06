"""Redis Streams helpers: stream names, message encoding and a consumer-group loop.

Every message is two fields: `type` and `json` (a pydantic model dump). Consumers use consumer
groups so a restarted service resumes where it left off: pending (delivered, un-acked) entries
are processed first, then new ones. A message whose handler raises goes to a dead-letter stream
and is acked, so one poison message cannot wedge a service.
"""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable, Mapping
from typing import Any

from pydantic import BaseModel
from redis.asyncio import Redis
from redis.exceptions import ResponseError

from desk.logs import get_logger

TICKS = "md.ticks"
VENUE_REQUESTS = "venue.requests"
VENUE_REPORTS = "venue.reports"
SIM_STATUS = "sim:status"  # hash: state (running/finished), sim_ts, seed, start, end, stress window

Fields = Mapping[str, str]
Handler = Callable[[str, Fields], Awaitable[None]]

log = get_logger(__name__)


def encode(kind: str, model: BaseModel) -> dict[str, str]:
    return {"type": kind, "json": model.model_dump_json()}


def connect(url: str) -> Redis:
    return Redis.from_url(url, decode_responses=True)


async def ensure_group(redis: Redis, stream: str, group: str) -> None:
    """Create the consumer group at the start of the stream (idempotent)."""
    try:
        await redis.xgroup_create(stream, group, id="0", mkstream=True)
    except ResponseError as exc:
        if "BUSYGROUP" not in str(exc):
            raise


async def _dead_letter(redis: Redis, stream: str, entry_id: str, fields: Fields, err: str) -> None:
    payload: dict[Any, Any] = {**fields, "error": err[:500], "source_id": entry_id}
    await redis.xadd(f"dlq.{stream}", payload)


async def consume(
    redis: Redis,
    streams: list[str],
    group: str,
    consumer: str,
    handler: Handler,
    stop: asyncio.Event,
    *,
    batch: int = 200,
    block_ms: int = 500,
) -> None:
    """Read `streams` through `group` until `stop` is set; ack each entry after `handler`."""
    for stream in streams:
        await ensure_group(redis, stream, group)
    cursors: dict[Any, Any] = dict.fromkeys(streams, "0")  # "0" = replay my pending first
    while not stop.is_set():
        replaying = any(c == "0" for c in cursors.values())
        resp: Any = await redis.xreadgroup(
            group, consumer, cursors, count=batch, block=None if replaying else block_ms
        )
        got: dict[str, list[tuple[str, dict[str, str]]]] = dict(resp or [])
        for stream in streams:
            entries = got.get(stream, [])
            if cursors[stream] == "0" and not entries:
                cursors[stream] = ">"
            for entry_id, fields in entries:
                await _handle(redis, stream, group, entry_id, fields, handler)


async def _handle(
    redis: Redis, stream: str, group: str, entry_id: str, fields: Fields, handler: Handler
) -> None:
    try:
        await handler(stream, fields)
    except asyncio.CancelledError:
        raise
    except Exception as exc:  # poison message: park it and keep the service alive
        log.exception("handler_failed", stream=stream, entry_id=entry_id)
        await _dead_letter(redis, stream, entry_id, fields, repr(exc))
    await redis.xack(stream, group, entry_id)


BatchHandler = Callable[[list[Fields]], Awaitable[None]]


async def consume_batches(
    redis: Redis,
    stream: str,
    group: str,
    consumer: str,
    handler: BatchHandler,
    stop: asyncio.Event,
    *,
    batch: int = 500,
    block_ms: int = 500,
) -> None:
    """Like `consume` for one stream, but hands whole batches to the handler and acks them
    together after it returns (used by the tick recorder for bulk inserts)."""
    await ensure_group(redis, stream, group)
    cursor = "0"
    while not stop.is_set():
        resp: Any = await redis.xreadgroup(
            group,
            consumer,
            {stream: cursor},
            count=batch,
            block=None if cursor == "0" else block_ms,
        )
        entries: list[tuple[str, dict[str, str]]] = resp[0][1] if resp else []
        if cursor == "0" and not entries:
            cursor = ">"
            continue
        if entries:
            await handler([fields for _, fields in entries])
            await redis.xack(stream, group, *[entry_id for entry_id, _ in entries])
