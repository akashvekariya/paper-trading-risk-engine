"""P&L attribution: total = signal - execution cost - fees + funding (an exact identity).

Signal P&L is what the same trades would have made had each filled at its order's arrival mid;
execution cost is the difference between actual fill prices and those arrival mids. Computed on
the snapshot grid using each snapshot's ledger watermark, so the series ties to the persisted
P&L at every point.
"""

from __future__ import annotations

import numpy as np
import pandas as pd

from desk.analysis.data import MULT, SessionData


def fill_costs(data: SessionData) -> pd.DataFrame:
    fills = data.fills.merge(data.orders[["order_id", "arrival_mid"]], on="order_id", how="left")
    sign = np.where(fills["side"] == "BUY", 1.0, -1.0)
    mult = fills["symbol"].map(MULT)
    fills["exec_cost"] = sign * (fills["price"] - fills["arrival_mid"]) * fills["qty"] * mult
    fills["exec_cost"] = fills["exec_cost"].fillna(0.0)
    return fills


def _cumulative_on(seqs: pd.Series, events: pd.DataFrame, value: str) -> np.ndarray:
    """Sum of `value` over events with ledger_seq <= each snapshot watermark."""
    if events.empty:
        return np.zeros(len(seqs))
    ev = events.sort_values("ledger_seq")
    cum = ev[value].cumsum().to_numpy()
    idx = np.searchsorted(ev["ledger_seq"].to_numpy(), seqs.to_numpy(), side="right")
    return np.where(idx > 0, cum[np.maximum(idx - 1, 0)], 0.0)


def attribution_series(data: SessionData, book: str = "DESK") -> pd.DataFrame:
    snaps = (
        data.snapshots[data.snapshots["book"] == book].sort_values("sim_ts").reset_index(drop=True)
    )
    fills = fill_costs(data)
    funding = data.funding
    if book != "DESK":
        fills = fills[fills["strategy_id"] == book]
        funding = funding[funding["strategy_id"] == book]
    seqs = snaps["ledger_seq"]
    exec_cost = _cumulative_on(seqs, fills, "exec_cost")
    out = pd.DataFrame(
        {
            "sim_ts": snaps["sim_ts"],
            "total": snaps["total"],
            "execution": -exec_cost,
            "fees": -snaps["fees"],
            "funding": snaps["funding"],
        }
    )
    out["signal"] = out["total"] - out["execution"] - out["fees"] - out["funding"]
    return out


def attribution_table(data: SessionData) -> pd.DataFrame:
    books = [*sorted(b for b in data.snapshots["book"].unique() if b != "DESK"), "DESK"]
    rows = {}
    for book in books:
        series = attribution_series(data, book)
        if not series.empty:
            rows[book] = series.iloc[-1][["signal", "execution", "fees", "funding", "total"]]
    return pd.DataFrame(rows).T.astype(float).round(0)
