from __future__ import annotations

from desk.domain.risk.breaker import BreakerState, is_tripped, record_reject
from desk.domain.risk.limits import BreakerLimits
from desk.domain.risk.rate_limit import RateWindow, record, would_allow

B = BreakerLimits(max_rejects=3, window_s=10, cooldown_s=30)


def test_breaker_trips_on_burst_and_expires() -> None:
    state = BreakerState()
    state, tripped = record_reject(state, 0.0, B)
    state, tripped = record_reject(state, 1.0, B)
    assert not tripped and not is_tripped(state, 1.0)
    state, tripped = record_reject(state, 2.0, B)
    assert tripped and is_tripped(state, 2.0)
    assert state.trips == 1
    # rejects while tripped do not extend the block
    state2, tripped2 = record_reject(state, 5.0, B)
    assert not tripped2 and state2 == state
    assert not is_tripped(state, 32.1)


def test_breaker_window_forgets_old_rejects() -> None:
    state = BreakerState()
    for t in (0.0, 1.0, 11.5):
        state, tripped = record_reject(state, t, B)
        assert not tripped
    assert state.reject_times == (11.5,)


def test_rate_window() -> None:
    w = RateWindow()
    for i in range(3):
        assert would_allow(w, 0.1 * i, 3)
        w = record(w, 0.1 * i)
    assert not would_allow(w, 0.25, 3)
    assert would_allow(w, 1.05, 3)  # the first one slid out of the window
