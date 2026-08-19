"""VaR backtest on the desk's own P&L: historical vs filtered historical simulation."""

from __future__ import annotations

from dataclasses import dataclass

import numpy as np
import pandas as pd

from desk.analysis.data import SessionData
from desk.risk.var import kupiec_pof, rolling_forecasts


@dataclass(frozen=True)
class VarBacktest:
    pnl: pd.Series  # P&L per bar
    hs: pd.Series  # HS VaR forecast (positive loss)
    fhs: pd.Series  # FHS VaR forecast
    summary: dict[str, float]


def desk_pnl_bars(data: SessionData, bar: str = "1min") -> pd.Series:
    desk = data.desk().set_index("sim_ts")["total"]
    return desk.resample(bar).last().ffill().diff().dropna()


def var_backtest(
    data: SessionData, *, window: int = 60, confidence: float = 0.99, lam: float = 0.94
) -> VarBacktest:
    pnl = desk_pnl_bars(data)
    if len(pnl) <= window + 5:
        empty = pd.Series(dtype=float)
        return VarBacktest(pnl, empty, empty, {"observations": float(len(pnl))})
    hs, fhs = rolling_forecasts(pnl.to_numpy(), window, lam, confidence)
    hs_s, fhs_s = pd.Series(hs, index=pnl.index), pd.Series(fhs, index=pnl.index)
    test = pnl.index[window:]
    summary: dict[str, float] = {"observations": float(len(test)), "confidence": confidence}
    for name, f in (("hs", hs_s), ("fhs", fhs_s)):
        exceed = int((pnl[test] < -f[test]).sum())
        _, pval = kupiec_pof(exceed, len(test), confidence)
        summary[f"{name}_exceedances"] = float(exceed)
        summary[f"{name}_kupiec_p"] = round(pval, 4)
        summary[f"{name}_mean_var"] = round(float(np.nanmean(f[test])), 0)
    return VarBacktest(pnl, hs_s, fhs_s, summary)
