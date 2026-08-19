"""Implementation shortfall per order against the arrival price (the mid when the gateway
accepted the order), split Perold-style into execution cost, opportunity cost and fees.

Signs: positive = cost. Execution cost = side * (avg fill - arrival) * filled * multiplier.
Opportunity cost = side * (mid when the order ended - arrival) * unfilled * multiplier: what the
part we did not get would have cost had we chased it.
"""

from __future__ import annotations

import numpy as np
import pandas as pd

from desk.analysis.data import MULT, SessionData


def _end_mids(orders: pd.DataFrame, ticks: pd.DataFrame) -> pd.Series:
    out = pd.Series(np.nan, index=orders.index)
    for sym, group in orders.groupby("symbol"):
        tk = ticks[ticks["symbol"] == sym][["sim_ts", "mid"]].sort_values("sim_ts")
        left = group[["updated_ts"]].reset_index().sort_values("updated_ts")
        merged = pd.merge_asof(
            left, tk, left_on="updated_ts", right_on="sim_ts", direction="backward"
        )
        out.loc[merged["index"].to_numpy()] = merged["mid"].to_numpy()
    return out


def implementation_shortfall(data: SessionData) -> pd.DataFrame:
    """One row per order that reached the venue (risk rejects excluded)."""
    orders = data.orders[
        (data.orders["status"] != "REJECTED") & data.orders["arrival_mid"].notna()
    ].copy()
    if orders.empty:
        return orders
    fees = data.fills.groupby("order_id")["fee"].sum()
    orders["fees"] = orders["order_id"].map(fees).fillna(0.0)
    orders["sign"] = np.where(orders["side"] == "BUY", 1.0, -1.0)
    orders["mult"] = orders["symbol"].map(MULT)
    orders["end_mid"] = _end_mids(orders, data.ticks)
    filled = orders["filled_qty"].astype(float)
    unfilled = orders["qty"].astype(float) - filled
    avg = orders["avg_fill_price"].fillna(orders["arrival_mid"])
    orders["exec_cost"] = orders["sign"] * (avg - orders["arrival_mid"]) * filled * orders["mult"]
    orders["opp_cost"] = (
        orders["sign"] * (orders["end_mid"] - orders["arrival_mid"]) * unfilled * orders["mult"]
    )
    orders["opp_cost"] = orders["opp_cost"].fillna(0.0)
    orders["notional"] = orders["qty"] * orders["arrival_mid"] * orders["mult"]
    orders["is_total"] = orders["exec_cost"] + orders["opp_cost"] + orders["fees"]
    orders["is_bps"] = orders["is_total"] / orders["notional"] * 1e4
    orders["style"] = np.where(orders["tif"] == "IOC", "aggressive (IOC)", "passive (GTC)")
    window = data.stress_window()
    orders["stress"] = orders["created_ts"].between(window[0], window[1]) if window else False
    return orders


def summarize(is_df: pd.DataFrame) -> pd.DataFrame:
    """Notional-weighted shortfall in bps by strategy and order style."""
    if is_df.empty:
        return pd.DataFrame()
    g = is_df.groupby(["strategy_id", "style"])
    out = pd.DataFrame(
        {
            "orders": g.size(),
            "fill_rate": g["filled_qty"].sum() / g["qty"].sum(),
            "notional": g["notional"].sum(),
            "exec_bps": g["exec_cost"].sum() / g["notional"].sum() * 1e4,
            "opp_bps": g["opp_cost"].sum() / g["notional"].sum() * 1e4,
            "fee_bps": g["fees"].sum() / g["notional"].sum() * 1e4,
        }
    )
    out["total_bps"] = out["exec_bps"] + out["opp_bps"] + out["fee_bps"]
    return out.round(3)
