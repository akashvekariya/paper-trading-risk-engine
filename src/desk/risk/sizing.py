"""Limit sizing helpers. The numbers they produce are discussed in docs/risk-methodology.md."""

from __future__ import annotations

import math
from collections.abc import Sequence
from statistics import NormalDist


def vol_target_notional(target_daily_vol: float, sigma_daily: float) -> float:
    """Notional whose 1-day P&L sigma equals the target (both in currency)."""
    if sigma_daily <= 0:
        raise ValueError("sigma must be positive")
    return target_daily_vol / sigma_daily


def contracts(notional: float, price: float, multiplier: float) -> int:
    return int(notional // (price * multiplier))


def portfolio_sigma(
    weights: Sequence[float], vols: Sequence[float], corr: Sequence[Sequence[float]]
) -> float:
    k = len(weights)
    total = 0.0
    for i in range(k):
        for j in range(k):
            total += weights[i] * weights[j] * vols[i] * vols[j] * corr[i][j]
    return math.sqrt(max(total, 0.0))


def gross_limit_for_var(
    var_budget: float,
    weights: Sequence[float],
    vols: Sequence[float],
    corr: Sequence[Sequence[float]],
    confidence: float = 0.99,
) -> float:
    """Largest gross notional G such that VaR(G * w) <= budget, with sum(|w|) = 1."""
    gross_w = sum(abs(w) for w in weights)
    if gross_w == 0:
        raise ValueError("weights must not all be zero")
    unit = [w / gross_w for w in weights]
    sigma = portfolio_sigma(unit, vols, corr)
    return var_budget / (NormalDist().inv_cdf(confidence) * sigma)


def blend_corr(
    corr: Sequence[Sequence[float]], stress: Sequence[Sequence[float]], weight: float
) -> tuple[tuple[float, ...], ...]:
    """Convex blend of a normal and a stressed correlation matrix (stays PSD)."""
    k = len(corr)
    return tuple(
        tuple((1 - weight) * corr[i][j] + weight * stress[i][j] for j in range(k)) for i in range(k)
    )
