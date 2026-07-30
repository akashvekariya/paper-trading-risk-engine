"""Intraday drawdown kill switch as a pure state machine.

    ARMED --drawdown from peak >= limit--> COOLDOWN --cooldown elapsed--> ARMED (peak reset)
    ARMED/COOLDOWN --loss from day start >= daily limit--> HALTED_DAY --manual release--> ARMED
    any --operator engage--> MANUAL --manual release--> ARMED (peak reset)

While not ARMED only risk-reducing orders pass. Resetting the peak on resume matters: without it
the desk would re-trip on the very next mark because the drawdown is still above the limit.
"""

from __future__ import annotations

from datetime import date, timedelta
from decimal import Decimal

from pydantic import AwareDatetime

from desk.domain.enums import KillSwitchStatus
from desk.domain.models import Frozen
from desk.domain.risk.limits import KillSwitchLimits


class KillSwitchState(Frozen):
    status: KillSwitchStatus = KillSwitchStatus.ARMED
    peak_equity: Decimal
    day_start_equity: Decimal
    day: date
    cooldown_until: AwareDatetime | None = None
    reason: str | None = None
    since: AwareDatetime | None = None

    @property
    def allows_new_risk(self) -> bool:
        return self.status.allows_new_risk


class KillSwitchTransition(Frozen):
    ts: AwareDatetime
    from_status: KillSwitchStatus
    to_status: KillSwitchStatus
    trigger: str
    equity: Decimal
    peak_equity: Decimal
    drawdown: Decimal
    detail: str = ""


def initial_state(equity: Decimal, now: AwareDatetime) -> KillSwitchState:
    return KillSwitchState(peak_equity=equity, day_start_equity=equity, day=now.date())


def _move(
    state: KillSwitchState,
    to: KillSwitchStatus,
    *,
    now: AwareDatetime,
    equity: Decimal,
    trigger: str,
    detail: str,
    **update: object,
) -> tuple[KillSwitchState, KillSwitchTransition]:
    transition = KillSwitchTransition(
        ts=now,
        from_status=state.status,
        to_status=to,
        trigger=trigger,
        equity=equity,
        peak_equity=state.peak_equity,
        drawdown=state.peak_equity - equity,
        detail=detail,
    )
    new = state.model_copy(update={"status": to, "since": now, "reason": detail, **update})
    return new, transition


def _roll_day(
    state: KillSwitchState, equity: Decimal, now: AwareDatetime
) -> tuple[KillSwitchState, KillSwitchTransition | None]:
    """A new trading day resets the baselines and lifts automatic halts."""
    state = state.model_copy(
        update={"day": now.date(), "day_start_equity": equity, "peak_equity": equity}
    )
    if state.status in (KillSwitchStatus.COOLDOWN, KillSwitchStatus.HALTED_DAY):
        return _move(
            state, KillSwitchStatus.ARMED, now=now, equity=equity,
            trigger="new_day", detail="new trading day", cooldown_until=None,
        )  # fmt: skip
    return state, None


def _check_armed(
    state: KillSwitchState, equity: Decimal, now: AwareDatetime, limits: KillSwitchLimits
) -> tuple[KillSwitchState, KillSwitchTransition | None]:
    if equity > state.peak_equity:
        return state.model_copy(update={"peak_equity": equity}), None
    drawdown = state.peak_equity - equity
    if drawdown < limits.drawdown_limit:
        return state, None
    return _move(
        state, KillSwitchStatus.COOLDOWN, now=now, equity=equity, trigger="drawdown",
        detail=f"drawdown {drawdown:.0f} >= {limits.drawdown_limit}",
        cooldown_until=now + timedelta(seconds=limits.cooldown_s),
    )  # fmt: skip


def on_equity(
    state: KillSwitchState, equity: Decimal, now: AwareDatetime, limits: KillSwitchLimits
) -> tuple[KillSwitchState, KillSwitchTransition | None]:
    """Feed a new desk equity mark. Returns the new state and the transition, if any."""
    if now.date() != state.day:
        state, rolled = _roll_day(state, equity, now)
        if rolled is not None:
            return state, rolled
    daily_loss = state.day_start_equity - equity
    auto = (KillSwitchStatus.ARMED, KillSwitchStatus.COOLDOWN)
    if daily_loss >= limits.daily_loss_limit and state.status in auto:
        return _move(
            state, KillSwitchStatus.HALTED_DAY, now=now, equity=equity, trigger="daily_loss",
            detail=f"daily loss {daily_loss:.0f} >= {limits.daily_loss_limit}",
            cooldown_until=None,
        )  # fmt: skip
    if state.status is KillSwitchStatus.ARMED:
        return _check_armed(state, equity, now, limits)
    cooled = state.cooldown_until is not None and now >= state.cooldown_until
    if state.status is KillSwitchStatus.COOLDOWN and cooled:
        return _move(
            state, KillSwitchStatus.ARMED, now=now, equity=equity, trigger="cooldown_elapsed",
            detail="cooldown elapsed, peak reset", cooldown_until=None, peak_equity=equity,
        )  # fmt: skip
    return state, None


def engage(
    state: KillSwitchState, now: AwareDatetime, equity: Decimal, reason: str
) -> tuple[KillSwitchState, KillSwitchTransition | None]:
    if state.status is KillSwitchStatus.MANUAL:
        return state, None
    return _move(
        state,
        KillSwitchStatus.MANUAL,
        now=now,
        equity=equity,
        trigger="manual_engage",
        detail=reason or "operator engaged",
        cooldown_until=None,
    )


def release(
    state: KillSwitchState, now: AwareDatetime, equity: Decimal, reason: str = ""
) -> tuple[KillSwitchState, KillSwitchTransition | None]:
    if state.status is KillSwitchStatus.ARMED:
        return state, None
    return _move(
        state,
        KillSwitchStatus.ARMED,
        now=now,
        equity=equity,
        trigger="manual_release",
        detail=reason or "operator released",
        cooldown_until=None,
        peak_equity=equity,
    )
