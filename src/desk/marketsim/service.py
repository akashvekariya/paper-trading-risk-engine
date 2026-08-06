"""Market simulator process: steps the model and publishes quotes to Redis Streams, paced at
`speed` simulated seconds per wall second. Runs one session, marks it finished, and exits."""

from __future__ import annotations

import asyncio

from redis.asyncio import Redis

from desk.bus import streams
from desk.config import MarketSimSettings
from desk.domain.models import Quote
from desk.logs import get_logger
from desk.marketsim.model import MarketModel
from desk.marketsim.scenario import Scenario
from desk.runtime import stop_on_signals

log = get_logger(__name__)


async def _publish(redis: Redis, quotes: list[Quote], maxlen: int) -> None:
    async with redis.pipeline(transaction=False) as pipe:
        for q in quotes:
            pipe.xadd(
                streams.TICKS,
                streams.encode("QUOTE", q),  # type: ignore[arg-type]
                maxlen=maxlen,
                approximate=True,
            )
        pipe.hset(streams.SIM_STATUS, "sim_ts", quotes[0].ts.isoformat())
        await pipe.execute()


async def _announce(redis: Redis, sc: Scenario, speed: float) -> None:
    s0, s1 = sc.stress_window
    await redis.hset(
        streams.SIM_STATUS,
        mapping={
            "state": "running",
            "seed": sc.seed,
            "speed": speed,
            "start": sc.start.isoformat(),
            "end": sc.end.isoformat(),
            "stress_start": s0.isoformat(),
            "stress_end": s1.isoformat(),
        },
    )


async def run(settings: MarketSimSettings) -> None:
    redis = streams.connect(settings.redis_url)
    scenario = Scenario.from_settings(settings)
    model = MarketModel(scenario)
    stop = stop_on_signals()
    await asyncio.sleep(settings.startup_delay_s)
    await _announce(redis, scenario, settings.speed)
    log.info(
        "session_started",
        seed=scenario.seed,
        start=scenario.start.isoformat(),
        speed=settings.speed,
    )
    loop = asyncio.get_running_loop()
    t0 = loop.time()
    steps = 0
    try:
        for steps, quotes in enumerate(model.run(), start=1):
            if stop.is_set():
                break
            delay = t0 + steps * scenario.step_s / settings.speed - loop.time()
            if delay > 0:
                await asyncio.sleep(delay)
            await _publish(redis, quotes, settings.stream_maxlen)
            if steps % 600 == 0:
                log.info("sim_progress", sim_ts=quotes[0].ts.isoformat(), regime=quotes[0].regime)
        state = "stopped" if stop.is_set() else "finished"
        await redis.hset(streams.SIM_STATUS, "state", state)
        log.info("session_ended", state=state, steps=steps)
    finally:
        await redis.aclose()
