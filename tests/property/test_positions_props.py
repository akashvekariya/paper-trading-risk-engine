"""Property tests: positions equal the sum of fills, and P&L is conserved."""

from __future__ import annotations

from decimal import Decimal

from hypothesis import given, settings
from hypothesis import strategies as st

from desk.domain.enums import Side
from desk.domain.instruments import INSTRUMENTS
from desk.domain.models import Position
from desk.domain.positions import apply_fill, rebuild_positions, unrealized_pnl
from tests.factories import make_fill

prices = st.integers(min_value=1, max_value=400_000).map(lambda t: Decimal(t) / 4)
fill_specs = st.lists(
    st.tuples(st.sampled_from([Side.BUY, Side.SELL]), st.integers(1, 500), prices),
    min_size=1,
    max_size=60,
)
symbols = st.sampled_from(sorted(INSTRUMENTS))


def _fold(symbol: str, specs: list[tuple[Side, int, Decimal]]) -> tuple[Position, list]:
    pos = Position(strategy_id="s1", symbol=symbol)
    fills = []
    for side, qty, price in specs:
        fill = make_fill(qty=qty, price=price, side=side, symbol=symbol, fee="0.37")
        fills.append(fill)
        pos = apply_fill(pos, fill)
    return pos, fills


@given(symbol=symbols, specs=fill_specs)
@settings(max_examples=300, deadline=None)
def test_position_equals_sum_of_fills(symbol: str, specs: list) -> None:
    pos, fills = _fold(symbol, specs)
    mult = INSTRUMENTS[symbol].multiplier
    assert pos.qty == sum(f.signed_qty for f in fills)
    assert pos.cash_flow == -sum(f.signed_qty * f.price * mult for f in fills)
    assert pos.fees == Decimal("0.37") * len(fills)
    if pos.qty == 0:
        assert pos.avg_price == 0


@given(symbol=symbols, specs=fill_specs, mark=prices)
@settings(max_examples=300, deadline=None)
def test_pnl_conservation(symbol: str, specs: list, mark: Decimal) -> None:
    """realized + unrealized == cash flow + market value of the open position."""
    pos, fills = _fold(symbol, specs)
    inst = INSTRUMENTS[symbol]
    accounting = pos.realized_pnl + unrealized_pnl(pos, mark, inst)
    cash_view = pos.cash_flow + pos.qty * mark * inst.multiplier
    # The average price is stored at 1e-10. Each fill can add half a quantum of error to the
    # average, which then applies to the open and the closed quantity: bounded by
    # fills * (traded + open) * multiplier * 1e-10, i.e. sub-cent for any realistic book.
    traded = sum(f.qty for f in fills)
    tolerance = len(fills) * (traded + abs(pos.qty)) * inst.multiplier * Decimal("1e-10")
    assert abs(accounting - cash_view) <= tolerance


@given(specs=fill_specs)
@settings(max_examples=100, deadline=None)
def test_rebuild_is_order_independent_of_input_order(specs: list) -> None:
    _, fills = _fold("ETFX", specs)
    seqd = list(enumerate(fills, start=1))
    forward = rebuild_positions(seqd)
    backward = rebuild_positions(list(reversed(seqd)))
    assert forward == backward
