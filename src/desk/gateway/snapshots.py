"""Builds P&L / exposure snapshots from positions and marks (pure)."""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Iterable, Mapping
from dataclasses import replace
from datetime import datetime
from decimal import Decimal

from desk.domain.instruments import get_instrument
from desk.domain.models import Position
from desk.domain.positions import book_pnl
from desk.domain.risk.exposure import Covariance, parametric_var
from desk.domain.risk.kill_switch import KillSwitchState
from desk.domain.risk.limits import RiskLimits
from desk.gateway.records import BookSnapshot, PositionSnapshot, Snapshot

DESK = "DESK"


def _exposures(positions: Iterable[Position], marks: Mapping[str, Decimal]) -> dict[str, Decimal]:
    out: dict[str, Decimal] = defaultdict(Decimal)
    for pos in positions:
        mark = marks.get(pos.symbol)
        if mark is not None and pos.qty:
            out[pos.symbol] += pos.qty * mark * get_instrument(pos.symbol).multiplier
    return dict(out)


def _book(
    name: str,
    positions: list[Position],
    marks: Mapping[str, Decimal],
    cov: Covariance,
    caps: tuple[Decimal, Decimal, Decimal],
    confidence: float,
) -> BookSnapshot:
    pnl = book_pnl(positions, marks)
    exp = _exposures(positions, marks)
    gross = sum((abs(v) for v in exp.values()), Decimal(0))
    net = sum(exp.values(), Decimal(0))
    var = Decimal(
        str(round(parametric_var({k: float(v) for k, v in exp.items()}, cov, confidence), 2))
    )
    return BookSnapshot(
        book=name,
        realized=pnl.realized,
        unrealized=pnl.unrealized,
        fees=pnl.fees,
        funding=pnl.funding,
        total=pnl.total,
        gross_notional=gross,
        net_notional=net,
        var_99=var,
        gross_util=float(gross / caps[0]),
        net_util=float(abs(net) / caps[1]),
        var_util=float(var / caps[2]),
        cov_source=cov.source,
    )


def build_snapshot(
    *,
    now: datetime,
    ledger_seq: int,
    positions: Iterable[Position],
    marks: Mapping[str, Decimal],
    limits: RiskLimits,
    cov: Covariance,
    kill_switch: KillSwitchState | None,
) -> Snapshot:
    all_pos = list(positions)
    by_strategy: dict[str, list[Position]] = defaultdict(list)
    for pos in all_pos:
        by_strategy[pos.strategy_id].append(pos)
    conf = limits.desk.var_confidence
    books = []
    for sid, poss in sorted(by_strategy.items()):
        s = limits.for_strategy(sid)
        caps = (s.max_gross_notional, s.max_net_notional, s.var_limit)
        books.append(_book(sid, poss, marks, cov, caps, conf))
    d = limits.desk
    desk = _book(
        DESK, all_pos, marks, cov, (d.max_gross_notional, d.max_net_notional, d.var_limit), conf
    )
    equity = d.capital + desk.total
    peak = max(kill_switch.peak_equity, equity) if kill_switch else equity
    desk = _with_equity(desk, equity, peak, kill_switch)
    return Snapshot(
        sim_ts=now,
        ledger_seq=ledger_seq,
        books=(desk, *books),
        positions=tuple(_position_rows(all_pos, marks, limits)),
    )


def _with_equity(
    desk: BookSnapshot, equity: Decimal, peak: Decimal, ks: KillSwitchState | None
) -> BookSnapshot:
    return replace(
        desk,
        equity=equity,
        peak_equity=peak,
        drawdown=peak - equity,
        kill_switch=ks.status if ks else None,
    )


def _position_rows(
    positions: list[Position], marks: Mapping[str, Decimal], limits: RiskLimits
) -> list[PositionSnapshot]:
    rows = []
    desk_qty: dict[str, int] = defaultdict(int)
    for pos in positions:
        desk_qty[pos.symbol] += pos.qty
        rows.append(_position_row(pos.strategy_id, pos.symbol, pos.qty, marks, limits))
    for sym, qty in sorted(desk_qty.items()):
        rows.append(_position_row(DESK, sym, qty, marks, limits))
    return rows


def _position_row(
    sid: str, sym: str, qty: int, marks: Mapping[str, Decimal], limits: RiskLimits
) -> PositionSnapshot:
    mark = marks.get(sym)
    notional = qty * mark * get_instrument(sym).multiplier if mark is not None else Decimal(0)
    cap = limits.instruments[sym].max_position if sid == DESK else limits.position_limit(sid, sym)
    return PositionSnapshot(
        strategy_id=sid,
        symbol=sym,
        qty=qty,
        mark=mark,
        notional=notional,
        limit_util=abs(qty) / cap,
    )
