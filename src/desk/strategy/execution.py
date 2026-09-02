"""Turns target positions into order actions (pure).

Aggressive strategies send IOC limits at the far touch. Passive strategies work one GTC limit
at the near touch per instrument and keep it while it is still the right order, so they do not
lose their queue position by cancelling and re-entering every decision.

Orders are clipped to `max_clip_notional`. For the spread strategy that bounds legging risk: one
leg can never run more than one clip ahead of its hedge, which keeps the book inside its net
limit while both legs are worked over a few decisions.

One working order per instrument: while any order is working (live, or with a cancel in flight)
no new order is sent for that instrument; a stale order is cancelled and replaced at the next
decision. The gateway checks limits as if every working order filled, so stacking a replacement
on top of an order being cancelled double-counts it: in a fast market that turned genuine
reductions into VaR and kill-switch rejects, which then tripped the reject-storm breaker.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from decimal import Decimal

from desk.domain.enums import Side, TimeInForce
from desk.domain.instruments import get_instrument
from desk.domain.models import Quote

DEFAULT_CLIP_NOTIONAL = 1_000_000.0


@dataclass(frozen=True, slots=True)
class WorkingOrder:
    order_id: str
    symbol: str
    side: Side
    price: Decimal | None
    leaves: int
    cancel_requested: bool = False


@dataclass(frozen=True, slots=True)
class OrderIntent:
    symbol: str
    side: Side
    qty: int
    limit_price: Decimal
    tif: TimeInForce


@dataclass(frozen=True, slots=True)
class Plan:
    cancels: tuple[str, ...] = ()
    orders: tuple[OrderIntent, ...] = ()


def reduce_only(targets: Mapping[str, int], positions: Mapping[str, int]) -> dict[str, int]:
    """Clamp targets so they can only shrink positions (used while the kill switch is on)."""
    out = {}
    for sym, target in targets.items():
        pos = positions.get(sym, 0)
        out[sym] = (
            max(0, min(target, pos)) if pos > 0 else (min(0, max(target, pos)) if pos < 0 else 0)
        )
    return out


def plan_orders(
    targets: Mapping[str, int],
    positions: Mapping[str, int],
    working: Sequence[WorkingOrder],
    quotes: Mapping[str, Quote],
    *,
    passive: bool,
    band_frac: float = 0.10,
    max_clip_notional: float = DEFAULT_CLIP_NOTIONAL,
    cross_bps: float = 0.0,
) -> Plan:
    cancels: list[str] = []
    orders: list[OrderIntent] = []
    for sym, target in sorted(targets.items()):
        quote = quotes.get(sym)
        live = [w for w in working if w.symbol == sym and not w.cancel_requested]
        in_flight = any(w.symbol == sym and w.cancel_requested for w in working)
        delta = target - positions.get(sym, 0)
        if quote is None or abs(delta) < max(1.0, band_frac * abs(target)):
            cancels += [w.order_id for w in live]
            continue
        side = Side.BUY if delta > 0 else Side.SELL
        price = _limit_price(sym, side, quote, passive=passive, cross_bps=cross_bps)
        qty = min(abs(delta), clip_qty(sym, price, max_clip_notional))
        keep = (
            passive
            and len(live) == 1
            and live[0].side is side
            and live[0].price == price
            and live[0].leaves == qty
        )
        if keep:
            continue
        cancels += [w.order_id for w in live]
        if live or in_flight:  # replace at the next decision, once the venue has confirmed
            continue
        tif = TimeInForce.GTC if passive else TimeInForce.IOC
        orders.append(OrderIntent(sym, side, qty, price, tif))
    return Plan(tuple(cancels), tuple(orders))


def clip_qty(symbol: str, price: Decimal, clip_notional: float) -> int:
    per_contract = float(price * get_instrument(symbol).multiplier)
    return max(1, int(clip_notional // per_contract))


def _limit_price(
    symbol: str, side: Side, quote: Quote, *, passive: bool, cross_bps: float
) -> Decimal:
    """Near touch for passive orders; far touch plus `cross_bps` of room for aggressive ones."""
    if passive:
        return quote.bid if side is Side.BUY else quote.ask
    inst = get_instrument(symbol)
    room = Decimal(str(cross_bps)) / Decimal(10_000)
    if side is Side.BUY:
        return inst.ceil_price(quote.ask * (1 + room))
    return inst.floor_price(quote.bid * (1 - room))
