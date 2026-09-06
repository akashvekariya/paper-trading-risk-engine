"""Integration fixtures: one compose stack (project ptre-it, its own ports) for the whole run.

The stack runs a fast seeded session; the Postgres repository tests use a separate, freshly
migrated database on the same server. Set KEEP_STACK=1 to leave the stack up afterwards.
"""

from __future__ import annotations

import asyncio
import os
import subprocess
import time
import uuid
from collections.abc import AsyncIterator, Iterator
from datetime import UTC, datetime, timedelta
from typing import Any

import asyncpg
import pytest
from alembic import command
from alembic.config import Config
from redis import Redis
from sqlalchemy.ext.asyncio import AsyncEngine, create_async_engine

from tests.conftest import ROOT

PROJECT = "ptre-it"
PORTS = {
    "PG_PORT": "25432",
    "REDIS_PORT": "26379",
    "GRAFANA_PORT": "23000",
    "GATEWAY_PORT": "28000",
}
START = datetime(2026, 3, 2, 7, 45, tzinfo=UTC)
SESSION = {
    "SIM_SEED": "42",
    "SIM_SPEED": "40",
    "SIM_START": START.isoformat(),
    "SIM_DURATION_S": "1800",  # 30 simulated minutes: 07:45 -> 08:15
    "SIM_STRESS_START_S": "1200",  # stress event 08:05 -> 08:15
    "SIM_STRESS_DURATION_S": "600",
}
STRESS = (START + timedelta(seconds=1200), START + timedelta(seconds=1800))
PG_URL = f"postgresql+asyncpg://desk:desk-dev-only@127.0.0.1:{PORTS['PG_PORT']}/desk"


def _env() -> dict[str, str]:
    return {**os.environ, **PORTS, **SESSION, "LOG_LEVEL": "INFO"}


def compose(*args: str, check: bool = True) -> subprocess.CompletedProcess[str]:
    cmd = ["docker", "compose", "-p", PROJECT, "--env-file", str(ROOT / ".env.example"), *args]
    return subprocess.run(cmd, cwd=ROOT, env=_env(), check=check, capture_output=True, text=True)


def _wait(predicate: Any, timeout_s: float, what: str) -> None:
    deadline = time.monotonic() + timeout_s
    while time.monotonic() < deadline:
        if predicate():
            return
        time.sleep(2)
    raise TimeoutError(f"timed out waiting for {what}")


def _marketsim_exited() -> bool:
    out = compose("ps", "-a", "marketsim", "--format", "{{.Status}}").stdout
    return "Exited (0)" in out


def _streams_drained() -> bool:
    redis = Redis(port=int(PORTS["REDIS_PORT"]), decode_responses=True)
    try:
        for stream, group in (
            ("venue.reports", "gateway"),
            ("md.ticks", "gateway-md"),
            ("md.ticks", "recorder"),
            ("venue.requests", "venue"),
        ):
            info = {g["name"]: g for g in redis.xinfo_groups(stream)}[group]
            if info["pending"] or info.get("lag"):
                return False
        return True
    finally:
        redis.close()


@pytest.fixture(scope="session")
def stack() -> Iterator[None]:
    compose("down", "-v", check=False)
    up = compose("up", "-d", "--build", check=False)
    if up.returncode != 0:
        pytest.fail(f"compose up failed:\n{up.stderr[-3000:]}")
    try:
        _wait(_marketsim_exited, 300, "the seeded session to finish")
        _wait(_streams_drained, 60, "consumers to drain the streams")
        yield
    finally:
        if os.environ.get("KEEP_STACK") != "1":
            compose("down", "-v", check=False)


ADMIN_URL = os.environ.get(
    "DESK_TEST_ADMIN_URL", f"postgresql://desk:desk-dev-only@127.0.0.1:{PORTS['PG_PORT']}/desk"
)


def _sqlalchemy_url(db: str) -> str:
    base = ADMIN_URL.rsplit("/", 1)[0].replace("postgresql://", "postgresql+asyncpg://")
    return f"{base}/{db}"


async def _admin(sql: str) -> None:
    conn = await asyncpg.connect(ADMIN_URL)
    try:
        await conn.execute(sql)
    finally:
        await conn.close()


@pytest.fixture(scope="session")
def migrated_db(stack: None) -> Iterator[str]:
    """A throwaway database migrated to head with Alembic; dropped afterwards."""
    name = f"desk_test_{uuid.uuid4().hex[:8]}"
    try:
        asyncio.run(_admin(f'CREATE DATABASE "{name}"'))
    except (OSError, asyncpg.PostgresError) as exc:
        pytest.skip(f"Postgres not reachable at {ADMIN_URL}: {exc}")
    cfg = Config(str(ROOT / "alembic.ini"))
    cfg.set_main_option("script_location", str(ROOT / "migrations"))
    cfg.set_main_option("sqlalchemy.url", _sqlalchemy_url(name))
    try:
        command.upgrade(cfg, "head")
        yield _sqlalchemy_url(name)
    finally:
        asyncio.run(_admin(f'DROP DATABASE IF EXISTS "{name}" WITH (FORCE)'))


@pytest.fixture
async def engine(migrated_db: str) -> AsyncIterator[AsyncEngine]:
    eng = create_async_engine(migrated_db)
    yield eng
    await eng.dispose()
