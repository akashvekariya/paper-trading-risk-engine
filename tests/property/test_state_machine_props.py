"""Stateful property test: no event sequence can drive an order into an illegal state."""

from __future__ import annotations

from decimal import Decimal

from hypothesis import settings
from hypothesis import strategies as st
from hypothesis.stateful import RuleBasedStateMachine, initialize, invariant, rule

from desk.domain.enums import OrderEventType, OrderStatus, RejectReason
from desk.domain.models import Order
from desk.domain.state_machine import TRANSITIONS, IllegalTransition, OrderEvent, apply_event
from tests.factories import T0, make_order


class OrderLifecycle(RuleBasedStateMachine):
    order: Order
    history: list[OrderStatus]

    @initialize(qty=st.integers(1, 50))
    def new_order(self, qty: int) -> None:
        self.order = make_order(qty=qty)
        self.history = [self.order.status]

    def _try(self, event: OrderEvent) -> None:
        before = self.order
        try:
            self.order = apply_event(before, event)
        except IllegalTransition:
            assert self.order == before  # a refused event changes nothing
            allowed = TRANSITIONS[before.status].get(event.type)
            if allowed is not None and event.type is OrderEventType.FILL:
                assert event.qty > before.qty - before.filled_qty or event.qty == 0
            else:
                assert allowed is None
            return
        assert self.order.status in TRANSITIONS[before.status][event.type]
        assert self.order.version == before.version + 1
        self.history.append(self.order.status)

    @rule()
    def ack(self) -> None:
        self._try(OrderEvent(type=OrderEventType.ACK, ts=T0))

    @rule(qty=st.integers(0, 60), price=st.integers(1, 1000))
    def fill(self, qty: int, price: int) -> None:
        self._try(OrderEvent(type=OrderEventType.FILL, ts=T0, qty=qty, price=Decimal(price)))

    @rule()
    def cancel(self) -> None:
        self._try(OrderEvent(type=OrderEventType.CANCEL, ts=T0))

    @rule()
    def reject(self) -> None:
        self._try(OrderEvent(type=OrderEventType.REJECT, ts=T0, reason=RejectReason.VENUE_REJECT))

    @invariant()
    def quantities_consistent(self) -> None:
        o = self.order
        assert 0 <= o.filled_qty <= o.qty
        if o.status is OrderStatus.FILLED:
            assert o.filled_qty == o.qty
        if o.status is OrderStatus.PARTIALLY_FILLED:
            assert 0 < o.filled_qty < o.qty
        if o.status in (OrderStatus.NEW, OrderStatus.ACKED, OrderStatus.REJECTED):
            assert o.filled_qty == 0
        if o.filled_qty:
            assert o.avg_fill_price is not None and o.avg_fill_price > 0

    @invariant()
    def terminal_is_absorbing(self) -> None:
        seen_terminal = False
        for status in self.history:
            if seen_terminal:
                raise AssertionError(f"left a terminal state: {self.history}")
            seen_terminal = status.is_terminal


OrderLifecycle.TestCase.settings = settings(max_examples=300, stateful_step_count=25, deadline=None)
TestOrderLifecycle = OrderLifecycle.TestCase
