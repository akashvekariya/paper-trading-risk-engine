"""Static figures (matplotlib) and a JSON summary of a session's post-trade analysis."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import matplotlib
import matplotlib.dates as mdates
import matplotlib.ticker as mticker

matplotlib.use("Agg")
import matplotlib.pyplot as plt
import numpy as np
import pandas as pd
from matplotlib.axes import Axes

from desk.analysis.attribution import attribution_series, attribution_table
from desk.analysis.backtest import GapReport, gap_report, mid_grid
from desk.analysis.data import SessionData
from desk.analysis.shortfall import implementation_shortfall, summarize
from desk.analysis.var_backtest import var_backtest

# Validated categorical order (blue, orange, aqua, yellow, magenta, green, violet, red).
SERIES = ["#257de0", "#f47230", "#00b894", "#f2a600", "#ee7fac", "#008a17", "#6a4ce2", "#ec4647"]
TEXT, TEXT_2, GRID, STRESS, CRITICAL = "#191919", "#666666", "#e6e6e6", "#d9d9d9", "#dc3c3d"
DRAWDOWN_LIMIT = 100_000
_HHMM = mdates.DateFormatter("%H:%M")  # type: ignore[no-untyped-call]

plt.rcParams.update(
    {
        "figure.facecolor": "white",
        "axes.facecolor": "white",
        "axes.edgecolor": GRID,
        "axes.labelcolor": TEXT_2,
        "axes.titlecolor": TEXT,
        "axes.titlesize": 11,
        "axes.titleweight": "bold",
        "axes.grid": True,
        "grid.color": GRID,
        "grid.linewidth": 0.8,
        "xtick.color": TEXT_2,
        "ytick.color": TEXT_2,
        "legend.frameon": False,
        "legend.labelcolor": TEXT,
        "font.size": 9,
        "lines.linewidth": 2,
        "axes.spines.top": False,
        "axes.spines.right": False,
    }
)


def _bands(ax: Axes, data: SessionData, *, label: bool = True) -> None:
    window = data.stress_window()
    if window is not None:
        ax.axvspan(
            window[0],
            window[1],
            color=STRESS,
            alpha=0.6,
            lw=0,
            label="stress event" if label else None,
        )
    ks = data.kill_switch.sort_values("sim_ts")
    halted = None
    for _, ev in ks.iterrows():
        if ev["to_status"] != "ARMED" and halted is None:
            halted = ev["sim_ts"]
        elif ev["to_status"] == "ARMED" and halted is not None:
            ax.axvspan(
                halted,
                ev["sim_ts"],
                facecolor="none",
                edgecolor=CRITICAL,
                hatch="///",
                lw=0,
                alpha=0.5,
                label="kill switch: reduce-only" if label else None,
            )
            label, halted = False, None
    if halted is not None:
        ax.axvspan(
            halted,
            pd.Timestamp(data.end),
            facecolor="none",
            edgecolor=CRITICAL,
            hatch="///",
            lw=0,
            alpha=0.5,
            label="kill switch: reduce-only" if label else None,
        )


def _usd(ax: Axes) -> None:
    ax.yaxis.set_major_formatter(mticker.FuncFormatter(lambda v, _: f"{v / 1000:,.0f}k"))
    ax.xaxis.set_major_formatter(_HHMM)


def fig_attribution(data: SessionData, out: Path) -> None:
    s = attribution_series(data).set_index("sim_ts")
    fig, (top, bot) = plt.subplots(2, 1, figsize=(9, 5.6), sharex=True, height_ratios=[3, 2])
    _bands(top, data)
    top.plot(s.index, s["total"], color=SERIES[0], lw=2.4, label="total")
    top.plot(s.index, s["signal"], color=SERIES[1], lw=1.6, label="signal (trades at arrival mid)")
    top.axhline(0, color=TEXT_2, lw=0.8)
    top.set_title("Desk P&L attribution: total = signal - execution cost - fees + funding")
    top.legend(ncol=2, loc="upper right", fontsize=8)
    _bands(bot, data, label=False)
    for i, col in enumerate(["execution", "fees", "funding"]):
        bot.plot(s.index, s[col], color=SERIES[i + 2], lw=1.6, label=col)
    bot.axhline(0, color=TEXT_2, lw=0.8)
    bot.set_title("Cost components (own scale)", fontsize=9)
    bot.legend(ncol=3, loc="lower left", fontsize=8)
    for ax in (top, bot):
        _usd(ax)
    fig.tight_layout()
    fig.savefig(out / "pnl_attribution.png", dpi=150)
    plt.close(fig)


def fig_drawdown(data: SessionData, out: Path) -> None:
    desk = data.desk().set_index("sim_ts")
    fig, (top, bot) = plt.subplots(2, 1, figsize=(9, 5.2), sharex=True, height_ratios=[3, 2])
    _bands(top, data)
    top.plot(desk.index, desk["total"], color=SERIES[0], label="desk P&L")
    top.set_title("Desk P&L and intraday drawdown vs the kill-switch limit")
    top.legend(loc="upper right", fontsize=8)
    _bands(bot, data, label=False)
    bot.plot(desk.index, desk["drawdown"], color=SERIES[1], label="drawdown from peak")
    bot.axhline(DRAWDOWN_LIMIT, color=CRITICAL, lw=1.2, ls="--", label="limit 100k")
    bot.axhline(0.75 * DRAWDOWN_LIMIT, color=TEXT_2, lw=1, ls=":", label="alert 75k")
    bot.legend(loc="center right", fontsize=8)
    for ax in (top, bot):
        _usd(ax)
    fig.tight_layout()
    fig.savefig(out / "drawdown_kill_switch.png", dpi=150)
    plt.close(fig)


def fig_gap(gap: GapReport, data: SessionData, out: Path) -> None:
    fig, (left, right) = plt.subplots(1, 2, figsize=(11, 4.2), width_ratios=[3, 2])
    curves = gap.curves.iloc[::10]
    _bands(left, data)
    left.plot(
        curves.index,
        curves["backtest"],
        color=SERIES[0],
        label="backtest (mid, instant, no limits)",
    )
    left.plot(curves.index, curves["paper"], color=SERIES[1], label="paper desk (actual)")
    left.set_title("Backtest vs paper: same signals, same ticks")
    left.legend(loc="lower right", fontsize=8)
    _usd(left)
    comps = gap.components.sort_values()
    right.barh(
        comps.index, comps.to_numpy(), color=SERIES[0], height=0.6, edgecolor="white", linewidth=2
    )
    for y, v in enumerate(comps.to_numpy()):
        right.text(
            max(v, 0), y, f" {v / 1000:,.1f}k", va="center", ha="left", color=TEXT, fontsize=8
        )
    right.axvline(0, color=TEXT_2, lw=0.8)
    right.set_title(f"Gap decomposition (backtest - paper = {comps.sum() / 1000:,.1f}k)")
    right.xaxis.set_major_formatter(mticker.FuncFormatter(lambda v, _: f"{v / 1000:,.0f}k"))
    right.grid(axis="y", visible=False)
    fig.tight_layout()
    fig.savefig(out / "backtest_vs_paper.png", dpi=150)
    plt.close(fig)


def fig_shortfall(summary: pd.DataFrame, out: Path) -> None:
    if summary.empty:
        return
    labels = [f"{s}\n{st}" for s, st in summary.index]
    fig, ax = plt.subplots(figsize=(8, 3.6))
    left = pd.Series(0.0, index=summary.index)
    for i, (col, name) in enumerate(
        [("exec_bps", "execution"), ("opp_bps", "opportunity"), ("fee_bps", "fees")]
    ):
        vals = summary[col]
        ax.barh(
            labels,
            vals,
            left=left.where(vals >= 0, 0) if i else 0,
            color=SERIES[i],
            height=0.55,
            edgecolor="white",
            linewidth=2,
            label=name,
        )
        left = left + vals.clip(lower=0)
    for y, total in enumerate(summary["total_bps"]):
        ax.text(
            max(left.iloc[y], 0), y, f"  total {total:.1f} bps", va="center", color=TEXT, fontsize=8
        )
    ax.axvline(0, color=TEXT_2, lw=0.8)
    ax.set_xlabel("bps of arrival notional (positive = cost)")
    ax.set_title("Implementation shortfall vs arrival mid, by strategy and order style")
    ax.legend(loc="lower right", fontsize=8)
    ax.grid(axis="y", visible=False)
    fig.tight_layout()
    fig.savefig(out / "implementation_shortfall.png", dpi=150)
    plt.close(fig)


def fig_var(data: SessionData, out: Path) -> dict[str, float]:
    vb = var_backtest(data)
    if vb.hs.empty:
        return vb.summary
    fig, ax = plt.subplots(figsize=(9, 3.8))
    _bands(ax, data)
    ax.bar(vb.pnl.index, vb.pnl.to_numpy(), width=0.0006, color=TEXT_2, label="desk P&L per minute")
    ax.plot(vb.hs.index, -vb.hs, color=SERIES[0], lw=1.6, label="-VaR 99% historical (60 min)")
    ax.plot(vb.fhs.index, -vb.fhs, color=SERIES[1], lw=1.6, label="-VaR 99% filtered historical")
    breach = vb.pnl[vb.pnl < -vb.fhs]
    ax.scatter(
        breach.index, breach.to_numpy(), s=28, color=CRITICAL, zorder=5, label="FHS exceedance"
    )
    # The stress minutes are an order of magnitude larger than everything else: keep the
    # axis on the ordinary minutes and say what is off the chart.
    lo = 2.5 * float(np.nanpercentile(np.concatenate([-vb.hs.dropna(), -vb.fhs.dropna()]), 10))
    hi = -0.6 * lo
    off = vb.pnl[vb.pnl < lo]
    ax.set_ylim(lo, hi)
    for ts, v in off.items():
        arrow = {"arrowstyle": "->", "color": TEXT_2}
        ax.annotate(
            f"{v / 1000:,.0f}k", (ts, lo), xytext=(4, 8), textcoords="offset points",
            color=TEXT, fontsize=8, arrowprops=arrow,
        )  # fmt: skip
    ax.set_title("VaR backtest on the desk's one-minute P&L (stress minutes off scale)")
    _usd(ax)
    ax.legend(ncol=2, loc="upper right", fontsize=8)
    fig.tight_layout()
    fig.savefig(out / "var_backtest.png", dpi=150)
    plt.close(fig)
    return vb.summary


def fig_market(data: SessionData, out: Path) -> None:
    mids = mid_grid(data.ticks).iloc[::10]
    fig, (top, bot) = plt.subplots(2, 1, figsize=(9, 5), sharex=True, height_ratios=[3, 2])
    _bands(top, data)
    for i, sym in enumerate(mids.columns):
        top.plot(
            mids.index, mids[sym] / mids[sym].iloc[0] * 100, color=SERIES[i], lw=1.4, label=sym
        )
    top.set_title("Synthetic market (indexed to 100) and the FUTB-FUTA basis")
    top.legend(ncol=3, loc="center right", bbox_to_anchor=(1.0, 0.36), fontsize=8)
    basis = (np.log(mids["FUTB"]) - np.log(mids["FUTA"])) * 1e4
    _bands(bot, data, label=False)
    bot.plot(
        mids.index,
        basis - basis.iloc[0],
        color=SERIES[0],
        lw=1.4,
        label="log basis (bps, from start)",
    )
    bot.legend(loc="lower right", fontsize=8)
    bot.xaxis.set_major_formatter(_HHMM)
    fig.tight_layout()
    fig.savefig(out / "market.png", dpi=150)
    plt.close(fig)


def build_report(data: SessionData, out: Path | None = None) -> dict[str, Any]:
    attribution = attribution_table(data)
    is_df = implementation_shortfall(data)
    is_summary = summarize(is_df)
    gap = gap_report(data)
    summary: dict[str, Any] = {
        "session": {
            "start": str(data.start),
            "end": str(data.end),
            "stress": [str(x) for x in (data.stress_window() or [])],
        },
        "counts": {
            "orders": len(data.orders),
            "fills": len(data.fills),
            "funding_payments": len(data.funding),
            "risk_rejects": int((data.orders["status"] == "REJECTED").sum()),
            "reject_reasons": data.orders["reject_reason"].value_counts().to_dict(),
        },
        "attribution": attribution.to_dict(orient="index"),
        "implementation_shortfall_bps": {
            f"{k[0]} | {k[1]}": v for k, v in is_summary.to_dict(orient="index").items()
        },
        "backtest_vs_paper": {k: round(float(v), 0) for k, v in gap.components.items()}
        | {
            "backtest": float(gap.by_strategy["backtest"].sum()),
            "paper": float(gap.by_strategy["paper"].sum()),
            "residual_vs_desk_pnl": round(gap.residual, 2),
        },
        "kill_switch": [
            {
                "sim_ts": str(r.sim_ts),
                "to": r.to_status,
                "trigger": r.trigger,
                "drawdown": round(r.drawdown),
            }
            for r in data.kill_switch.sort_values("sim_ts").itertuples()
        ],
    }
    if out is not None:
        out.mkdir(parents=True, exist_ok=True)
        fig_attribution(data, out)
        fig_drawdown(data, out)
        fig_gap(gap, data, out)
        fig_shortfall(is_summary, out)
        summary["var_backtest"] = fig_var(data, out)
        fig_market(data, out)
        (out / "summary.json").write_text(json.dumps(summary, indent=2, default=str) + "\n")
    else:
        summary["var_backtest"] = var_backtest(data).summary
    return summary
