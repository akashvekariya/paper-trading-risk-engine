"""Scenario parameters for the synthetic market. Every number here is fictional.

Volatilities are daily, for simple returns. The simulator works in seconds and scales by
sqrt(86400), i.e. it treats the market as trading around the clock (the crypto perp does).
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timedelta
from types import MappingProxyType
from typing import Final

from desk.config import MarketSimSettings


@dataclass(frozen=True, slots=True)
class InstrumentParams:
    start_price: float
    daily_vol: float  # FUTB: vol of the common factor it inherits from FUTA (the spread adds more)
    spread_ticks: int
    top_size: int  # typical displayed size at the best bid/ask
    volume_per_s: float  # typical aggressive volume per second (both sides)
    drift_sd_per_s: float  # stationary sd of the latent drift (creates trends)


INSTRUMENT_PARAMS: Final = MappingProxyType(
    {
        "FUTA": InstrumentParams(5000.0, 0.020, 1, 40, 6.0, 5.6e-7),
        "FUTB": InstrumentParams(2000.0, 0.020, 1, 150, 25.0, 0.0),
        "PERPX": InstrumentParams(60000.0, 0.040, 2, 3000, 900.0, 1.1e-6),
        "ETFX": InstrumentParams(100.0, 0.012, 1, 20000, 4000.0, 3.3e-7),
    }
)

# Factor correlation of FUTA, PERPX, ETFX shocks (FUTB follows FUTA plus its own spread noise).
NORMAL_CORR: Final = ((1.0, 0.40, 0.85), (0.40, 1.0, 0.35), (0.85, 0.35, 1.0))
STRESS_CORR: Final = ((1.0, 0.90, 0.95), (0.90, 1.0, 0.90), (0.95, 0.90, 1.0))


@dataclass(frozen=True, slots=True)
class StressEvent:
    """A scheduled dislocation: vol spike, correlation spike, crash, spread blow-out."""

    vol_mult: float = 3.5
    spread_mult: float = 2.0  # on top of the vol-driven widening
    size_div: float = 3.0
    crash: MappingProxyType[str, float] = field(
        default_factory=lambda: MappingProxyType({"FUTA": -0.04, "PERPX": -0.10, "ETFX": -0.035})
    )
    gap: MappingProxyType[str, float] = field(
        default_factory=lambda: MappingProxyType({"FUTA": -0.012, "PERPX": -0.03, "ETFX": -0.01})
    )  # instantaneous move on the first stressed step: nobody can trade out of a gap
    crash_front_load: float = 3.0  # crash drift decays as exp(-3 t / duration): front-loaded
    basis_creep: float = -0.006  # the pair starts to decouple before the vol spike ...
    basis_creep_s: float = 1200.0  # ... over the 20 minutes before the event
    basis_gap: float = -0.004
    basis_dislocation: float = -0.018  # FUTB underperforms FUTA by 1.8% at the trough
    funding_target: float = -0.003  # perp funding goes deeply negative
    melt_up_s: float = 1800.0  # rally before the event (trend followers get long)
    melt_up: MappingProxyType[str, float] = field(
        default_factory=lambda: MappingProxyType({"FUTA": 0.006, "PERPX": 0.03, "ETFX": 0.005})
    )
    recovery_halflife_s: float = 600.0  # vol decays back after the event
    basis_recovery_halflife_s: float = 1200.0  # the dislocation closes slowly afterwards


@dataclass(frozen=True, slots=True)
class Scenario:
    seed: int
    start: datetime
    step_s: float
    duration_s: float
    stress_start_s: float
    stress_duration_s: float
    stress: StressEvent = field(default_factory=StressEvent)
    spread_halflife_s: float = 240.0  # FUTB-FUTA basis mean reversion
    spread_sd: float = 0.0008  # stationary sd of the basis (8 bps)
    drift_tau_s: float = 2700.0  # persistence of trends
    regime_switch_per_s: float = 1.0 / 1800.0  # calm <-> normal switching intensity
    calm_vol_mult: float = 0.75
    funding_base: float = 0.0002  # 2 bp per 8h in a neutral market
    funding_sensitivity: float = 0.0006  # per unit of normalised perp drift
    funding_halflife_s: float = 1800.0

    @property
    def end(self) -> datetime:
        return self.start + timedelta(seconds=self.duration_s)

    @property
    def stress_window(self) -> tuple[datetime, datetime]:
        begin = self.start + timedelta(seconds=self.stress_start_s)
        return begin, begin + timedelta(seconds=self.stress_duration_s)

    @classmethod
    def from_settings(cls, s: MarketSimSettings) -> Scenario:
        return cls(
            seed=s.seed,
            start=s.start,
            step_s=s.step_s,
            duration_s=s.duration_s,
            stress_start_s=s.stress_start_s,
            stress_duration_s=s.stress_duration_s,
        )
