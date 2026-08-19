"""Vectorised backtest of the live strategies on the recorded ticks, and the backtest-vs-paper
reconciliation.

Backtest assumptions: trade to target at the decision instant at mid, no fees, no latency, no
limits, no kill switch. The paper result is what the desk actually did. The gap is decomposed
exactly, on the one-second tick grid, into:

* tracking, normal: P&L of (backtest position - paper position) outside kill-switch periods:
  latency, unfilled passive orders, the no-trade band, order clipping, rounding, risk rejects;
* tracking, risk intervention: the same while the kill switch held the desk reduce-only;
* execution: fills versus the mid at the fill instant (spread and depth);
* fees;
* funding (the backtest ignores it).
"""

from __future__ import annotations

import math
from dataclasses import dataclass

import numpy as np
import pandas as pd

from desk.analysis.data import MULT, SessionData
from desk.domain.vol import lambda_from_halflife
from desk.strategy.signals import ewm_mean, ewm_var_of_increments, hysteresis_vectorised
from desk.strategy.strategies import MRParams, TrendParams

DECISION_S = 10


def mid_grid(ticks: pd.DataFrame) -> pd.DataFrame:
    """Mid per symbol on the full one-second grid (forward-filled)."""
    return ticks.pivot_table(index="sim_ts", columns="symbol", values="mid").sort_index().ffill()


