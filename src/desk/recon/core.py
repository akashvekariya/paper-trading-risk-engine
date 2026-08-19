"""End-of-day reconciliation (pure).

Three independent tie-outs, each a list of breaks (empty = clean):

1. Positions: replay the fill and funding ledgers through the same position functions the
   gateway uses and compare every field of every book with the persisted `positions` table.
2. Orders: each order's filled quantity and average price equal its fills; statuses agree
   with quantities (FILLED means fully filled, REJECTED never has fills, and so on).
3. P&L and cash: at the latest snapshot, P&L recomputed from the ledgers (up to the snapshot's
   ledger watermark, at the snapshot's marks) equals the persisted snapshot, and equals the
   cash view: cash flow + market value - fees + funding.

Optionally a fourth: desk positions versus the venue's own position ledger.
"""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from decimal import Decimal
from uuid import UUID

from desk.domain.enums import OrderStatus
from desk.domain.instruments import get_instrument
from desk.domain.models import Fill, FundingPayment, Order, Position
from desk.domain.positions import book_pnl, rebuild_positions

MONEY_TOL = Decimal("0.01")
PRICE_TOL = Decimal("1e-8")
POSITION_FIELDS = (
    "qty",
    "avg_price",
    "realized_pnl",
    "fees",
    "funding",
    "cash_flow",
    "last_fill_seq",
)


@dataclass(frozen=True, slots=True)
class Break:
    kind: str  # POSITION, ORDER, PNL, CASH, VENUE
    field: str
    expected: str
    actual: str
    strategy_id: str | None = None
    symbol: str | None = None
    detail: str = ""


@dataclass(frozen=True, slots=True)
class SnapshotView:
    """The persisted P&L snapshot to tie out: totals per book and the marks it used."""

    ledger_seq: int
    totals: Mapping[str, Decimal]  # book -> total P&L (strategy ids and DESK)
    marks: Mapping[str, Decimal]


@dataclass(frozen=True, slots=True)
class ReconResult:
    ledger_seq: int
    breaks: tuple[Break, ...]
    summary: Mapping[str, object] = field(default_factory=dict)

    @property
    def clean(self) -> bool:
        return not self.breaks


def reconcile_positions(
    fills: list[tuple[int, Fill]],
    funding: list[tuple[int, FundingPayment]],
    persisted: Mapping[tuple[str, str], Position],
) -> list[Break]:
    rebuilt = rebuild_positions(fills, [p for _, p in funding])
    breaks: list[Break] = []
    for key in sorted(set(rebuilt) | set(persisted)):
        want = rebuilt.get(key) or Position(strategy_id=key[0], symbol=key[1])
        got = persisted.get(key) or Position(strategy_id=key[0], symbol=key[1])
        for name in POSITION_FIELDS:
            a, b = getattr(want, name), getattr(got, name)
            if a != b:
                breaks.append(Break("POSITION", name, str(a), str(b), key[0], key[1]))
    return breaks


def reconcile_orders(orders: Iterable[Order], fills: Iterable[Fill]) -> list[Break]:
    qty: dict[UUID, int] = defaultdict(int)
    value: dict[UUID, Decimal] = defaultdict(Decimal)
    for f in fills:
        qty[f.order_id] += f.qty
        value[f.order_id] += f.qty * f.price
    breaks: list[Break] = []
    for o in orders:
        filled = qty.get(o.order_id, 0)
        breaks += _order_breaks(o, filled, value.get(o.order_id, Decimal(0)))
    return breaks


def _order_breaks(o: Order, filled: int, value: Decimal) -> list[Break]:
    def brk(name: str, expected: object, actual: object, detail: str = "") -> Break:
        return Break(
            "ORDER",
            name,
            str(expected),
            str(actual),
            o.strategy_id,
            o.symbol,
            f"{o.order_id} {detail}",
        )

    out = []
    if filled != o.filled_qty:
        out.append(brk("filled_qty", filled, o.filled_qty))
    if (
        filled
        and o.avg_fill_price is not None
        and abs(value / filled - o.avg_fill_price) > PRICE_TOL
    ):
        out.append(brk("avg_fill_price", value / filled, o.avg_fill_price))
    if (o.status is OrderStatus.FILLED) != (filled == o.qty):
        out.append(brk("status", "FILLED" if filled == o.qty else "not FILLED", o.status))
    if o.status in (OrderStatus.NEW, OrderStatus.ACKED, OrderStatus.REJECTED) and filled:
        out.append(brk("status", "no fills", f"{filled} filled", f"status {o.status}"))
    return out


