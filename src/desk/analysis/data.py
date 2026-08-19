"""Session data as pandas DataFrames, loaded from Postgres or from an in-process replay.

Both sources produce the same columns, so every analysis runs unchanged on the real stack's
database and on a replay (which is how the analysis is unit-tested).
"""

from __future__ import annotations

from dataclasses import asdict, dataclass
from datetime import datetime
from typing import TYPE_CHECKING, Any

import pandas as pd
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncEngine

from desk.domain.instruments import INSTRUMENTS
from desk.persistence import tables as t

if TYPE_CHECKING:
    from desk.replay import ReplayResult

MULT = {s: float(i.multiplier) for s, i in INSTRUMENTS.items()}


@dataclass(frozen=True)
class SessionData:
    ticks: pd.DataFrame  # sim_ts, symbol, bid, ask, mid, regime, stress_event, funding_rate
    orders: pd.DataFrame
    fills: pd.DataFrame
    funding: pd.DataFrame
    snapshots: pd.DataFrame  # pnl snapshots, all books
    kill_switch: pd.DataFrame

    @property
    def start(self) -> datetime:
        ts: datetime = pd.Timestamp(self.ticks["sim_ts"].min()).to_pydatetime()
        return ts

    @property
    def end(self) -> datetime:
        ts: datetime = pd.Timestamp(self.ticks["sim_ts"].max()).to_pydatetime()
        return ts

    def stress_window(self) -> tuple[pd.Timestamp, pd.Timestamp] | None:
        stressed = self.ticks.loc[self.ticks["stress_event"], "sim_ts"]
        if stressed.empty:
            return None
        return stressed.min(), stressed.max()

    def desk(self) -> pd.DataFrame:
        return self.snapshots[self.snapshots["book"] == "DESK"].sort_values("sim_ts")


_FLOAT_COLS = {
    "ticks": ["bid", "ask", "funding_rate"],
    "orders": ["limit_price", "avg_fill_price", "arrival_mid"],
    "fills": ["price", "fee"],
    "funding": ["mark_price", "rate", "amount"],
    "snapshots": [
        "realized",
        "unrealized",
        "fees",
        "funding",
        "total",
        "equity",
        "peak_equity",
        "drawdown",
        "gross_notional",
        "net_notional",
        "var_99",
    ],
    "kill_switch": ["equity", "peak_equity", "drawdown"],
}


def _frame(rows: list[dict[str, Any]], kind: str, columns: list[str]) -> pd.DataFrame:
    df = pd.DataFrame(rows, columns=columns)
    for col in _FLOAT_COLS[kind]:
        if col in df:
            df[col] = pd.to_numeric(df[col], errors="coerce").astype(float)
    for col in df.columns:
        if col.endswith("_ts"):
            df[col] = pd.to_datetime(df[col], utc=True)
    return df


def _finish(frames: dict[str, pd.DataFrame]) -> SessionData:
    ticks = frames["ticks"].sort_values(["sim_ts", "symbol"]).reset_index(drop=True)
    ticks["mid"] = (ticks["bid"] + ticks["ask"]) / 2
    fills = frames["fills"].sort_values("ledger_seq").reset_index(drop=True)
    return SessionData(
        ticks,
        frames["orders"],
        fills,
        frames["funding"],
        frames["snapshots"],
        frames["kill_switch"],
    )


