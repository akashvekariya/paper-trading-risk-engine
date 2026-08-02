"""Latest quotes, simulated clock and the EWMA covariance used by the pre-trade VaR check.

Returns are sampled every `sample_s` simulated seconds rather than per tick: one-second mid
returns are dominated by bid/ask bounce on the tick grid and would overstate volatility.
"""

from __future__ import annotations

import math
from collections.abc import Mapping
from datetime import datetime
from decimal import Decimal

from desk.domain.models import Quote
from desk.domain.priors import PRIOR_CORR, PRIOR_DAILY_VOL, PRIOR_SYMBOLS
from desk.domain.risk.exposure import Covariance
from desk.domain.vol import EwmaCov, cov_from_vols_corr, lambda_from_halflife, scale_cov

SECONDS_PER_DAY = 86_400.0
MINUTES_PER_DAY = 1_440.0


class MarketData:
    def __init__(
        self,
        *,
        sample_s: float = 30.0,
        halflife_samples: float = 20.0,
        min_obs: int = 10,
        symbols: tuple[str, ...] = PRIOR_SYMBOLS,
    ) -> None:
        self._symbols = symbols
        self._quotes: dict[str, Quote] = {}
        self._now: datetime | None = None
        self._sample_s = sample_s
        self._min_obs = min_obs
        self._cov = EwmaCov(lam=lambda_from_halflife(halflife_samples), symbols=symbols)
        self._last_sample_ts: datetime | None = None
        self._last_mids: dict[str, Decimal] = {}
        self._prior = Covariance(
            symbols, cov_from_vols_corr([PRIOR_DAILY_VOL[s] for s in symbols], PRIOR_CORR)
        )

    @property
    def now(self) -> datetime | None:
        return self._now

    @property
    def quotes(self) -> Mapping[str, Quote]:
        return dict(self._quotes)

    def quote(self, symbol: str) -> Quote | None:
        return self._quotes.get(symbol)

    def mids(self) -> dict[str, Decimal]:
        return {s: q.mid for s, q in self._quotes.items()}

    def update(self, quote: Quote) -> None:
        self._quotes[quote.symbol] = quote
        if self._now is None or quote.ts > self._now:
            self._now = quote.ts
        self._maybe_sample()

    def _maybe_sample(self) -> None:
        if self._now is None or any(s not in self._quotes for s in self._symbols):
            return
        if self._last_sample_ts is None:
            self._last_sample_ts, self._last_mids = self._now, self.mids()
            return
        if (self._now - self._last_sample_ts).total_seconds() < self._sample_s:
            return
        mids = self.mids()
        returns = [float(mids[s] / self._last_mids[s] - 1) for s in self._symbols]
        self._cov = self._cov.update(returns)
        self._last_sample_ts, self._last_mids = self._now, mids

    @property
    def observations(self) -> int:
        return self._cov.n

    def covariance(self) -> Covariance:
        if self._cov.cov is None or self._cov.n < self._min_obs:
            return self._prior
        daily = scale_cov(self._cov.cov, SECONDS_PER_DAY / self._sample_s)
        return Covariance(self._symbols, daily, source="ewma")

    def sigma_1m(self) -> dict[str, float]:
        cov = self.covariance()
        return {s: math.sqrt(cov.daily[i][i] / MINUTES_PER_DAY) for i, s in enumerate(cov.symbols)}
