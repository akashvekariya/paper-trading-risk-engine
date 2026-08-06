"""Exchange simulator process: reads venue requests and ticks, writes execution reports."""

from __future__ import annotations

from redis.asyncio import Redis

from desk.bus import streams
from desk.config import ExchangeSettings
from desk.domain.models import ExecReport, Order, Quote
from desk.exchange import state_store
from desk.exchange.venue import Venue
from desk.logs import get_logger
from desk.runtime import stop_on_signals

log = get_logger(__name__)
REPORTS_MAXLEN = 500_000


async def publish(redis: Redis, reports: list[ExecReport]) -> None:
    if not reports:
        return
    async with redis.pipeline(transaction=False) as pipe:
        for report in reports:
            pipe.xadd(
                streams.VENUE_REPORTS,
                streams.encode(report.exec_type.value, report),  # type: ignore[arg-type]
                maxlen=REPORTS_MAXLEN,
                approximate=True,
            )
        await pipe.execute()


def make_handler(redis: Redis, venue: Venue) -> streams.Handler:
    async def handle(stream: str, fields: streams.Fields) -> None:
        if stream == streams.VENUE_REQUESTS:
            order = Order.model_validate_json(fields["json"])
            if fields["type"] == "NEW":
                await redis.sadd(state_store.SEEN_KEY, str(order.order_id))
                reports = venue.on_request("NEW", order)
            else:
                reports = venue.on_request("CANCEL", order)
        else:
            reports = venue.on_tick(Quote.model_validate_json(fields["json"]))
        await publish(redis, reports)
        if venue.dirty:
            await state_store.save(redis, venue)

    return handle


async def run(settings: ExchangeSettings) -> None:
    redis = streams.connect(settings.redis_url)
    venue = Venue(
        latency_s=settings.latency_ms / 1000.0,
        jitter_s=settings.latency_jitter_ms / 1000.0,
        depth_levels=settings.depth_levels,
        seed=settings.seed,
    )
    restored = await state_store.load(redis, venue)
    log.info("exchange_started", restored=restored, resting=len(venue.resting))
    stop = stop_on_signals()
    try:
        await streams.consume(
            redis,
            [streams.VENUE_REQUESTS, streams.TICKS],
            "venue",
            settings.consumer_name,
            make_handler(redis, venue),
            stop,
        )
    finally:
        await state_store.save(redis, venue)
        await redis.aclose()
        log.info("exchange_stopped")
