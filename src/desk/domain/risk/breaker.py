"""Reject-storm circuit breaker.

A strategy that keeps sending orders the desk refuses is malfunctioning (stale state, a sizing
loop, a disconnect it has not noticed). After `max_rejects` rejects inside `window_s` its orders are
refused outright for `cooldown_s`, so it cannot flood the gateway, the audit log or the venue.
Uses wall-clock seconds: it protects infrastructure, which runs in real time.
"""

from __future__ import annotations

from pydantic import Field

from desk.domain.models import Frozen
from desk.domain.risk.limits import BreakerLimits


class BreakerState(Frozen):
    reject_times: tuple[float, ...] = Field(default=())
    tripped_until: float | None = None
    trips: int = 0


def is_tripped(state: BreakerState, now: float) -> bool:
    return state.tripped_until is not None and now < state.tripped_until


def record_reject(
    state: BreakerState, now: float, limits: BreakerLimits
) -> tuple[BreakerState, bool]:
    """Count a reject. Returns the new state and whether the breaker tripped on this reject."""
    if is_tripped(state, now):
        return state, False
    recent = (*tuple(t for t in state.reject_times if now - t < limits.window_s), now)
    if len(recent) >= limits.max_rejects:
        tripped = BreakerState(
            reject_times=(), tripped_until=now + limits.cooldown_s, trips=state.trips + 1
        )
        return tripped, True
    return state.model_copy(update={"reject_times": recent}), False
