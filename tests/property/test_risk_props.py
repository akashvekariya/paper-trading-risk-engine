"""Property tests for the stateful risk controls."""

from __future__ import annotations

from datetime import timedelta
from decimal import Decimal

from hypothesis import given, settings
from hypothesis import strategies as st

from desk.domain.enums import KillSwitchStatus
from desk.domain.risk.breaker import BreakerState, is_tripped, record_reject
from desk.domain.risk.kill_switch import initial_state, on_equity
from desk.domain.risk.limits import BreakerLimits, KillSwitchLimits
from desk.domain.risk.rate_limit import RateWindow, record, would_allow
from tests.factories import T0

KS = KillSwitchLimits(drawdown_limit=Decimal(100), daily_loss_limit=Decimal(300), cooldown_s=30)


@given(st.lists(st.integers(-40, 40), min_size=1, max_size=200))
@settings(max_examples=300, deadline=None)
def test_armed_never_carries_a_breached_drawdown(steps: list[int]) -> None:
    equity = Decimal(10_000)
    state = initial_state(equity, T0)
    for i, step in enumerate(steps):
        equity += step
        state, _ = on_equity(state, equity, T0 + timedelta(seconds=i), KS)
        if state.status is KillSwitchStatus.ARMED:
            assert state.peak_equity - equity < KS.drawdown_limit
            assert state.day_start_equity - equity < KS.daily_loss_limit
        assert state.peak_equity >= equity or state.status is not KillSwitchStatus.ARMED


@given(st.lists(st.floats(0, 0.5), min_size=1, max_size=200), st.integers(1, 10))
@settings(max_examples=300, deadline=None)
def test_rate_limiter_never_admits_more_than_cap_per_window(gaps: list[float], cap: int) -> None:
    window, now, admitted = RateWindow(), 0.0, []
    for gap in gaps:
        now += gap
        if would_allow(window, now, cap):
            admitted.append(now)
        window = record(window, now)
    for t in admitted:
        # same window arithmetic as the limiter (now - t < window), so float rounding agrees
        assert sum(1 for u in admitted if 0.0 <= t - u < 1.0) <= cap


@given(st.lists(st.floats(0, 3), min_size=1, max_size=100))
@settings(max_examples=200, deadline=None)
def test_breaker_blocks_for_cooldown_after_tripping(gaps: list[float]) -> None:
    limits = BreakerLimits(max_rejects=4, window_s=5, cooldown_s=20)
    state, now = BreakerState(), 0.0
    for gap in gaps:
        now += gap
        state, tripped = record_reject(state, now, limits)
        if tripped:
            assert is_tripped(state, now)
            assert is_tripped(state, now + 19.9)
            assert not is_tripped(state, now + 20.0)
