"""Value at Risk and expected shortfall estimators.

Conventions: inputs are P&L (or returns) with gains positive; outputs are positive loss numbers.

* Historical simulation (HS): the empirical loss quantile of a window of past P&L.
* Filtered historical simulation (FHS): standardise each return by its EWMA volatility forecast,
  take the empirical quantile of the standardised shocks, rescale by today's volatility forecast.
  FHS keeps the fat tails of HS but reacts to a volatility regime change within a few
  observations, where plain HS needs the stressed days to fill a meaningful share of the window.
"""

from __future__ import annotations

import math
from collections.abc import Sequence

import numpy as np
import numpy.typing as npt

FloatArray = npt.NDArray[np.float64]


def _as_array(values: Sequence[float] | FloatArray) -> FloatArray:
    arr = np.asarray(values, dtype=np.float64)
    if arr.ndim != 1 or arr.size == 0:
        raise ValueError("expected a non-empty 1-D series")
    return arr


def historical_var(pnl: Sequence[float] | FloatArray, confidence: float = 0.99) -> float:
    arr = _as_array(pnl)
    return float(-np.quantile(arr, 1.0 - confidence, method="lower"))


def expected_shortfall(pnl: Sequence[float] | FloatArray, confidence: float = 0.99) -> float:
    """Average loss beyond the VaR quantile (always >= VaR)."""
    arr = _as_array(pnl)
    cutoff = np.quantile(arr, 1.0 - confidence, method="lower")
    return float(-arr[arr <= cutoff].mean())


def ewma_sigma(
    returns: Sequence[float] | FloatArray, lam: float, seed_var: float | None = None
) -> FloatArray:
    """One-step-ahead EWMA sigma: element t uses returns strictly before t."""
    arr = _as_array(returns)
    out = np.empty_like(arr)
    var = float(np.var(arr[: min(30, arr.size)])) if seed_var is None else seed_var
    for t, r in enumerate(arr):
        out[t] = math.sqrt(var)
        var = lam * var + (1.0 - lam) * r * r
    return out


def next_sigma(
    returns: Sequence[float] | FloatArray, lam: float, seed_var: float | None = None
) -> float:
    """EWMA sigma forecast for the observation after the last one."""
    arr = _as_array(returns)
    sig = ewma_sigma(arr, lam, seed_var)
    var = lam * sig[-1] ** 2 + (1.0 - lam) * arr[-1] ** 2
    return math.sqrt(var)


def filtered_historical(
    returns: Sequence[float] | FloatArray, lam: float = 0.94, confidence: float = 0.99
) -> tuple[float, float]:
    """FHS (VaR, ES) of the next return, as positive fractions of exposure."""
    arr = _as_array(returns)
    sig = ewma_sigma(arr, lam)
    with np.errstate(divide="ignore", invalid="ignore"):
        shocks = np.where(sig > 0, arr / sig, 0.0)
    scaled = shocks * next_sigma(arr, lam)
    return historical_var(scaled, confidence), expected_shortfall(scaled, confidence)


def rolling_forecasts(
    returns: Sequence[float] | FloatArray,
    window: int,
    lam: float = 0.94,
    confidence: float = 0.99,
) -> tuple[FloatArray, FloatArray]:
    """Out-of-sample VaR forecasts for each t >= window: (historical, filtered historical)."""
    arr = _as_array(returns)
    n = arr.size
    hs = np.full(n, np.nan)
    fhs = np.full(n, np.nan)
    for t in range(window, n):
        past = arr[t - window : t]
        hs[t] = historical_var(past, confidence)
        fhs[t] = filtered_historical(past, lam, confidence)[0]
    return hs, fhs


def kupiec_pof(exceedances: int, observations: int, confidence: float) -> tuple[float, float]:
    """Kupiec proportion-of-failures test: (likelihood-ratio statistic, p-value)."""
    if observations <= 0 or not 0 <= exceedances <= observations:
        raise ValueError("need 0 <= exceedances <= observations and observations > 0")
    p = 1.0 - confidence
    x, n = exceedances, observations
    phat = x / n

    def loglik(prob: float) -> float:
        a = (n - x) * math.log(1 - prob) if x < n else 0.0
        b = x * math.log(prob) if x > 0 else 0.0
        return a + b

    lr = -2.0 * (loglik(p) - (loglik(phat) if 0 < phat < 1 else 0.0))
    lr = max(lr, 0.0)
    p_value = math.erfc(math.sqrt(lr / 2.0))  # chi-square with 1 dof
    return lr, p_value