def decision_grid(mids: pd.DataFrame, interval_s: int = DECISION_S) -> pd.DataFrame:
    """Rows on the strategies' decision grid: epoch seconds divisible by the interval."""
    epoch = pd.Timestamp("1970-01-01", tz="UTC")
    secs = np.asarray((mids.index - epoch) // pd.Timedelta(seconds=1), dtype=np.int64)
    return mids[secs % interval_s == 0].dropna()


def _contracts(notional: pd.Series, symbol: str, mid: pd.Series) -> pd.Series:
    return np.round(notional / (mid * MULT[symbol])).astype(int)


def mr_targets(mids: pd.DataFrame, p: MRParams | None = None) -> pd.DataFrame:
    p = p or MRParams()
    s = np.log(mids[p.leg_b]) - np.log(mids[p.leg_a])
    m = ewm_mean(s, p.mean_halflife)
    dev = s - m
    alpha = 1 - lambda_from_halflife(p.dev_halflife)
    var = (dev**2).ewm(alpha=alpha, adjust=False).mean()
    z = (dev / np.sqrt(var)).where(var > 0, 0.0)
    state = hysteresis_vectorised(z, p.entry, p.exit)
    frac = state * np.minimum(1.0, z.abs() / p.full)
    sigma = np.sqrt(ewm_var_of_increments(s, p.vol_halflife))
    n = pd.Series(np.arange(1, len(s) + 1), index=s.index)
    live = (n >= p.min_obs) & sigma.notna() & (sigma > 0)
    notional = (frac * p.target_vol / (sigma * math.sqrt(p.samples_per_day))).where(live, 0.0)
    return pd.DataFrame(
        {
            p.leg_a: _contracts(-notional, p.leg_a, mids[p.leg_a]),
            p.leg_b: _contracts(notional, p.leg_b, mids[p.leg_b]),
        }
    )


def trend_targets(mids: pd.DataFrame, p: TrendParams | None = None) -> pd.DataFrame:
    p = p or TrendParams()
    out = {}
    n = pd.Series(np.arange(1, len(mids) + 1), index=mids.index)
    for sym in p.symbols:
        x = np.log(mids[sym])
        fast, slow = ewm_mean(x, p.fast_halflife), ewm_mean(x, p.slow_halflife)
        sigma = np.sqrt(ewm_var_of_increments(x, p.vol_halflife))
        live = (n >= p.min_obs) & sigma.notna() & (sigma > 0)
        frac = ((fast - slow) / (sigma * math.sqrt(p.slow_halflife)) / p.scale).clip(-1, 1)
        notional = (frac * p.target_vol / (sigma * math.sqrt(p.samples_per_day))).where(live, 0.0)
        out[sym] = _contracts(notional.fillna(0.0), sym, mids[sym])
    return pd.DataFrame(out)


def backtest_targets(mids_1s: pd.DataFrame) -> dict[str, pd.DataFrame]:
    grid = decision_grid(mids_1s)
    return {"mr_spread": mr_targets(grid), "trend_vt": trend_targets(grid)}


def _held_positions(targets: pd.DataFrame, index: pd.Index) -> pd.DataFrame:
    return targets.reindex(index).ffill().fillna(0)


def paper_positions(
    fills: pd.DataFrame, strategy: str, index: pd.Index, symbols: list[str]
) -> pd.DataFrame:
    f = fills[fills["strategy_id"] == strategy]
    signed = np.where(f["side"] == "BUY", 1, -1) * f["qty"]
    flows = pd.DataFrame({"sim_ts": f["sim_ts"], "symbol": f["symbol"], "q": signed})
    pivot = flows.pivot_table(index="sim_ts", columns="symbol", values="q", aggfunc="sum")
    pivot = pivot.reindex(columns=symbols).fillna(0)
    return pivot.reindex(index, fill_value=0).fillna(0).cumsum()


def _ks_mask(data: SessionData, index: pd.Index) -> pd.Series:
    mask = pd.Series(False, index=index)
    ks = data.kill_switch.sort_values("sim_ts")
    halted_since = None
    for _, ev in ks.iterrows():
        if ev["to_status"] != "ARMED" and halted_since is None:
            halted_since = ev["sim_ts"]
        elif ev["to_status"] == "ARMED" and halted_since is not None:
            mask[(index >= halted_since) & (index < ev["sim_ts"])] = True
            halted_since = None
    if halted_since is not None:
        mask[index >= halted_since] = True
    return mask


@dataclass(frozen=True)
class GapReport:
    curves: pd.DataFrame  # cumulative backtest and paper P&L on the 1 s grid
    components: pd.Series  # backtest - paper, by cause (sums to the gap)
    by_strategy: pd.DataFrame
    residual: float  # paper total here vs the desk's own P&L (should be ~0)


def gap_report(data: SessionData) -> GapReport:
    mids = mid_grid(data.ticks)
    dm = (mids.shift(-1) - mids).fillna(0.0)
    targets = backtest_targets(mids)
    halted = _ks_mask(data, mids.index)
    fills = data.fills.copy()
    mid_at_fill = [
        mids.at[ts, sym] for ts, sym in zip(fills["sim_ts"], fills["symbol"], strict=True)
    ]
    sign = np.where(fills["side"] == "BUY", 1.0, -1.0)
    fills["exec_vs_mid"] = (
        sign * (fills["price"] - np.array(mid_at_fill)) * fills["qty"] * fills["symbol"].map(MULT)
    )
    rows: dict[str, dict[str, float]] = {}
    bt_curve = np.zeros(len(mids.index))
    paper_curve = np.zeros(len(mids.index))
    for strat, tgt in targets.items():
        syms = list(tgt.columns)
        mult = np.array([MULT[s] for s in syms])
        bt = _held_positions(tgt, mids.index)[syms]
        pp = paper_positions(fills, strat, mids.index, syms)
        bt_pnl = (bt.to_numpy() * dm[syms].to_numpy() * mult).sum(axis=1)
        pp_pnl = (pp.to_numpy() * dm[syms].to_numpy() * mult).sum(axis=1)
        diff = bt_pnl - pp_pnl
        f = fills[fills["strategy_id"] == strat]
        fund = data.funding.loc[data.funding["strategy_id"] == strat, "amount"].sum()
        rows[strat] = {
            "backtest": bt_pnl.sum(),
            "paper": pp_pnl.sum() - f["exec_vs_mid"].sum() - f["fee"].sum() + fund,
            "tracking (normal)": diff[~halted.to_numpy()].sum(),
            "tracking (kill switch)": diff[halted.to_numpy()].sum(),
            "execution vs mid": f["exec_vs_mid"].sum(),
            "fees": f["fee"].sum(),
            "funding (not in backtest)": -fund,
        }
        bt_curve = bt_curve + np.cumsum(bt_pnl)
        paper_curve = paper_curve + np.cumsum(pp_pnl)
    by = pd.DataFrame(rows).T
    by["gap"] = by["backtest"] - by["paper"]
    comps = by.drop(columns=["backtest", "paper", "gap"]).sum()
    curves = _curves(mids.index, bt_curve, paper_curve, fills, data)
    desk_final = float(data.desk()["total"].iloc[-1]) if not data.desk().empty else float("nan")
    return GapReport(curves, comps, by.round(0), float(by["paper"].sum()) - desk_final)


def _curves(
    index: pd.Index, bt: np.ndarray, paper_mid: np.ndarray, fills: pd.DataFrame, data: SessionData
) -> pd.DataFrame:
    costs = (
        (fills.set_index("sim_ts")["exec_vs_mid"] + fills.set_index("sim_ts")["fee"])
        .groupby(level=0)
        .sum()
    )
    cost_curve = costs.reindex(index, fill_value=0.0).cumsum().to_numpy()
    fund = data.funding.groupby("settlement_ts")["amount"].sum()
    fund_curve = fund.reindex(index, fill_value=0.0).cumsum().to_numpy() if not fund.empty else 0.0
    return pd.DataFrame({"backtest": bt, "paper": paper_mid - cost_curve + fund_curve}, index=index)
