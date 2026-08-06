from __future__ import annotations

from decimal import Decimal

from desk.domain.enums import Side
from desk.exchange.matching import Level, depth, initial_queue, is_marketable, passive_step, take
from tests.factories import make_quote

TICK = Decimal("0.01")
Q = make_quote("ETFX", "99.99", "100.01", size=100)


def test_depth_levels_get_deeper_and_worse() -> None:
    asks = depth(Q, Side.BUY, TICK, 3)
    assert asks == [
        Level(Decimal("100.01"), 100),
        Level(Decimal("100.02"), 150),
        Level(Decimal("100.03"), 200),
    ]
    bids = depth(Q, Side.SELL, TICK, 2)
    assert bids[1].price == Decimal("99.98")


def test_take_walks_levels_and_respects_limit() -> None:
    fills = take(Side.BUY, 200, None, Q, TICK, 5)
    assert fills == [Level(Decimal("100.01"), 100), Level(Decimal("100.02"), 100)]
    limited = take(Side.BUY, 400, Decimal("100.01"), Q, TICK, 5)
    assert limited == [Level(Decimal("100.01"), 100)]
    sells = take(Side.SELL, 50, Decimal("99.99"), Q, TICK, 5)
    assert sells == [Level(Decimal("99.99"), 50)]


def test_marketable() -> None:
    assert is_marketable(Side.BUY, Decimal("100.01"), Q)
    assert not is_marketable(Side.BUY, Decimal("100.00"), Q)
    assert is_marketable(Side.SELL, None, Q)


def test_initial_queue_position() -> None:
    assert initial_queue(Side.BUY, Decimal("99.99"), Q, TICK) == 100  # join the best bid
    assert initial_queue(Side.BUY, Decimal("100.00"), Q, TICK) == 0  # improve inside spread
    assert initial_queue(Side.BUY, Decimal("99.98"), Q, TICK) == 100 + 150  # one level behind
    assert initial_queue(Side.SELL, Decimal("100.01"), Q, TICK) == 100


def test_passive_queue_depletes_then_fills() -> None:
    q = make_quote("ETFX", "99.99", "100.01", size=100, sell_volume=60)
    step = passive_step(Side.BUY, Decimal("99.99"), 50, 100, q)
    assert (step.fill_qty, step.queue_ahead) == (0, 40)
    step = passive_step(Side.BUY, Decimal("99.99"), 50, 40, q)
    assert (step.fill_qty, step.queue_ahead) == (20, 0)


def test_trade_through_fills_everything_and_away_keeps_queue() -> None:
    through = make_quote("ETFX", "99.97", "99.99")
    assert passive_step(Side.BUY, Decimal("99.99"), 70, 500, through).fill_qty == 70
    away = make_quote("ETFX", "100.01", "100.03", sell_volume=999)
    step = passive_step(Side.BUY, Decimal("99.99"), 70, 500, away)
    assert (step.fill_qty, step.queue_ahead) == (0, 500)
    better = make_quote("ETFX", "99.98", "100.01", sell_volume=30)
    assert passive_step(Side.BUY, Decimal("99.99"), 70, 0, better).fill_qty == 30
    sell_side = make_quote("ETFX", "99.99", "100.01", buy_volume=10)
    assert passive_step(Side.SELL, Decimal("100.01"), 5, 0, sell_side).fill_qty == 5
