"""Writes every quote from md.ticks into the `ticks` table in batches (idempotent on replay)."""

from __future__ import annotations

from typing import Any

from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncEngine, create_async_engine

from desk.bus import streams
from desk.config import RecorderSettings
from desk.domain.models import Quote
from desk.logs import get_logger
from desk.persistence.tables import ticks
from desk.runtime import stop_on_signals

log = get_logger(__name__)


def tick_row(q: Quote) -> dict[str, Any]:
    return {
        "sim_ts": q.ts,
        "symbol": q.symbol,
        "bid": q.bid,
        "ask": q.ask,
        "bid_size": q.bid_size,
        "ask_size": q.ask_size,
        "buy_volume": q.buy_volume,
        "sell_volume": q.sell_volume,
        "regime": q.regime.value,
        "stress_event": q.stress_event,
        "funding_rate": q.funding_rate,
    }


def make_handler(engine: AsyncEngine) -> streams.BatchHandler:
    async def handle(batch: list[streams.Fields]) -> None:
        rows = [tick_row(Quote.model_validate_json(f["json"])) for f in batch]
        stmt = insert(ticks).on_conflict_do_nothing(index_elements=["symbol", "sim_ts"])
        async with engine.begin() as conn:
            await conn.execute(stmt, rows)

    return handle


async def run(settings: RecorderSettings) -> None:
    engine = create_async_engine(settings.database_url, pool_size=2)
    redis = streams.connect(settings.redis_url)
    stop = stop_on_signals()
    log.info("recorder_started")
    try:
        await streams.consume_batches(
            redis, streams.TICKS, "recorder", settings.consumer_name, make_handler(engine), stop,
            batch=settings.batch_size,
        )  # fmt: skip
    finally:
        await redis.aclose()
        await engine.dispose()
