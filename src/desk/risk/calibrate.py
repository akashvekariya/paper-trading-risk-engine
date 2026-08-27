"""python -m desk.risk.calibrate: recompute suggested limits from the methodology's inputs and
print them next to the configured values (config/risk_limits.toml).

Inputs: prior daily vols and correlations (desk.domain.priors), the strategies' vol targets,
and the instruments' reference prices. The rules are the ones in docs/risk-methodology.md.
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from pathlib import Path

from desk.domain.instruments import INSTRUMENTS
from desk.domain.priors import PRIOR_CORR, PRIOR_DAILY_VOL, PRIOR_SYMBOLS, STRESS_CORR
from desk.domain.risk.limits import RiskLimits, parse_limits
from desk.risk.sizing import contracts, gross_limit_for_var, portfolio_sigma, vol_target_notional

REF_PRICE = {"FUTA": 5000.0, "FUTB": 2000.0, "PERPX": 60000.0, "ETFX": 100.0}
SPREAD_DAILY_VOL = 0.018  # FUTB-FUTA basis, measured on 10 s samples scaled to a day
MR_TARGET, TREND_TARGET = 40_000.0, 30_000.0
CALM_VOL_MULT = 0.75  # vol targeting scales positions up when vol is low
POSITION_HEADROOM = 2.0  # limit = 2x the largest position the strategies should ever want
Z99 = 2.326
GROSS_LOSS_CAP = 0.10  # of capital, all hedges failing at once


@dataclass(frozen=True)
class Row:
    name: str
    suggested: float
    configured: float
    rule: str


def full_size_notionals() -> dict[str, float]:
    """Signed notional per instrument with every strategy at full signal (normal regime)."""
    leg = vol_target_notional(MR_TARGET, SPREAD_DAILY_VOL)
    return {
        "FUTA": -leg,
        "FUTB": leg,
        "PERPX": vol_target_notional(TREND_TARGET, PRIOR_DAILY_VOL["PERPX"]),
        "ETFX": vol_target_notional(TREND_TARGET, PRIOR_DAILY_VOL["ETFX"]),
    }


def _var(notionals: dict[str, float], corr: tuple[tuple[float, ...], ...]) -> float:
    vols = [PRIOR_DAILY_VOL[s] for s in PRIOR_SYMBOLS]
    weights = [notionals.get(s, 0.0) for s in PRIOR_SYMBOLS]
    return Z99 * portfolio_sigma(weights, vols, corr)


def rows(limits: RiskLimits) -> list[Row]:
    full = full_size_notionals()
    out = []
    for sym in PRIOR_SYMBOLS:
        calm = abs(full[sym]) / CALM_VOL_MULT
        n = contracts(calm * POSITION_HEADROOM, REF_PRICE[sym], float(INSTRUMENTS[sym].multiplier))
        out.append(Row(f"max_position {sym}", n, limits.instruments[sym].max_position,
                       "2 x calm-regime full-size position"))  # fmt: skip
    var_normal, var_stress = _var(full, PRIOR_CORR), _var(full, STRESS_CORR)
    out.append(
        Row("desk VaR at full size (normal corr)", var_normal, float(limits.desk.var_limit), "info")
    )
    out.append(
        Row("desk VaR at full size (stress corr)", var_stress, float(limits.desk.var_limit), "info")
    )
    var_limit = 1.25 * max(var_normal, var_stress)
    out.append(
        Row(
            "var_limit (floor)",
            var_limit,
            float(limits.desk.var_limit),
            "1.25 x full-size VaR, worst corr; the budget is 3% of capital",
        )
    )
    # Gross is the model-free backstop: if every hedge fails and every position loses at once,
    # a 1-day 99% move on the whole gross must cost at most 10% of capital.
    gross_mix = sum(abs(v) for v in full.values())
    avg_vol = sum(abs(full[s]) * PRIOR_DAILY_VOL[s] for s in full) / gross_mix
    gross = GROSS_LOSS_CAP * float(limits.desk.capital) / (Z99 * avg_vol)
    out.append(
        Row("max_gross_notional", gross, float(limits.desk.max_gross_notional),
            "undiversified 99% 1-day loss on full gross <= 10% of capital")
    )  # fmt: skip
    long_only = [0.25, 0.25, 0.25, 0.25]
    vols = [PRIOR_DAILY_VOL[s] for s in PRIOR_SYMBOLS]
    directional = gross_limit_for_var(float(limits.desk.var_limit), long_only, vols, STRESS_CORR)
    out.append(
        Row("gross of an all-long book at the VaR limit", directional,
            float(limits.desk.max_gross_notional), "info: the VaR check binds first here")
    )  # fmt: skip
    dd = float(limits.desk.var_limit) / 3
    out.append(
        Row("drawdown_limit", dd, float(limits.kill_switch.drawdown_limit), "1/3 of the VaR limit")
    )
    out.append(
        Row(
            "daily_loss_limit",
            2 * dd,
            float(limits.kill_switch.daily_loss_limit),
            "2/3 of the VaR limit",
        )
    )
    for sym in ("FUTA", "PERPX"):
        sigma_1m_bps = PRIOR_DAILY_VOL[sym] / math.sqrt(1440) * 1e4
        k = limits.instruments[sym].fat_finger_sigmas
        stress = 3.5 * k * sigma_1m_bps
        out.append(
            Row(f"fat-finger band {sym} normal (bps)", k * sigma_1m_bps,
                float(limits.instruments[sym].fat_finger_bps),
                f"max(static, {k:g} x 1-min sigma); in stress {stress:.0f}")
        )  # fmt: skip
    return out


def main() -> None:
    limits = parse_limits(Path("config/risk_limits.toml").read_text())
    print(f"{'limit':<46}{'suggested':>14}{'configured':>14}  rule")
    for r in rows(limits):
        print(f"{r.name:<46}{r.suggested:>14,.0f}{r.configured:>14,.0f}  {r.rule}")


if __name__ == "__main__":
    main()
