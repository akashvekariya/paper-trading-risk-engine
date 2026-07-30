from __future__ import annotations

import numpy as np
import pytest

from desk.domain.priors import PRIOR_CORR, STRESS_CORR
from desk.risk.sizing import (
    blend_corr,
    contracts,
    gross_limit_for_var,
    portfolio_sigma,
    vol_target_notional,
)
from desk.risk.var import (
    ewma_sigma,
    expected_shortfall,
    filtered_historical,
    historical_var,
    kupiec_pof,
    next_sigma,
    rolling_forecasts,
)


def test_historical_var_and_es_on_known_sample() -> None:
    pnl = np.arange(-50, 50, dtype=float)  # 100 points, worst = -50
    assert historical_var(pnl, 0.95) == pytest.approx(46)
    assert expected_shortfall(pnl, 0.95) == pytest.approx(48)
    assert expected_shortfall(pnl, 0.95) >= historical_var(pnl, 0.95)


def test_var_input_validation() -> None:
    with pytest.raises(ValueError, match="non-empty"):
        historical_var([], 0.99)


def test_fhs_reacts_to_vol_regime_faster_than_hs() -> None:
    rng = np.random.default_rng(7)
    calm = rng.standard_normal(480) * 0.01
    stressed = rng.standard_normal(20) * 0.04
    series = np.concatenate([calm, stressed])
    hs = historical_var(series, 0.99)
    fhs, fhs_es = filtered_historical(series, lam=0.94, confidence=0.99)
    assert fhs > hs  # FHS rescales to today's (high) vol
    assert fhs_es >= fhs


def test_ewma_sigma_is_one_step_ahead() -> None:
    r = np.array([0.0, 0.0, 0.1, 0.0])
    sig = ewma_sigma(r, lam=0.5, seed_var=0.0)
    assert sig[2] == 0.0  # the shock at t=2 is not known at t=2
    assert sig[3] == pytest.approx(np.sqrt(0.5 * 0.01))
    assert next_sigma(r, 0.5, seed_var=0.0) == pytest.approx(np.sqrt(0.25 * 0.01))


def test_rolling_forecasts_and_kupiec() -> None:
    rng = np.random.default_rng(1)
    r = rng.standard_normal(600) * 0.01
    hs, fhs = rolling_forecasts(r, window=250)
    assert np.isnan(hs[:250]).all() and not np.isnan(hs[250:]).any()
    exceed = int((r[250:] < -hs[250:]).sum())
    lr, p = kupiec_pof(exceed, 350, 0.99)
    assert lr >= 0 and 0 <= p <= 1
    assert kupiec_pof(0, 100, 0.99)[1] > 0.1  # zero failures in 100 at 1% is not a rejection
    assert kupiec_pof(10, 100, 0.99)[1] < 0.01  # ten is
    with pytest.raises(ValueError, match="exceedances"):
        kupiec_pof(5, 3, 0.99)


def test_sizing_helpers() -> None:
    assert vol_target_notional(40_000, 0.02) == pytest.approx(2_000_000)
    assert contracts(2_000_000, 5000, 50) == 8
    with pytest.raises(ValueError, match="sigma"):
        vol_target_notional(1, 0)


def test_gross_limit_shrinks_under_stressed_correlation() -> None:
    vols = (0.02, 0.027, 0.04, 0.012)
    weights = (0.3, 0.2, 0.2, 0.3)  # all long
    normal = gross_limit_for_var(300_000, weights, vols, PRIOR_CORR)
    stressed = gross_limit_for_var(300_000, weights, vols, STRESS_CORR)
    assert stressed < normal
    mixed = blend_corr(PRIOR_CORR, STRESS_CORR, 0.5)
    assert stressed < gross_limit_for_var(300_000, weights, vols, mixed) < normal
    hedged = portfolio_sigma((0.5, -0.5, 0, 0), vols, PRIOR_CORR)
    outright = portfolio_sigma((0.5, 0.5, 0, 0), vols, PRIOR_CORR)
    assert hedged < outright
    with pytest.raises(ValueError, match="zero"):
        gross_limit_for_var(1, (0, 0, 0, 0), vols, PRIOR_CORR)
