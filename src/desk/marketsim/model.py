"""Deterministic synthetic market: regimes, correlated shocks, a cointegrated futures pair,
a perp with funding, spreads that widen with volatility, and a scheduled stress event.

No I/O and no clocks: given a Scenario (and its seed) the sequence of quotes is identical on
every run, which is what makes the backtest-vs-paper comparison and the integration test
reproducible.
"""

from __future__ import annotations

import math
from collections.abc import Iterator
from datetime import timedelta
from decimal import Decimal

import numpy as np

from desk.domain.enums import Regime
from desk.domain.instruments import INSTRUMENTS
from desk.domain.models import Quote
from desk.marketsim.scenario import (
    INSTRUMENT_PARAMS,
    NORMAL_CORR,
    STRESS_CORR,
    InstrumentParams,
    Scenario,
)

SECONDS_PER_DAY = 86_400.0
FACTOR_SYMBOLS = ("FUTA", "PERPX", "ETFX")
FUNDING_CAP = 0.0075


def _decay(dt: float, halflife: float) -> float:
    return math.exp(-math.log(2.0) * dt / halflife)


class MarketModel:
    def __init__(self, scenario: Scenario) -> None:
        self.sc = scenario
        self.rng = np.random.Generator(np.random.PCG64(scenario.seed))
        self.step_index = 0
        self.log_price = {s: math.log(p.start_price) for s, p in INSTRUMENT_PARAMS.items()}
        self.drift = dict.fromkeys(INSTRUMENT_PARAMS, 0.0)
        self.basis = 0.0  # log FUTB - log FUTA - const
        self.premium = scenario.funding_base
        self.calm = False
        self._chol_normal = np.linalg.cholesky(np.array(NORMAL_CORR))
        self._chol_stress = np.linalg.cholesky(np.array(STRESS_CORR))
        self._futb_anchor = math.log(INSTRUMENT_PARAMS["FUTB"].start_price) - math.log(
            INSTRUMENT_PARAMS["FUTA"].start_price
        )

    # ---- schedule ---------------------------------------------------------------------------

    def _phase(self, t: float) -> tuple[str, float]:
        """('normal' | 'melt_up' | 'stress' | 'recovery', seconds since that phase began)."""
        s0 = self.sc.stress_start_s
        s1 = s0 + self.sc.stress_duration_s
        if s0 - self.sc.stress.melt_up_s <= t < s0:
            return "melt_up", t - (s0 - self.sc.stress.melt_up_s)
        if s0 <= t < s1:
            return "stress", t - s0
        if t >= s1:
            return "recovery", t - s1
        return "normal", t

    def _vol_mult(self, phase: str, since: float) -> float:
        base = self.sc.calm_vol_mult if self.calm else 1.0
        ev = self.sc.stress
        if phase == "stress":
            return ev.vol_mult
        if phase == "recovery":
            return base + (ev.vol_mult - base) * _decay(since, ev.recovery_halflife_s)
        return base

    def _scheduled_drift(self, symbol: str, phase: str, since: float) -> float:
        ev = self.sc.stress
        if phase == "melt_up":
            return ev.melt_up.get(symbol, 0.0) / ev.melt_up_s
        if phase == "stress":
            tau = self.sc.stress_duration_s / ev.crash_front_load
            norm = tau * (1 - math.exp(-self.sc.stress_duration_s / tau))
            return ev.crash.get(symbol, 0.0) * math.exp(-since / tau) / norm
        return 0.0

    def _basis_target(self, t: float) -> float:
        ev = self.sc.stress
        s0 = self.sc.stress_start_s
        s1 = s0 + self.sc.stress_duration_s
        if s0 - ev.basis_creep_s <= t < s0:
            return ev.basis_creep * (t - (s0 - ev.basis_creep_s)) / ev.basis_creep_s
        if s0 <= t < s1:
            ramp = min(1.0, (t - s0) / (0.6 * self.sc.stress_duration_s))
            start = ev.basis_creep + ev.basis_gap
            return start + (ev.basis_dislocation - start) * ramp
        if t >= s1:
            return ev.basis_dislocation * _decay(t - s1, ev.basis_recovery_halflife_s)
        return 0.0

    # ---- dynamics ---------------------------------------------------------------------------

    def _update_regime(self, dt: float) -> None:
        if self.rng.random() < self.sc.regime_switch_per_s * dt:
            self.calm = not self.calm

    def _update_drifts(self, dt: float) -> None:
        a = math.exp(-dt / self.sc.drift_tau_s)
        for sym, p in INSTRUMENT_PARAMS.items():
            shock = p.drift_sd_per_s * math.sqrt(1 - a * a) * self.rng.standard_normal()
            self.drift[sym] = self.drift[sym] * a + shock

    def _factor_returns(self, dt: float, v: float, phase: str, since: float) -> dict[str, float]:
        chol = self._chol_stress if phase == "stress" else self._chol_normal
        shocks = chol @ self.rng.standard_normal(3)
        out = {}
        for i, sym in enumerate(FACTOR_SYMBOLS):
            p = INSTRUMENT_PARAMS[sym]
            sigma = p.daily_vol / math.sqrt(SECONDS_PER_DAY) * v * math.sqrt(dt)
            mu = (self.drift[sym] + self._scheduled_drift(sym, phase, since)) * dt
            gap = self.sc.stress.gap.get(sym, 0.0) if phase == "stress" and since < dt else 0.0
            out[sym] = mu + sigma * float(shocks[i]) + gap
        return out

    def _update_basis(self, dt: float, v: float, t: float, gap: bool) -> None:
        kappa = math.log(2.0) / self.sc.spread_halflife_s
        sigma = self.sc.spread_sd * math.sqrt(2 * kappa)  # stationary sd = spread_sd
        if gap:
            self.basis += self.sc.stress.basis_gap
        self.basis += kappa * (self._basis_target(t) - self.basis) * dt
        self.basis += sigma * v * math.sqrt(dt) * self.rng.standard_normal()

    def _update_funding(self, dt: float, phase: str) -> None:
        if phase == "stress":
            target = self.sc.stress.funding_target
        else:
            norm = self.drift["PERPX"] / INSTRUMENT_PARAMS["PERPX"].drift_sd_per_s
            target = self.sc.funding_base + self.sc.funding_sensitivity * norm
        k = 1 - _decay(dt, self.sc.funding_halflife_s / (4 if phase == "stress" else 1))
        self.premium += k * (target - self.premium) + 2e-6 * self.rng.standard_normal()

    # ---- quotes -----------------------------------------------------------------------------

    def _quote(
        self, sym: str, p: InstrumentParams, v: float, ret: float, phase: str, ts_offset: float
    ) -> Quote:
        inst = INSTRUMENTS[sym]
        tick = float(inst.tick_size)
        stress_mult = self.sc.stress.spread_mult if phase == "stress" else 1.0
        widen = (1.0 + 1.2 * max(v - 1.0, 0.0)) * stress_mult
        spread_ticks = max(1, round(p.spread_ticks * widen * (1 + 0.3 * self.rng.random())))
        mid = math.exp(self.log_price[sym])
        bid_ticks = math.floor((mid - spread_ticks * tick / 2) / tick)
        size_div = v * (self.sc.stress.size_div if phase == "stress" else 1.0)
        bid_size = max(1, int(p.top_size * self.rng.uniform(0.5, 1.5) / size_div))
        ask_size = max(1, int(p.top_size * self.rng.uniform(0.5, 1.5) / size_div))
        sigma = p.daily_vol / math.sqrt(SECONDS_PER_DAY) * v * math.sqrt(self.sc.step_s)
        imbalance = math.tanh(ret / sigma) if sigma > 0 else 0.0
        lam = p.volume_per_s * self.sc.step_s * v / 2
        buy_vol = int(self.rng.poisson(lam * (1 + 0.6 * imbalance)))
        sell_vol = int(self.rng.poisson(lam * (1 - 0.6 * imbalance)))
        funding = None
        if inst.funding_interval_hours is not None:
            capped = max(-FUNDING_CAP, min(FUNDING_CAP, self.premium))
            funding = Decimal(f"{capped:.6f}")
        bid = Decimal(bid_ticks) * inst.tick_size
        return Quote(
            symbol=sym,
            ts=self.sc.start + timedelta(seconds=ts_offset),
            bid=bid,
            ask=bid + spread_ticks * inst.tick_size,
            bid_size=bid_size,
            ask_size=ask_size,
            buy_volume=buy_vol,
            sell_volume=sell_vol,
            regime=Regime.STRESS
            if phase == "stress"
            else (Regime.CALM if self.calm else Regime.NORMAL),
            stress_event=phase == "stress",
            funding_rate=funding,
        )

    def step(self) -> list[Quote]:
        """Advance one step and return one quote per instrument (same timestamp)."""
        dt = self.sc.step_s
        self.step_index += 1
        t = self.step_index * dt
        phase, since = self._phase(t)
        self._update_regime(dt)
        self._update_drifts(dt)
        v = self._vol_mult(phase, since)
        rets = self._factor_returns(dt, v, phase, since)
        old_basis = self.basis
        self._update_basis(dt, v, t, gap=phase == "stress" and since < dt)
        self._update_funding(dt, phase)
        for sym, r in rets.items():
            self.log_price[sym] += r
        self.log_price["FUTB"] = self.log_price["FUTA"] + self._futb_anchor + self.basis
        rets["FUTB"] = rets["FUTA"] + (self.basis - old_basis)
        return [
            self._quote(sym, INSTRUMENT_PARAMS[sym], v, rets[sym], phase, t)
            for sym in INSTRUMENT_PARAMS
        ]

    def run(self) -> Iterator[list[Quote]]:
        steps = int(self.sc.duration_s / self.sc.step_s)
        for _ in range(steps):
            yield self.step()
