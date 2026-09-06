"""Integration test: bring up the compose stack, run a fast seeded session, tie everything out.

    uv run pytest -m integration -v -s tests/integration/test_session.py   (or: make it)

Uses its own compose project (ptre-it) and its own host ports, so it does not touch a running dev
stack. Set KEEP_STACK=1 to leave it running afterwards for inspection.
"""

from __future__ import annotations

import asyncio
from typing import Any

import httpx
import pytest
from sqlalchemy import text
from sqlalchemy.ext.asyncio import create_async_engine

from tests.integration.conftest import PG_URL, PORTS, STRESS

pytestmark = pytest.mark.integration


def _scalar(sql: str) -> Any:
    return asyncio.run(_ascalar(sql))


async def _ascalar(sql: str) -> Any:
    engine = create_async_engine(PG_URL)
    try:
        async with engine.connect() as conn:
            return (await conn.execute(text(sql))).scalar()
    finally:
        await engine.dispose()


def test_session_ran_and_desk_traded(stack: None) -> None:
    assert _scalar("select count(*) from ticks") == 1800 * 4
    assert _scalar("select count(*) from orders") > 50
    assert _scalar("select count(*) from fills") > 20
    assert _scalar("select count(*) from positions") >= 2
    assert _scalar("select count(*) from pnl_snapshots where book = 'DESK'") > 100
    assert _scalar("select count(*) from risk_events") >= _scalar("select count(*) from orders")


def test_funding_settled_at_0800(stack: None) -> None:
    assert (
        _scalar(
            "select count(*) from funding_payments where settlement_ts = '2026-03-02T08:00:00Z'"
        )
        >= 1
    )


def test_stress_event_trips_the_kill_switch(stack: None) -> None:
    tripped = _scalar(
        "select min(sim_ts) from kill_switch_events "
        "where to_status <> 'ARMED' and trigger = 'drawdown'"
    )
    assert tripped is not None, "kill switch never tripped"
    assert STRESS[0] <= tripped <= STRESS[1]
    drawdown = _scalar("select max(drawdown) from kill_switch_events")
    assert drawdown >= 100_000


def test_reconciliation_ties_out(stack: None, monkeypatch: pytest.MonkeyPatch) -> None:
    from desk.recon.__main__ import main_async

    monkeypatch.setenv("DESK_DATABASE_URL", PG_URL)
    monkeypatch.setenv("DESK_REDIS_URL", f"redis://127.0.0.1:{PORTS['REDIS_PORT']}/0")
    result = asyncio.run(main_async(save=True, venue=True))
    assert result.clean, result.breaks
    assert result.summary["venue_checked"] is True
    assert _scalar("select status from recon_runs order by id desc limit 1") == "CLEAN"


def test_gateway_api_and_grafana(stack: None) -> None:
    gw = httpx.Client(base_url=f"http://127.0.0.1:{PORTS['GATEWAY_PORT']}", timeout=5)
    pnl = gw.get("/pnl").json()
    assert pnl["books"][0]["book"] == "DESK"
    assert gw.get("/risk/killswitch").json()["status"] in {"COOLDOWN", "ARMED", "HALTED_DAY"}
    assert gw.get("/readyz").status_code == 200
    from scripts.check_grafana import check

    problems = check(f"http://127.0.0.1:{PORTS['GRAFANA_PORT']}", "admin", "desk-admin-dev-only")
    assert problems == []
