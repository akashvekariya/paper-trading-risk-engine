from __future__ import annotations

from decimal import Decimal

import pytest

from desk.domain.enums import OrderEventType, OrderStatus, RejectReason
from desk.domain.state_machine import (
    IllegalTransition,
    OrderEvent,
    allowed_events,
    apply_event,
    request_cancel,
)
from tests.factories import T0, make_order


def ack() -> OrderEvent:
    return OrderEvent(type=OrderEventType.ACK, ts=T0)


def fill(qty: int, price: str = "100") -> OrderEvent:
    return OrderEvent(type=OrderEventType.FILL, ts=T0, qty=qty, price=Decimal(price))


def cancel() -> OrderEvent:
    return OrderEvent(type=OrderEventType.CANCEL, ts=T0)


def reject() -> OrderEvent:
    return OrderEvent(
        type=OrderEventType.REJECT, ts=T0, reason=RejectReason.VENUE_REJECT, detail="x"
    )


def test_new_order_acks() -> None:
    order = apply_event(make_order(qty=10), ack())
    assert order.status is OrderStatus.ACKED
    assert order.version == 2


def test_partial_then_full_fill_tracks_vwap() -> None:
    order = apply_event(make_order(qty=10), ack())
    order = apply_event(order, fill(4, "100"))
    assert order.status is OrderStatus.PARTIALLY_FILLED
    assert order.leaves_qty == 6
    order = apply_event(order, fill(6, "101"))
    assert order.status is OrderStatus.FILLED
    assert order.leaves_qty == 0
    assert order.avg_fill_price == Decimal("100.6")


def test_cancel_after_partial_keeps_filled_qty() -> None:
    order = apply_event(apply_event(make_order(qty=10), ack()), fill(3))
    order = apply_event(order, cancel())
    assert order.status is OrderStatus.CANCELLED
    assert order.filled_qty == 3
    assert order.leaves_qty == 0


def test_reject_from_new() -> None:
    order = apply_event(make_order(), reject())
    assert order.status is OrderStatus.REJECTED
    assert order.reject_reason is RejectReason.VENUE_REJECT


def test_original_object_is_not_mutated() -> None:
    original = make_order(qty=10)
    apply_event(original, ack())
    assert original.status is OrderStatus.NEW
    assert original.version == 1


@pytest.mark.parametrize(
    ("events", "bad"),
    [
        ([], fill(1)),  # fill before ack
        ([ack()], ack()),  # double ack
        ([ack()], reject()),  # venue rejects only unacked orders
        ([ack(), fill(10)], fill(1)),  # fill after filled
        ([ack(), fill(10)], cancel()),  # cancel a filled order
        ([reject()], ack()),  # anything after reject
        ([ack(), cancel()], fill(1)),  # fill after cancel
    ],
)
def test_illegal_transitions_are_refused(events: list[OrderEvent], bad: OrderEvent) -> None:
    order = make_order(qty=10)
    for event in events:
        order = apply_event(order, event)
    with pytest.raises(IllegalTransition):
        apply_event(order, bad)


def test_overfill_is_refused() -> None:
    order = apply_event(make_order(qty=5), ack())
    with pytest.raises(IllegalTransition, match="overfill"):
        apply_event(order, fill(6))


def test_fill_needs_positive_qty_and_price() -> None:
    order = apply_event(make_order(qty=5), ack())
    with pytest.raises(IllegalTransition):
        apply_event(order, OrderEvent(type=OrderEventType.FILL, ts=T0, qty=0, price=Decimal(1)))
    with pytest.raises(IllegalTransition):
        apply_event(order, OrderEvent(type=OrderEventType.FILL, ts=T0, qty=1))


def test_request_cancel_flags_open_order_only() -> None:
    order = request_cancel(apply_event(make_order(), ack()))
    assert order.cancel_requested
    assert order.status is OrderStatus.ACKED
    filled = apply_event(apply_event(make_order(qty=1), ack()), fill(1))
    with pytest.raises(IllegalTransition):
        request_cancel(filled)


def test_allowed_events_for_terminal_states_is_empty() -> None:
    for status in (OrderStatus.FILLED, OrderStatus.CANCELLED, OrderStatus.REJECTED):
        assert allowed_events(status) == frozenset()
    assert OrderEventType.ACK in allowed_events(OrderStatus.NEW)
