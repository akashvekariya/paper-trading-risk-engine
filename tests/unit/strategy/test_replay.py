"""End-to-end in-process session: market model -> strategies -> gateway -> venue."""

from __future__ import annotations

from datetime import UTC, datetime

import pytest

from desk.domain.enums import KillSwitchStatus
from desk.domain.positions import rebuild_positions
from desk.domain.risk.limits import RiskLimits
from desk.marketsim.scenario import Scenario
from desk.replay import ReplayResult, run_session


@pytest.fixture(scope="module")
def session(limits: RiskLimits) -> ReplayResult:
    import asyncio

    scenario = Scenario(
        seed=42, start=datetime(2026, 3, 2, 7, 45, tzinfo=UTC), step_s=1.0, duration_s=1800,
        stress_start_s=1200, stress_duration_s=600,
    )  # fmt: skip
    return asyncio.run(run_session(scenario, limits))


def test_session_trades_and_trips_kill_switch_in_stress(session: ReplayResult) -> None:
    repo = session.repo
    assert len(repo.orders) > 50
    assert len(repo.fills) > 20
    assert len(repo.funding) >= 1  # 08:00 settlement on the perp
    trips = session.kill_switch_trips
    assert trips
    start, end = session.scenario.stress_window
    assert start <= trips[0] <= end
    assert repo.kill_switch[0][0].to_status is KillSwitchStatus.COOLDOWN


def test_positions_tie_out_to_fills(session: ReplayResult) -> None:
    repo = session.repo
    rebuilt = rebuild_positions(repo.fills.items(), repo.funding.values())
    live = session.service.state.positions
    assert set(rebuilt) == set(live)
    for key, pos in live.items():
        assert rebuilt[key] == pos
