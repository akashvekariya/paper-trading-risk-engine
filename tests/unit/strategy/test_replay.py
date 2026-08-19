"""End-to-end in-process session: market model -> strategies -> gateway -> venue."""

from __future__ import annotations

import pytest

from desk.domain.enums import KillSwitchStatus
from desk.domain.positions import rebuild_positions
from desk.replay import ReplayResult


@pytest.fixture
def session(replay_session: ReplayResult) -> ReplayResult:
    return replay_session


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
