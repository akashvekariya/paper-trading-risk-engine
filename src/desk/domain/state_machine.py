"""Explicit order state machine.

The transition table is the single definition of what may happen to an order. Anything not in the
table raises `IllegalTransition`; callers log it and refuse the event rather than guessing.

    NEW --ACK--> ACKED --FILL--> PARTIALLY_FILLED --FILL--> FILLED
     |             |                    |
     |             +------CANCEL--------+--> CANCELLED
     +--REJECT--> REJECTED
     +--CANCEL--> CANCELLED      (cancelled before the venue acknowledged it)
"""

from __future__ import annotations

from collections.abc import Mapping
from decimal import Decimal
from types import MappingProxyType
from typing import Final

from pydantic import AwareDatetime, Field

from desk.domain.enums import OrderEventType, OrderStatus, RejectReason
from desk.domain.models import Frozen, Order

_VWAP_QUANTUM: Final = Decimal("1e-10")


class IllegalTransition(Exception):
    """An event that the order's current state does not allow."""


class OrderEvent(Frozen):
    type: OrderEventType
    ts: AwareDatetime
    qty: int = Field(default=0, ge=0)
    price: Decimal | None = None
    reason: RejectReason | None = None
    detail: str | None = None


_S = OrderStatus
_E = OrderEventType

TRANSITIONS: Final[Mapping[OrderStatus, Mapping[OrderEventType, frozenset[OrderStatus]]]] = (
    MappingProxyType(
        {
            _S.NEW: {
                _E.ACK: frozenset({_S.ACKED}),
                _E.REJECT: frozenset({_S.REJECTED}),
                _E.CANCEL: frozenset({_S.CANCELLED}),
            },
            _S.ACKED: {
                _E.FILL: frozenset({_S.PARTIALLY_FILLED, _S.FILLED}),
                _E.CANCEL: frozenset({_S.CANCELLED}),
            },
            _S.PARTIALLY_FILLED: {
                _E.FILL: frozenset({_S.PARTIALLY_FILLED, _S.FILLED}),
                _E.CANCEL: frozenset({_S.CANCELLED}),
            },
            _S.FILLED: {},
            _S.CANCELLED: {},
            _S.REJECTED: {},
        }
    )
)


def allowed_events(status: OrderStatus) -> frozenset[OrderEventType]:
    return frozenset(TRANSITIONS[status])


def apply_event(order: Order, event: OrderEvent) -> Order:
    """Return the order after `event`, or raise `IllegalTransition`."""
    targets = TRANSITIONS[order.status].get(event.type)
    if targets is None:
        raise IllegalTransition(
            f"order {order.order_id}: {event.type} not allowed in {order.status}"
        )
    if event.type is OrderEventType.FILL:
        updated = _apply_fill(order, event)
    elif event.type is OrderEventType.REJECT:
        updated = order.model_copy(
            update={
                "status": OrderStatus.REJECTED,
                "reject_reason": event.reason or RejectReason.VENUE_REJECT,
                "reject_detail": event.detail,
            }
        )
    else:
        (target,) = targets
        updated = order.model_copy(update={"status": target})
    if updated.status not in targets:  # defensive: the table is the contract
        raise IllegalTransition(f"computed {updated.status} not in {sorted(targets)}")
    return updated.model_copy(update={"updated_ts": event.ts, "version": order.version + 1})


def _apply_fill(order: Order, event: OrderEvent) -> Order:
    if event.qty <= 0 or event.price is None or event.price <= 0:
        raise IllegalTransition(f"order {order.order_id}: fill needs qty > 0 and a price")
    leaves = order.qty - order.filled_qty
    if event.qty > leaves:
        raise IllegalTransition(f"order {order.order_id}: overfill ({event.qty} > leaves {leaves})")
    filled = order.filled_qty + event.qty
    prior_value = (order.avg_fill_price or Decimal(0)) * order.filled_qty
    avg = ((prior_value + event.price * event.qty) / filled).quantize(_VWAP_QUANTUM).normalize()
    status = OrderStatus.FILLED if filled == order.qty else OrderStatus.PARTIALLY_FILLED
    return order.model_copy(update={"status": status, "filled_qty": filled, "avg_fill_price": avg})


def request_cancel(order: Order) -> Order:
    """Flag a cancel request. The status only changes when the venue confirms it."""
    if order.status.is_terminal:
        raise IllegalTransition(f"order {order.order_id} is {order.status}; nothing to cancel")
    return order.model_copy(update={"cancel_requested": True, "version": order.version + 1})
