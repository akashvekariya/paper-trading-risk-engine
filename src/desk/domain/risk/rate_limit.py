"""Sliding-window order rate limit (wall-clock seconds).

Every submission counts, accepted or not, so a strategy hammering the gateway stays throttled
until it slows down. Idempotent replays are answered before this check and do not count.
"""

from __future__ import annotations

from pydantic import Field

from desk.domain.models import Frozen

WINDOW_S = 1.0


class RateWindow(Frozen):
    times: tuple[float, ...] = Field(default=())


def _recent(state: RateWindow, now: float, window_s: float) -> tuple[float, ...]:
    return tuple(t for t in state.times if now - t < window_s)


def would_allow(
    state: RateWindow, now: float, max_per_window: int, window_s: float = WINDOW_S
) -> bool:
    return len(_recent(state, now, window_s)) < max_per_window


def record(state: RateWindow, now: float, window_s: float = WINDOW_S) -> RateWindow:
    return RateWindow(times=(*_recent(state, now, window_s), now))
