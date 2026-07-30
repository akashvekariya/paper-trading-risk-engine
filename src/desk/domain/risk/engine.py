"""Runs the pre-trade checks in order and produces one auditable decision."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from decimal import Decimal

from desk.domain.enums import RejectReason
from desk.domain.models import OrderRequest
from desk.domain.risk.checks import CHECKS, Check, CheckResult, RiskContext, build_view
from desk.domain.risk.limits import RiskLimits


@dataclass(frozen=True, slots=True)
class RiskDecision:
    accepted: bool
    reason: RejectReason | None
    detail: str
    checks: tuple[CheckResult, ...]
    arrival_mid: Decimal | None
    reduce_only: bool
    metrics: Mapping[str, float] = field(default_factory=dict)

    @property
    def failed_check(self) -> str | None:
        return None if self.accepted else self.checks[-1].name


def evaluate(
    req: OrderRequest,
    ctx: RiskContext,
    limits: RiskLimits,
    checks: Sequence[Check] = CHECKS,
) -> RiskDecision:
    """Run checks until the first failure. Every executed check's metrics go to the audit log."""
    view = build_view(req, ctx, limits)
    results: list[CheckResult] = []
    metrics: dict[str, float] = {}
    for check in checks:
        result = check(view, ctx, limits)
        results.append(result)
        metrics.update(result.metrics)
        if not result.passed:
            return RiskDecision(
                accepted=False,
                reason=result.reason,
                detail=result.detail,
                checks=tuple(results),
                arrival_mid=view.ref_mid,
                reduce_only=view.reduce_only,
                metrics=metrics,
            )
    return RiskDecision(
        accepted=True,
        reason=None,
        detail="all checks passed",
        checks=tuple(results),
        arrival_mid=view.ref_mid,
        reduce_only=view.reduce_only,
        metrics=metrics,
    )
