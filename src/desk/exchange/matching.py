"""Pure matching rules.

The market data stream only carries the top of book, so deeper levels are synthetic: level k
sits k ticks behind the best price with `size * (1 + 0.5 k)` contracts. Taker orders walk those
levels (that is where slippage on size comes from). Passive orders join a FIFO queue: they fill
only after the displayed size ahead of them has traded, or when the market trades through.
"""

from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal

from desk.domain.enums import Side
from desk.domain.models import Quote


@dataclass(frozen=True, slots=True)
class Level:
    price: Decimal
    size: int


def depth(quote: Quote, taker_side: Side, tick: Decimal, levels: int) -> list[Level]:
    """Liquidity a taker on `taker_side` can hit: asks for a buyer, bids for a seller."""
    if taker_side is Side.BUY:
        best, size, step = quote.ask, quote.ask_size, tick
    else:
        best, size, step = quote.bid, quote.bid_size, -tick
    return [Level(best + k * step, max(1, int(size * (1 + 0.5 * k)))) for k in range(levels)]


def take(
    side: Side, qty: int, limit: Decimal | None, quote: Quote, tick: Decimal, levels: int
) -> list[Level]:
    """Fills (price, qty) for an aggressive order; limit None means a market order."""
    fills: list[Level] = []
    remaining = qty
    for level in depth(quote, side, tick, levels):
        if remaining == 0:
            break
        if limit is not None and side.sign * (level.price - limit) > 0:
            break
        n = min(remaining, level.size)
        fills.append(Level(level.price, n))
        remaining -= n
    return fills


def is_marketable(side: Side, limit: Decimal | None, quote: Quote) -> bool:
    if limit is None:
        return True
    return limit >= quote.ask if side is Side.BUY else limit <= quote.bid


def initial_queue(side: Side, price: Decimal, quote: Quote, tick: Decimal) -> int:
    """Contracts ahead of a new passive order at `price` (we join the back of the queue)."""
    best, size = (quote.bid, quote.bid_size) if side is Side.BUY else (quote.ask, quote.ask_size)
    gap_ticks = int(side.sign * (best - price) / tick)
    if gap_ticks < 0:  # improves on the best price: first in a new level
        return 0
    behind = sum(int(size * (1 + 0.5 * k)) for k in range(1, gap_ticks + 1))
    return size + behind


@dataclass(frozen=True, slots=True)
class QueueResult:
    fill_qty: int
    queue_ahead: int


def passive_step(
    side: Side, price: Decimal, leaves: int, queue_ahead: int, quote: Quote
) -> QueueResult:
    """Advance a resting order through one quote update."""
    opposite_best = quote.ask if side is Side.BUY else quote.bid
    if side.sign * (opposite_best - price) <= 0:  # market traded through our price
        return QueueResult(leaves, 0)
    best = quote.bid if side is Side.BUY else quote.ask
    hitting = quote.sell_volume if side is Side.BUY else quote.buy_volume
    if best == price:
        ahead = queue_ahead - hitting
        if ahead >= 0:
            return QueueResult(0, ahead)
        return QueueResult(min(leaves, -ahead), 0)
    if side.sign * (price - best) > 0:  # we are better than the displayed best: hit first
        return QueueResult(min(leaves, hitting), 0)
    return QueueResult(0, queue_ahead)  # market moved away; keep our place
