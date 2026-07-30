from __future__ import annotations

from decimal import Decimal

import pytest

from desk.domain.enums import Side
from desk.domain.instruments import FUTA, PERPX
from desk.domain.models import FundingPayment, Position
from desk.domain.positions import (
    PnL,
    apply_fill,
    apply_funding,
    book_pnl,
    funding_amount,
    position_pnl,
    rebuild_positions,
    unrealized_pnl,
)
from tests.factories import T0, make_fill


def flat(symbol: str = "ETFX") -> Position:
    return Position(strategy_id="s1", symbol=symbol)


def test_open_and_add_uses_average_cost() -> None:
    pos = apply_fill(flat(), make_fill(qty=100, price="10"))
    pos = apply_fill(pos, make_fill(qty=100, price="12"))
    assert pos.qty == 200
    assert pos.avg_price == Decimal("11")
    assert pos.realized_pnl == 0
    assert pos.cash_flow == Decimal("-2200")


def test_reduce_realizes_against_average() -> None:
    pos = apply_fill(flat(), make_fill(qty=100, price="10"))
    pos = apply_fill(pos, make_fill(qty=40, price="13", side=Side.SELL))
    assert pos.qty == 60
    assert pos.avg_price == Decimal("10")
    assert pos.realized_pnl == Decimal("120")


def test_flip_through_zero_opens_remainder_at_fill_price() -> None:
    pos = apply_fill(flat(), make_fill(qty=10, price="100"))
    pos = apply_fill(pos, make_fill(qty=25, price="90", side=Side.SELL))
    assert pos.qty == -15
    assert pos.avg_price == Decimal("90")
    assert pos.realized_pnl == Decimal("-100")


def test_short_position_pnl_with_multiplier() -> None:
    pos = Position(strategy_id="s1", symbol="FUTA")
    pos = apply_fill(pos, make_fill(qty=2, price="5000", side=Side.SELL, symbol="FUTA"))
    assert unrealized_pnl(pos, Decimal("4990"), FUTA) == Decimal("1000")
    pos = apply_fill(pos, make_fill(qty=2, price="4995", symbol="FUTA"))
    assert pos.is_flat
    assert pos.realized_pnl == Decimal("500")
    assert pos.avg_price == 0


def test_fees_accumulate_and_reduce_total() -> None:
    pos = apply_fill(flat(), make_fill(qty=10, price="100", fee="1.5"))
    pos = apply_fill(pos, make_fill(qty=10, price="101", side=Side.SELL, fee="1.5"))
    pnl = position_pnl(pos, Decimal("101"))
    assert pnl.realized == Decimal("10")
    assert pnl.fees == Decimal("3.0")
    assert pnl.total == Decimal("7.0")


def test_wrong_book_is_refused() -> None:
    with pytest.raises(ValueError, match="wrong book"):
        apply_fill(flat("FUTA"), make_fill(qty=1, price="1", symbol="ETFX"))


def test_funding_sign_long_pays_positive_rate() -> None:
    assert funding_amount(1000, Decimal("60000"), Decimal("0.0001"), PERPX) == Decimal("-60")
    assert funding_amount(-1000, Decimal("60000"), Decimal("0.0001"), PERPX) == Decimal("60")


def test_apply_funding_and_rebuild() -> None:
    fills = [
        (1, make_fill(qty=100, price="60000", symbol="PERPX")),
        (2, make_fill(qty=50, price="61000", symbol="PERPX", side=Side.SELL)),
    ]
    payment = FundingPayment(
        funding_id="f1",
        strategy_id="s1",
        symbol="PERPX",
        position_qty=50,
        mark_price=Decimal("61000"),
        rate=Decimal("0.0001"),
        amount=Decimal("-3.05"),
        settlement_ts=T0,
    )
    books = rebuild_positions(fills, [payment])
    pos = books[("s1", "PERPX")]
    assert pos.qty == 50
    assert pos.funding == Decimal("-3.05")
    assert pos.last_fill_seq == 2
    assert apply_funding(flat("PERPX"), payment).funding == Decimal("-3.05")


def test_book_pnl_sums_positions_and_ignores_missing_marks() -> None:
    a = apply_fill(flat(), make_fill(qty=10, price="100"))
    b = apply_fill(flat("FUTA"), make_fill(qty=1, price="5000", symbol="FUTA"))
    pnl = book_pnl([a, b], {"ETFX": Decimal("101")})
    assert pnl.unrealized == Decimal("10")
    assert (PnL(realized=Decimal(1)) + PnL(fees=Decimal(1))).total == 0
