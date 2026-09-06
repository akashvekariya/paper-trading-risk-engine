"""FastAPI application factory and process wiring for the gateway."""

from __future__ import annotations

import asyncio
import os
import signal
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import Any

from fastapi import FastAPI
from fastapi.responses import JSONResponse
from redis.asyncio import Redis
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine, create_async_engine

from desk import PROJECT_NAME, __version__
from desk.bus import streams
from desk.config import GatewaySettings
from desk.domain.models import ExecReport, Quote
from desk.domain.risk.limits import parse_limits
from desk.gateway.api import router
from desk.gateway.marketdata import MarketData
from desk.gateway.postgres_repo import PostgresRepository
from desk.gateway.publisher import RedisVenuePublisher
from desk.gateway.service import DeskService
from desk.logs import get_logger

log = get_logger(__name__)


def _crash_on_failure(task: asyncio.Task[None]) -> None:
    """Crash-only: if a consumer dies, exit and let the orchestrator restart us from the DB."""
    if task.cancelled() or task.exception() is None:
        return
    log.critical("background_task_failed", task=task.get_name(), error=repr(task.exception()))
    os.kill(os.getpid(), signal.SIGTERM)


def _start_consumers(
    redis: Redis, service: DeskService, settings: GatewaySettings, stop: asyncio.Event
) -> list[asyncio.Task[None]]:
    async def on_tick(_: str, fields: streams.Fields) -> None:
        await service.on_quote(Quote.model_validate_json(fields["json"]))

    async def on_report(_: str, fields: streams.Fields) -> None:
        await service.on_exec_report(ExecReport.model_validate_json(fields["json"]))

    name = settings.consumer_name
    tasks = [
        asyncio.create_task(
            streams.consume(redis, [streams.TICKS], "gateway-md", name, on_tick, stop),
            name="md-consumer",
        ),
        asyncio.create_task(
            streams.consume(redis, [streams.VENUE_REPORTS], "gateway", name, on_report, stop),
            name="exec-consumer",
        ),
    ]
    for task in tasks:
        task.add_done_callback(_crash_on_failure)
    return tasks


def build_service(settings: GatewaySettings, engine: AsyncEngine, redis: Redis) -> DeskService:
    return DeskService(
        repo=PostgresRepository(engine),
        publisher=RedisVenuePublisher(redis),
        limits=parse_limits(settings.risk_limits_path.read_text()),
        market=MarketData(
            sample_s=settings.cov_sample_s,
            halflife_samples=settings.cov_halflife_samples,
            min_obs=settings.cov_min_obs,
        ),
        snapshot_interval_s=settings.snapshot_interval_s,
    )


def _production_lifespan(settings: GatewaySettings) -> Any:
    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        engine = create_async_engine(
            settings.database_url, pool_size=10, max_overflow=5, pool_pre_ping=True
        )
        redis = streams.connect(settings.redis_url)
        service = build_service(settings, engine, redis)
        await service.start()
        stop = asyncio.Event()
        tasks = _start_consumers(redis, service, settings, stop)
        app.state.service, app.state.engine, app.state.redis = service, engine, redis
        log.info("gateway_started")
        try:
            yield
        finally:
            stop.set()
            for task in tasks:
                task.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)
            await redis.aclose()
            await engine.dispose()
            log.info("gateway_stopped")

    return lifespan


def create_app(
    settings: GatewaySettings | None = None, *, service: DeskService | None = None
) -> FastAPI:
    """Production app when `service` is None; tests inject a service built on fakes."""
    if service is None:
        app = FastAPI(
            title=PROJECT_NAME,
            version=__version__,
            lifespan=_production_lifespan(settings or GatewaySettings()),
        )
    else:
        app = FastAPI(title=PROJECT_NAME, version=__version__)
        app.state.service = service
    app.include_router(router)

    @app.get("/readyz", tags=["ops"])
    async def readyz() -> JSONResponse:
        checks: dict[str, Any] = {"market_data": app.state.service.market.now is not None}
        engine = getattr(app.state, "engine", None)
        redis = getattr(app.state, "redis", None)
        try:
            if engine is not None:
                async with engine.connect() as conn:
                    await conn.execute(text("SELECT 1"))
                checks["postgres"] = True
            if redis is not None:
                checks["redis"] = bool(await redis.ping())
        except Exception as exc:  # readiness must report, not raise
            checks["error"] = repr(exc)
            return JSONResponse(checks, status_code=503)
        return JSONResponse(checks)

    return app
