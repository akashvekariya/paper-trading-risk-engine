"""The two strategies, as incremental state machines fed one price sample per decision.

Both size from an EWMA volatility estimate (vol targeting): when realised vol doubles, the
position halves. That is the first line of risk control and it acts before any desk limit.
"""

from __future__ import annotations

import math
from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import Protocol

from desk.domain.instruments import get_instrument
from desk.strategy.signals import (
    EwmaMean,
    EwmaVar,
    hysteresis_state,
    mr_fraction,
    trend_fraction,
)


class Strategy(Protocol):
    @property
    def strategy_id(self) -> str: ...
    @property
    def symbols(self) -> tuple[str, ...]: ...
    @property
    def passive(self) -> bool:
        """True: works limit orders at the near touch; False: crosses the spread."""
        ...

    def on_sample(self, mids: Mapping[str, float]) -> None: ...
    def targets(self, mids: Mapping[str, float]) -> dict[str, int]: ...


def contracts(notional: float, symbol: str, mid: float) -> int:
    return round(notional / (mid * float(get_instrument(symbol).multiplier)))


@dataclass(frozen=True)
class MRParams:
    leg_a: str = "FUTA"
    leg_b: str = "FUTB"
    mean_halflife: float = 180.0  # samples (10 s each: 30 minutes)
    dev_halflife: float = 180.0
    vol_halflife: float = 60.0
    entry: float = 2.0
    exit: float = 0.5
    full: float = 3.0
    target_vol: float = 40_000.0  # USD daily P&L sigma of the spread position
    min_obs: int = 30
    samples_per_day: float = 8640.0


@dataclass
class SpreadMeanReversion:
    """Trades log(FUTB) - log(FUTA) back to its EWMA mean; long spread = long FUTB, short FUTA."""

    params: MRParams = field(default_factory=MRParams)
    strategy_id: str = "mr_spread"
    passive: bool = False

    def __post_init__(self) -> None:
        p = self.params
        self.symbols: tuple[str, ...] = (p.leg_a, p.leg_b)
        self.mean = EwmaMean(p.mean_halflife)
        self.dev = EwmaVar(p.dev_halflife)
        self.vol = EwmaVar(p.vol_halflife)
        self.prev: float | None = None
        self.z = 0.0
        self.state = 0
        self.n = 0

    def on_sample(self, mids: Mapping[str, float]) -> None:
        p = self.params
        s = math.log(mids[p.leg_b]) - math.log(mids[p.leg_a])
        m = self.mean.update(s)
        var = self.dev.update(s - m)
        self.z = (s - m) / math.sqrt(var) if var > 0 else 0.0
        if self.prev is not None:
            self.vol.update(s - self.prev)
        self.prev = s
        self.state = hysteresis_state(self.z, self.state, p.entry, p.exit)
        self.n += 1

    def targets(self, mids: Mapping[str, float]) -> dict[str, int]:
        p = self.params
        sigma = self.vol.sigma
        if self.n < p.min_obs or not sigma:
            return {p.leg_a: 0, p.leg_b: 0}
        notional = mr_fraction(self.z, self.state, p.full) * p.target_vol
        notional /= sigma * math.sqrt(p.samples_per_day)
        return {
            p.leg_a: contracts(-notional, p.leg_a, mids[p.leg_a]),
            p.leg_b: contracts(notional, p.leg_b, mids[p.leg_b]),
        }


@dataclass(frozen=True)
class TrendParams:
    symbols: tuple[str, ...] = ("PERPX", "ETFX")
    fast_halflife: float = 30.0  # samples: 5 minutes
    slow_halflife: float = 180.0  # 30 minutes
    vol_halflife: float = 60.0
    scale: float = 1.0
    target_vol: float = 30_000.0  # USD daily P&L sigma per instrument at full signal
    min_obs: int = 30
    samples_per_day: float = 8640.0


@dataclass
class _TrendLeg:
    fast: EwmaMean
    slow: EwmaMean
    vol: EwmaVar
    prev: float | None = None


@dataclass
class TrendVolTarget:
    """EWMA crossover on log prices, position = signal * target vol / EWMA vol."""

    params: TrendParams = field(default_factory=TrendParams)
    strategy_id: str = "trend_vt"
    passive: bool = True

    def __post_init__(self) -> None:
        p = self.params
        self.symbols: tuple[str, ...] = p.symbols
        self.legs = {
            s: _TrendLeg(
                EwmaMean(p.fast_halflife), EwmaMean(p.slow_halflife), EwmaVar(p.vol_halflife)
            )
            for s in p.symbols
        }
        self.n = 0

    def on_sample(self, mids: Mapping[str, float]) -> None:
        for sym, leg in self.legs.items():
            x = math.log(mids[sym])
            leg.fast.update(x)
            leg.slow.update(x)
            if leg.prev is not None:
                leg.vol.update(x - leg.prev)
            leg.prev = x
        self.n += 1

    def fraction(self, symbol: str) -> float:
        leg = self.legs[symbol]
        sigma = leg.vol.sigma
        if (
            self.n < self.params.min_obs
            or not sigma
            or leg.fast.value is None
            or leg.slow.value is None
        ):
            return 0.0
        return trend_fraction(
            leg.fast.value, leg.slow.value, sigma, self.params.slow_halflife, self.params.scale
        )

    def targets(self, mids: Mapping[str, float]) -> dict[str, int]:
        p = self.params
        out = {}
        for sym, leg in self.legs.items():
            sigma = leg.vol.sigma
            if self.n < p.min_obs or not sigma:
                out[sym] = 0
                continue
            notional = self.fraction(sym) * p.target_vol / (sigma * math.sqrt(p.samples_per_day))
            out[sym] = contracts(notional, sym, mids[sym])
        return out