TICK_COLS = ["sim_ts", "symbol", "bid", "ask", "regime", "stress_event", "funding_rate"]
ORDER_COLS = [
    "order_id",
    "strategy_id",
    "symbol",
    "side",
    "qty",
    "order_type",
    "tif",
    "limit_price",
    "status",
    "filled_qty",
    "avg_fill_price",
    "arrival_mid",
    "reject_reason",
    "created_ts",
    "updated_ts",
]
FILL_COLS = [
    "ledger_seq",
    "exec_id",
    "order_id",
    "strategy_id",
    "symbol",
    "side",
    "qty",
    "price",
    "fee",
    "liquidity",
    "sim_ts",
]
FUNDING_COLS = [
    "ledger_seq",
    "strategy_id",
    "symbol",
    "position_qty",
    "mark_price",
    "rate",
    "amount",
    "settlement_ts",
]
SNAP_COLS = [
    "sim_ts",
    "book",
    "realized",
    "unrealized",
    "fees",
    "funding",
    "total",
    "equity",
    "peak_equity",
    "drawdown",
    "gross_notional",
    "net_notional",
    "var_99",
    "ledger_seq",
    "kill_switch",
]
KS_COLS = ["sim_ts", "from_status", "to_status", "trigger", "equity", "peak_equity", "drawdown"]


async def load_postgres(engine: AsyncEngine) -> SessionData:
    async def rows(query: Any) -> list[dict[str, Any]]:
        async with engine.connect() as conn:
            return [dict(r) for r in (await conn.execute(query)).mappings()]

    o = t.orders.c
    orders = await rows(
        select(
            *(getattr(o, c) for c in ORDER_COLS if not c.endswith("_ts")),
            o.sim_created_ts.label("created_ts"),
            o.sim_updated_ts.label("updated_ts"),
        )
    )
    frames = {
        "ticks": _frame(await rows(select(*(t.ticks.c[c] for c in TICK_COLS))), "ticks", TICK_COLS),
        "orders": _frame(orders, "orders", ORDER_COLS),
        "fills": _frame(await rows(select(*(t.fills.c[c] for c in FILL_COLS))), "fills", FILL_COLS),
        "funding": _frame(
            await rows(select(*(t.funding_payments.c[c] for c in FUNDING_COLS))),
            "funding",
            FUNDING_COLS,
        ),
        "snapshots": _frame(
            await rows(select(*(t.pnl_snapshots.c[c] for c in SNAP_COLS))), "snapshots", SNAP_COLS
        ),
        "kill_switch": _frame(
            await rows(select(*(t.kill_switch_events.c[c] for c in KS_COLS))),
            "kill_switch",
            KS_COLS,
        ),
    }
    return _finish(frames)


def from_replay(result: ReplayResult) -> SessionData:
    repo = result.repo
    ticks = [
        {
            "sim_ts": q.ts,
            "symbol": q.symbol,
            "bid": q.bid,
            "ask": q.ask,
            "regime": q.regime.value,
            "stress_event": q.stress_event,
            "funding_rate": q.funding_rate,
        }
        for q in result.ticks
    ]
    orders = [
        {
            **o.model_dump(),
            "side": o.side.value,
            "status": o.status.value,
            "reject_reason": o.reject_reason.value if o.reject_reason else None,
        }
        for o in repo.orders.values()
    ]
    fills = [
        {"ledger_seq": s, **f.model_dump(), "sim_ts": f.ts, "side": f.side.value}
        for s, f in repo.fills.items()
    ]
    funding = [{"ledger_seq": s, **p.model_dump()} for s, p in repo.funding.items()]
    snaps = [
        {"sim_ts": snap.sim_ts, "ledger_seq": snap.ledger_seq, **asdict(b)}
        for snap in repo.snapshots
        for b in snap.books
    ]
    for row in snaps:
        row["kill_switch"] = row["kill_switch"].value if row.get("kill_switch") else None
    ks = [{"sim_ts": tr.ts, **tr.model_dump(exclude={"ts"})} for tr, _ in repo.kill_switch]
    for row in ks:
        row["from_status"], row["to_status"] = str(row["from_status"]), str(row["to_status"])
    frames = {
        "ticks": _frame(ticks, "ticks", TICK_COLS),
        "orders": _frame(orders, "orders", ORDER_COLS),
        "fills": _frame(fills, "fills", FILL_COLS),
        "funding": _frame(funding, "funding", FUNDING_COLS),
        "snapshots": _frame(snaps, "snapshots", SNAP_COLS),
        "kill_switch": _frame(ks, "kill_switch", KS_COLS),
    }
    return _finish(frames)
