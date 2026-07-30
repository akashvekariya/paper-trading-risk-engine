from __future__ import annotations

from datetime import timedelta
from decimal import Decimal

from desk.domain.enums import KillSwitchStatus
from desk.domain.risk.kill_switch import engage, initial_state, on_equity, release
from desk.domain.risk.limits import KillSwitchLimits
from tests.factories import T0

LIMITS = KillSwitchLimits(drawdown_limit=Decimal(100), daily_loss_limit=Decimal(250), cooldown_s=60)
D = Decimal


def test_peak_tracks_and_drawdown_trips_cooldown() -> None:
    state = initial_state(D(1000), T0)
    state, t = on_equity(state, D(1050), T0, LIMITS)
    assert t is None and state.peak_equity == 1050
    state, t = on_equity(state, D(960), T0 + timedelta(seconds=1), LIMITS)
    assert t is None
    state, t = on_equity(state, D(950), T0 + timedelta(seconds=2), LIMITS)
    assert t is not None and t.to_status is KillSwitchStatus.COOLDOWN
    assert t.drawdown == 100
    assert not state.allows_new_risk


def test_cooldown_resumes_with_peak_reset_and_does_not_retrip() -> None:
    state = initial_state(D(1000), T0)
    state, _ = on_equity(state, D(890), T0, LIMITS)
    assert state.status is KillSwitchStatus.COOLDOWN
    state, t = on_equity(state, D(880), T0 + timedelta(seconds=30), LIMITS)
    assert t is None and state.status is KillSwitchStatus.COOLDOWN
    state, t = on_equity(state, D(870), T0 + timedelta(seconds=61), LIMITS)
    assert t is not None and t.to_status is KillSwitchStatus.ARMED
    assert state.peak_equity == 870
    state, t = on_equity(state, D(860), T0 + timedelta(seconds=62), LIMITS)
    assert t is None and state.status is KillSwitchStatus.ARMED


def test_daily_loss_halts_until_manual_release() -> None:
    state = initial_state(D(1000), T0)
    state, _ = on_equity(state, D(899), T0, LIMITS)  # drawdown trip first
    state, t = on_equity(state, D(740), T0 + timedelta(seconds=5), LIMITS)
    assert t is not None and t.to_status is KillSwitchStatus.HALTED_DAY
    state, t = on_equity(state, D(740), T0 + timedelta(hours=1), LIMITS)
    assert t is None and state.status is KillSwitchStatus.HALTED_DAY
    state, t = release(state, T0 + timedelta(hours=1), D(740), "risk manager ok")
    assert t is not None and state.status is KillSwitchStatus.ARMED
    assert state.peak_equity == 740


def test_manual_engage_and_release_are_idempotent() -> None:
    state = initial_state(D(1000), T0)
    state, t = engage(state, T0, D(1000), "test")
    assert t is not None and state.status is KillSwitchStatus.MANUAL
    again, t2 = engage(state, T0, D(1000), "test")
    assert t2 is None and again == state
    # equity marks do not lift a manual halt
    state, t = on_equity(state, D(2000), T0 + timedelta(days=0, seconds=10), LIMITS)
    assert t is None and state.status is KillSwitchStatus.MANUAL
    state, t = release(state, T0, D(1000))
    assert t is not None
    _, t = release(state, T0, D(1000))
    assert t is None


def test_new_day_resets_automatic_halts() -> None:
    state = initial_state(D(1000), T0)
    state, _ = on_equity(state, D(700), T0, LIMITS)
    assert state.status is KillSwitchStatus.HALTED_DAY
    state, t = on_equity(state, D(700), T0 + timedelta(days=1), LIMITS)
    assert t is not None and t.trigger == "new_day"
    assert state.status is KillSwitchStatus.ARMED
    assert state.day_start_equity == 700
