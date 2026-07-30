"""EWMA volatility and covariance (RiskMetrics style, zero-mean returns).

Immutable estimators: `update` returns a new estimator. The strategy service uses `EwmaVol` to
size positions, the gateway uses `EwmaCov` for the pre-trade VaR check, and the backtest uses the
vectorised twin in `desk.strategy.signals` (a test asserts they agree).
"""

from __future__ import annotations

import math
from collections.abc import Sequence

from pydantic import Field

from desk.domain.models import Frozen


def lambda_from_halflife(halflife: float) -> float:
    """Decay factor whose weights halve every `halflife` observations."""
    if halflife <= 0:
        raise ValueError("halflife must be positive")
    return float(0.5 ** (1.0 / halflife))


class EwmaVol(Frozen):
    lam: float = Field(gt=0, lt=1)
    variance: float | None = None
    n: int = 0

    def update(self, ret: float) -> EwmaVol:
        sq = ret * ret
        var = sq if self.variance is None else self.lam * self.variance + (1 - self.lam) * sq
        return self.model_copy(update={"variance": var, "n": self.n + 1})

    @property
    def sigma(self) -> float | None:
        return None if self.variance is None else math.sqrt(self.variance)

    def sigma_or(self, prior: float, min_obs: int) -> float:
        """Estimated sigma once warmed up, otherwise the prior."""
        sigma = self.sigma
        return prior if sigma is None or self.n < min_obs else sigma


class EwmaCov(Frozen):
    """EWMA covariance of a fixed vector of return series."""

    lam: float = Field(gt=0, lt=1)
    symbols: tuple[str, ...]
    cov: tuple[tuple[float, ...], ...] | None = None
    n: int = 0

    def update(self, returns: Sequence[float]) -> EwmaCov:
        if len(returns) != len(self.symbols):
            raise ValueError("return vector length does not match symbols")
        k = len(returns)
        outer = [[returns[i] * returns[j] for j in range(k)] for i in range(k)]
        if self.cov is None:
            new = outer
        else:
            new = [
                [self.lam * self.cov[i][j] + (1 - self.lam) * outer[i][j] for j in range(k)]
                for i in range(k)
            ]
        return self.model_copy(update={"cov": tuple(tuple(row) for row in new), "n": self.n + 1})


def scale_cov(cov: Sequence[Sequence[float]], factor: float) -> tuple[tuple[float, ...], ...]:
    """Scale a covariance matrix, e.g. from per-sample to per-day (factor = samples per day)."""
    return tuple(tuple(v * factor for v in row) for row in cov)


def cov_from_vols_corr(
    vols: Sequence[float], corr: Sequence[Sequence[float]]
) -> tuple[tuple[float, ...], ...]:
    k = len(vols)
    return tuple(tuple(vols[i] * vols[j] * corr[i][j] for j in range(k)) for i in range(k))