def recompute_totals(
    fills: list[tuple[int, Fill]], funding: list[tuple[int, FundingPayment]], snap: SnapshotView
) -> dict[str, Decimal]:
    upto_fills = [(s, f) for s, f in fills if s <= snap.ledger_seq]
    upto_funding = [p for s, p in funding if s <= snap.ledger_seq]
    books = rebuild_positions(upto_fills, upto_funding)
    by_book: dict[str, list[Position]] = defaultdict(list)
    for (sid, _), pos in books.items():
        by_book[sid].append(pos)
    totals = {sid: book_pnl(poss, snap.marks).total for sid, poss in by_book.items()}
    totals["DESK"] = book_pnl(books.values(), snap.marks).total
    return totals


def cash_view_total(positions: Iterable[Position], marks: Mapping[str, Decimal]) -> Decimal:
    """P&L from the cash side: cash flow + market value - fees + funding."""
    total = Decimal(0)
    for p in positions:
        mark = marks.get(p.symbol)
        mv = (
            p.qty * mark * get_instrument(p.symbol).multiplier
            if mark is not None and p.qty
            else Decimal(0)
        )
        total += p.cash_flow + mv - p.fees + p.funding
    return total


def reconcile_pnl(
    fills: list[tuple[int, Fill]], funding: list[tuple[int, FundingPayment]], snap: SnapshotView
) -> list[Break]:
    breaks: list[Break] = []
    totals = recompute_totals(fills, funding, snap)
    for book, persisted in sorted(snap.totals.items()):
        expected = totals.get(book, Decimal(0))
        if abs(expected - persisted) > MONEY_TOL:
            breaks.append(Break("PNL", "total", f"{expected:.2f}", f"{persisted:.2f}", book, None,
                                f"at ledger_seq {snap.ledger_seq}"))  # fmt: skip
    upto_fills = [(s, f) for s, f in fills if s <= snap.ledger_seq]
    upto_funding = [p for s, p in funding if s <= snap.ledger_seq]
    cash = cash_view_total(rebuild_positions(upto_fills, upto_funding).values(), snap.marks)
    # Tolerance scales with the number of fills (average price is stored at 1e-10).
    tol = MONEY_TOL + Decimal(len(upto_fills)) * Decimal("1e-6")
    if abs(cash - totals["DESK"]) > tol:
        breaks.append(Break("CASH", "total", f"{totals['DESK']:.2f}", f"{cash:.2f}", "DESK",
                            detail="accounting P&L vs cash flow + market value"))  # fmt: skip
    return breaks


def reconcile_venue(
    desk: Mapping[tuple[str, str], Position], venue: Mapping[tuple[str, str], int]
) -> list[Break]:
    breaks = []
    for key in sorted(set(desk) | set(venue)):
        mine = desk[key].qty if key in desk else 0
        theirs = venue.get(key, 0)
        if mine != theirs:
            breaks.append(
                Break("VENUE", "qty", str(theirs), str(mine), key[0], key[1], "venue vs desk")
            )
    return breaks


def run_recon(
    *,
    fills: list[tuple[int, Fill]],
    funding: list[tuple[int, FundingPayment]],
    positions: Mapping[tuple[str, str], Position],
    orders: list[Order],
    snapshot: SnapshotView | None,
    venue_positions: Mapping[tuple[str, str], int] | None = None,
) -> ReconResult:
    breaks = reconcile_positions(fills, funding, positions)
    breaks += reconcile_orders(orders, [f for _, f in fills])
    if snapshot is not None:
        breaks += reconcile_pnl(fills, funding, snapshot)
    if venue_positions is not None:
        breaks += reconcile_venue(positions, venue_positions)
    seq = max([0, *(s for s, _ in fills), *(s for s, _ in funding)])
    summary = {
        "fills": len(fills),
        "funding_payments": len(funding),
        "orders": len(orders),
        "books": len(positions),
        "snapshot_ledger_seq": snapshot.ledger_seq if snapshot else None,
        "venue_checked": venue_positions is not None,
        "breaks_by_kind": dict(sorted(_count(b.kind for b in breaks).items())),
    }
    return ReconResult(seq, tuple(breaks), summary)


def _count(items: Iterable[str]) -> dict[str, int]:
    out: dict[str, int] = defaultdict(int)
    for i in items:
        out[i] += 1
    return dict(out)
