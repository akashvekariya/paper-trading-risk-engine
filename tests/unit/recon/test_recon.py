"""Reconciliation: clean on a real (replayed) session, and every kind of break is caught."""

from __future__ import annotations

from decimal import Decimal

from desk.domain.models import Position
from desk.recon.core import SnapshotView, run_recon
from desk.replay import ReplayResult


def _inputs(session: ReplayResult) -> dict:
    repo = session.repo
    snap = repo.snapshots[-1]
    view = SnapshotView(
        ledger_seq=snap.ledger_seq,
        totals={b.book: b.total for b in snap.books},
        marks={p.symbol: p.mark for p in snap.positions if p.mark is not None},
    )
    return {
        "fills": sorted(repo.fills.items()),
        "funding": sorted(repo.funding.items()),
        "positions": dict(repo.positions),
        "orders": list(repo.orders.values()),
        "snapshot": view,
    }


def test_replayed_session_reconciles_clean(replay_session: ReplayResult) -> None:
    result = run_recon(**_inputs(replay_session))
    assert result.clean, result.breaks
    assert result.summary["fills"] == len(replay_session.repo.fills)


def test_tampered_position_is_a_break(replay_session: ReplayResult) -> None:
    data = _inputs(replay_session)
    key = next(iter(data["positions"]))
    pos: Position = data["positions"][key]
    data["positions"][key] = pos.model_copy(update={"qty": pos.qty + 1})
    result = run_recon(**data)
    assert [(b.kind, b.field) for b in result.breaks] == [("POSITION", "qty")]


def test_missing_fill_breaks_positions_orders_and_pnl(replay_session: ReplayResult) -> None:
    data = _inputs(replay_session)
    data["fills"] = data["fills"][1:]  # drop the first fill from the ledger
    kinds = {b.kind for b in run_recon(**data).breaks}
    assert {"POSITION", "ORDER", "PNL"} <= kinds


def test_snapshot_total_mismatch_is_a_pnl_break(replay_session: ReplayResult) -> None:
    data = _inputs(replay_session)
    snap: SnapshotView = data["snapshot"]
    totals = dict(snap.totals)
    totals["DESK"] += Decimal("5")
    data["snapshot"] = SnapshotView(snap.ledger_seq, totals, snap.marks)
    breaks = run_recon(**data).breaks
    assert [(b.kind, b.strategy_id) for b in breaks] == [("PNL", "DESK")]


def test_venue_position_mismatch(replay_session: ReplayResult) -> None:
    data = _inputs(replay_session)
    venue = {k: p.qty for k, p in data["positions"].items() if p.qty}
    assert run_recon(**data, venue_positions=venue).clean
    key = next(iter(venue))
    venue[key] += 3
    breaks = run_recon(**data, venue_positions=venue).breaks
    assert [(b.kind, b.expected, b.actual) for b in breaks] == [
        ("VENUE", str(venue[key]), str(venue[key] - 3))
    ]
