"""Signal maths shared by the live strategies and the vectorised backtest.

Each live (incremental) estimator has a vectorised twin over a pandas Series. They are written to
produce identical numbers on the same samples (`tests/unit/strategy/test_signals.py` checks it),
so the backtest-vs-paper gap is execution and risk, never a second implementation of the signal.
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from typing import TYPE_CHECKING

from desk.domain.vol import lambda_from_halflife

if TYPE_CHECKING:
    import pandas as pd


@dataclass
class EwmaMean:
    """m_t = lam * m_{t-1} + (1 - lam) * x_t, seeded with the first observation."""

    halflife: float
    value: float | None = None
    n: int = 0

    def update(self, x: float) -> float:
        lam = lambda_from_halflife(self.halflife)
        self.value = x if self.value is None else lam * self.value + (1 - lam) * x
        self.n += 1
        return self.value


@dataclass
class EwmaVar:
    """Zero-mean EWMA variance of increments, seeded with the first squared increment."""

    halflife: float
    value: float | None = None
    n: int = 0

    def update(self, dx: float) -> float:
        lam = lambda_from_halflife(self.halflife)
        sq = dx * dx
        self.value = sq if self.value is None else lam * self.value + (1 - lam) * sq
        self.n += 1
        return self.value

    @property
    def sigma(self) -> float | None:
        return None if self.value is None else math.sqrt(self.value)


def hysteresis_state(z: float, prev: int, entry: float, exit_: float) -> int:
    """Mean-reversion state: enter against |z| >= entry, flatten at |z| <= exit, else hold."""
    if abs(z) >= entry:
        return -1 if z > 0 else 1
    if abs(z) <= exit_:
        return 0
    return prev


def mr_fraction(z: float, state: int, full: float) -> float:
    """Position as a fraction of the vol-target size: scales with |z| up to `full`."""
    return state * min(1.0, abs(z) / full) if state else 0.0


def trend_fraction(
    fast: float, slow: float, sigma: float, slow_samples: float, scale: float
) -> float:
    """Normalised EWMA crossover, clipped to [-1, 1]."""
    if sigma <= 0:
        return 0.0
    x = (fast - slow) / (sigma * math.sqrt(slow_samples))
    return max(-1.0, min(1.0, x / scale))


# ---- vectorised twins ------------------------------------------------------------------------


def ewm_mean(series: pd.Series, halflife: float) -> pd.Series:
    alpha = 1 - lambda_from_halflife(halflife)
    return series.ewm(alpha=alpha, adjust=False).mean()


def ewm_var_of_increments(series: pd.Series, halflife: float) -> pd.Series:
    """Variance of first differences; NaN at the first sample (no increment yet)."""
    alpha = 1 - lambda_from_halflife(halflife)
    dx2 = series.diff() ** 2
    return dx2.ewm(alpha=alpha, adjust=False, ignore_na=True).mean()


def hysteresis_vectorised(z: pd.Series, entry: float, exit_: float) -> pd.Series:
    """Same rule as `hysteresis_state`, as a forward-filled event series."""
    events = pd_series_like(z, math.nan)
    events[z.abs() <= exit_] = 0.0
    events[z >= entry] = -1.0
    events[z <= -entry] = 1.0
    return events.ffill().fillna(0.0)


def pd_series_like(z: pd.Series, fill: float) -> pd.Series:
    out = z.copy()
    out[:] = fill
    return out
