"""The live (incremental) signals and the vectorised backtest twins must agree exactly."""

from __future__ import annotations

import math

import numpy as np
import pandas as pd
import pytest

from desk.strategy.signals import (
    EwmaMean,
    EwmaVar,
    ewm_mean,
    ewm_var_of_increments,
    hysteresis_state,
    hysteresis_vectorised,
    mr_fraction,
    trend_fraction,
)


@pytest.fixture
def series() -> pd.Series:
    rng = np.random.default_rng(3)
    return pd.Series(np.cumsum(rng.standard_normal(400)) * 0.01 + 5.0)


def test_ewma_mean_matches_pandas(series: pd.Series) -> None:
    inc = EwmaMean(halflife=20)
    live = [inc.update(x) for x in series]
    assert np.allclose(live, ewm_mean(series, 20).to_numpy(), rtol=0, atol=1e-12)


def test_ewma_var_of_increments_matches_pandas(series: pd.Series) -> None:
    inc = EwmaVar(halflife=15)
    live = [math.nan]
    prev = None
    for x in series:
        if prev is not None:
            live.append(inc.update(x - prev))
        prev = x
    vec = ewm_var_of_increments(series, 15).to_numpy()
    assert np.allclose(live[1:], vec[1:], rtol=0, atol=1e-15)
    assert math.isnan(vec[0])


def test_hysteresis_vectorised_matches_state_machine(series: pd.Series) -> None:
    z = (series - series.rolling(30, min_periods=1).mean()) * 40
    state, live = 0, []
    for v in z:
        state = hysteresis_state(v, state, 2.0, 0.5)
        live.append(state)
    assert live == hysteresis_vectorised(z, 2.0, 0.5).astype(int).tolist()
    assert {-1, 0, 1} <= set(live)


def test_fractions() -> None:
    assert mr_fraction(-4.5, 1, 3.0) == 1.0
    assert mr_fraction(1.5, -1, 3.0) == -0.5
    assert mr_fraction(5, 0, 3.0) == 0.0
    assert trend_fraction(0.02, 0.0, 0.001, 100, 1.0) == 1.0
    assert trend_fraction(-0.005, 0.0, 0.001, 100, 1.0) == pytest.approx(-0.5)
    assert trend_fraction(1, 0, 0.0, 100, 1.0) == 0.0
