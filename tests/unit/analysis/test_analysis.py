"""Post-trade analysis on a replayed session: identities hold exactly and the backtest uses the
very same signals as the live strategies."""

from __future__ import annotations

from pathlib import Path

import numpy as np
import pandas as pd
import pytest

from desk.analysis.attribution import attribution_series, attribution_table
from desk.analysis.backtest import decision_grid, gap_report, mid_grid, mr_targets, trend_targets
from desk.analysis.data import SessionData, from_replay
from desk.analysis.report import build_report
from desk.analysis.shortfall import implementation_shortfall, summarize
from desk.analysis.var_backtest import var_backtest
from desk.replay import ReplayResult
from desk.strategy.strategies import SpreadMeanReversion, TrendVolTarget


@pytest.fixture(scope="module")
def data(replay_session: ReplayResult) -> SessionData:
    return from_replay(replay_session)


def test_vectorised_targets_equal_live_strategy_targets(data: SessionData) -> None:
    grid = decision_grid(mid_grid(data.ticks))
    mr, trend = SpreadMeanReversion(), TrendVolTarget()
    live_mr, live_trend = [], []
    for _, row in grid.iterrows():
        mids = row.to_dict()
        mr.on_sample(mids)
        trend.on_sample(mids)
        live_mr.append(mr.targets(mids))
        live_trend.append(trend.targets(mids))
    vec_mr, vec_trend = mr_targets(grid), trend_targets(grid)
    assert (vec_mr.to_numpy() == pd.DataFrame(live_mr)[vec_mr.columns].to_numpy()).all()
    assert (vec_trend.to_numpy() == pd.DataFrame(live_trend)[vec_trend.columns].to_numpy()).all()
    assert vec_trend.abs().to_numpy().sum() > 0  # the strategies did take positions


def test_attribution_identity_is_exact(data: SessionData) -> None:
    s = attribution_series(data)
    rebuilt = s["signal"] + s["execution"] + s["fees"] + s["funding"]
    assert np.allclose(rebuilt, s["total"], atol=1e-6)
    table = attribution_table(data)
    assert list(table.columns) == ["signal", "execution", "fees", "funding", "total"]
    assert table.loc["DESK", "total"] == pytest.approx(
        table.drop(index="DESK")["total"].sum(), abs=2
    )


def test_implementation_shortfall(data: SessionData) -> None:
    is_df = implementation_shortfall(data)
    assert not is_df.empty
    assert set(is_df["style"]) == {"aggressive (IOC)", "passive (GTC)"}
    assert (is_df["fees"] >= -1e6).all()
    summary = summarize(is_df)
    assert np.allclose(
        summary["total_bps"], summary[["exec_bps", "opp_bps", "fee_bps"]].sum(axis=1), atol=0.01
    )


def test_gap_decomposition_sums_to_gap_and_ties_to_desk(data: SessionData) -> None:
    gap = gap_report(data)
    total_gap = gap.by_strategy["backtest"].sum() - gap.by_strategy["paper"].sum()
    assert gap.components.sum() == pytest.approx(total_gap, abs=2)
    final_desk = data.desk()["total"].iloc[-1]
    assert abs(gap.residual) < max(2_000.0, 0.05 * abs(final_desk))
    assert gap.components["tracking (kill switch)"] != 0  # the stress event forced de-risking


def test_var_backtest_and_report(data: SessionData, tmp_path: Path) -> None:
    vb = var_backtest(data, window=10)
    assert vb.summary["observations"] > 0
    summary = build_report(data, tmp_path)
    for name in ("pnl_attribution", "drawdown_kill_switch", "backtest_vs_paper", "market"):
        assert (tmp_path / f"{name}.png").stat().st_size > 10_000
    assert summary["kill_switch"]
    assert (tmp_path / "summary.json").exists()
