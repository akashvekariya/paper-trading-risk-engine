"""Average-cost position keeping and P&L.

These functions are the only place where fills turn into positions. The gateway uses them live and
the end-of-day reconciliation replays the very same functions over the fill log, so a break means
the persisted state diverged from the event history, not that two implementations disagree.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from decimal import Decimal
from typing import Final

from desk.domain.instruments import Instrument, get_instrument
from desk.domain.models import Fill, Frozen, FundingPayment, Position

AVG_PRICE_QUANTUM: Final = Decimal("1e-10")
# Money is held at the precision Postgres stores (NUMERIC(28,10)), so a value read back from
# the database is identical to the one computed here. Reconciliation relies on that.
MONEY_QUANTUM: Final = Decimal("1e-10")
ZERO: Final = Decimal(0)


def _sign(x: int) -> int:
    return (x > 0) - (x < 0)


def apply_fill(
    position: Position, fill: Fill, instrument: Instrument | None = None, seq: int = 0
) -> Position:
    """Return the position after `fill`. Handles opening, adding, reducing, closing, flipping."""
    if (fill.strategy_id, fill.symbol) != (position.strategy_id, position.symbol):
        raise ValueError(f"fill for {fill.strategy_id}/{fill.symbol} applied to wrong book")
    inst = instrument or get_instrument(fill.symbol)
    q0, dq = position.qty, fill.signed_qty
    q1 = q0 + dq
    realized = position.realized_pnl
    if q0 == 0 or _sign(q0) == _sign(dq):
        avg = (position.avg_price * abs(q0) + fill.price * abs(dq)) / abs(q1)
    else:
        closed = min(abs(dq), abs(q0))
        realized += (fill.price - position.avg_price) * closed * _sign(q0) * inst.multiplier
        if q1 == 0:
            avg = ZERO
        elif _sign(q1) != _sign(q0):  # flipped through zero: the remainder opens at fill price
            avg = fill.price
        else:
            avg = position.avg_price
    return position.model_copy(
        update={
            "qty": q1,
            "avg_price": avg.quantize(AVG_PRICE_QUANTUM),
            "realized_pnl": realized.quantize(MONEY_QUANTUM),
            "fees": (position.fees + fill.fee).quantize(MONEY_QUANTUM),
            "cash_flow": position.cash_flow - dq * fill.price * inst.multiplier,
            "last_fill_seq": max(position.last_fill_seq, seq),
        }
    )


def apply_funding(position: Position, payment: FundingPayment) -> Position:
    if (payment.strategy_id, payment.symbol) != (position.strategy_id, position.symbol):
        raise ValueError("funding payment applied to wrong book")
    funding = (position.funding + payment.amount).quantize(MONEY_QUANTUM)
    return position.model_copy(update={"funding": funding})


def funding_amount(qty: int, mark: Decimal, rate: Decimal, instrument: Instrument) -> Decimal:
    """Cash the desk receives at a settlement: longs pay positive rates, shorts receive them."""
    return -Decimal(qty) * instrument.multiplier * mark * rate


def unrealized_pnl(
    position: Position, mark: Decimal, instrument: Instrument | None = None
) -> Decimal:
    inst = instrument or get_instrument(position.symbol)
    return (mark - position.avg_price) * position.qty * inst.multiplier


class PnL(Frozen):
    realized: Decimal = ZERO
    unrealized: Decimal = ZERO
    fees: Decimal = ZERO
    funding: Decimal = ZERO

    @property
    def total(self) -> Decimal:
        """Net P&L: trading P&L minus fees plus funding received."""
        return self.realized + self.unrealized - self.fees + self.funding

    def __add__(self, other: PnL) -> PnL:
        return PnL(
            realized=self.realized + other.realized,
            unrealized=self.unrealized + other.unrealized,
            fees=self.fees + other.fees,
            funding=self.funding + other.funding,
        )


def position_pnl(position: Position, mark: Decimal | None) -> PnL:
    unreal = ZERO if mark is None or position.qty == 0 else unrealized_pnl(position, mark)
    return PnL(
        realized=position.realized_pnl,
        unrealized=unreal,
        fees=position.fees,
        funding=position.funding,
    )


def book_pnl(positions: Iterable[Position], marks: Mapping[str, Decimal]) -> PnL:
    total = PnL()
    for pos in positions:
        total = total + position_pnl(pos, marks.get(pos.symbol))
    return total


def rebuild_positions(
    fills: Iterable[tuple[int, Fill]], funding: Iterable[FundingPayment] = ()
) -> dict[tuple[str, str], Position]:
    """Fold a fill log (seq, fill) and funding log into positions keyed by (strategy, symbol)."""
    books: dict[tuple[str, str], Position] = {}
    for seq, fill in sorted(fills, key=lambda item: item[0]):
        key = (fill.strategy_id, fill.symbol)
        current = books.get(key) or Position(strategy_id=key[0], symbol=key[1])
        books[key] = apply_fill(current, fill, seq=seq)
    for payment in funding:
        key = (payment.strategy_id, payment.symbol)
        current = books.get(key) or Position(strategy_id=key[0], symbol=key[1])
        books[key] = apply_funding(current, payment)
    return books
