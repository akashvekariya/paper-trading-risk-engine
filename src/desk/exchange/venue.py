"""The simulated venue: order book state and matching, driven by quotes. No I/O.

Time is the market's simulated time. A request becomes live on the first quote of its
instrument at or after `arrival + latency + jitter`, so a strategy reacting to a quote always
trades against a later one, as it would in reality.
"""

from __future__ import annotations

import random
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Literal
from uuid import UUID

from desk.domain.enums import ExecType, Liquidity, OrderType, TimeInForce
from desk.domain.instruments import INSTRUMENTS, Instrument
from desk.domain.models import ExecReport, FundingPayment, Order, Quote
from desk.domain.positions import funding_amount
from desk.exchange.matching import (
    Level,
    initial_queue,
    is_marketable,
    passive_step,
    take,
)

RequestKind = Literal["NEW", "CANCEL"]


@dataclass
class Resting:
    order: Order
    leaves: int
    queue_ahead: int


@dataclass(frozen=True, slots=True)
class Pending:
    kind: RequestKind
    order: Order
    active_ts: datetime


@dataclass
class Venue:
    latency_s: float = 0.15
    jitter_s: float = 0.10
    depth_levels: int = 5
    seed: int = 7
    max_order_qty: int = 100_000
    rng: random.Random = field(init=False)
    pending: list[Pending] = field(default_factory=list)
    resting: dict[UUID, Resting] = field(default_factory=dict)
    seen: set[UUID] = field(default_factory=set)
    fills_by_order: dict[UUID, int] = field(default_factory=dict)
    positions: dict[tuple[str, str], int] = field(default_factory=dict)
    last_quote: dict[str, Quote] = field(default_factory=dict)
    now: datetime | None = None
    dirty: bool = False

    def __post_init__(self) -> None:
        self.rng = random.Random(self.seed)

    # ---- requests ---------------------------------------------------------------------------

    def _arrival(self, sent: datetime) -> datetime:
        base = max(sent, self.now) if self.now else sent
        return base + timedelta(seconds=self.latency_s + self.rng.uniform(0, self.jitter_s))

    def on_request(self, kind: RequestKind, order: Order) -> list[ExecReport]:
        self.dirty = True
        if kind == "NEW":
            return self._on_new(order)
        new_ts = next(
            (p.active_ts for p in self.pending if p.order.order_id == order.order_id), None
        )
        active = self._arrival(order.updated_ts)
        self.pending.append(Pending("CANCEL", order, max(active, new_ts) if new_ts else active))
        return []

    def _on_new(self, order: Order) -> list[ExecReport]:
        if order.order_id in self.seen:  # re-sent after a gateway restart: already have it
            return []
        self.seen.add(order.order_id)
        inst = INSTRUMENTS.get(order.symbol)
        reason = None
        if inst is None:
            reason = "unknown instrument"
        elif order.limit_price is not None and not inst.is_on_tick(order.limit_price):
            reason = "price not on tick"
        elif order.qty > self.max_order_qty:
            reason = "exceeds venue max order size"
        if reason is not None:
            return [self._report(ExecType.REJECTED, order, order.created_ts, reason=reason)]
        self.pending.append(Pending("NEW", order, self._arrival(order.created_ts)))
        return []

    # ---- market data ------------------------------------------------------------------------

    def on_tick(self, quote: Quote) -> list[ExecReport]:
        self.now = max(self.now, quote.ts) if self.now else quote.ts
        reports = self._settle_funding(quote)
        fresh: set[UUID] = set()
        reports += self._activate(quote, fresh)
        reports += self._match_resting(quote, fresh)
        self.last_quote[quote.symbol] = quote
        return reports

    def _activate(self, quote: Quote, fresh: set[UUID]) -> list[ExecReport]:
        due = [
            p for p in self.pending if p.order.symbol == quote.symbol and p.active_ts <= quote.ts
        ]
        if not due:
            return []
        self.dirty = True
        self.pending = [p for p in self.pending if p not in due]
        due.sort(key=lambda p: (p.active_ts, p.kind != "NEW"))
        reports: list[ExecReport] = []
        for item in due:
            if item.kind == "NEW":
                reports += self._go_live(item.order, quote, fresh)
            else:
                reports += self._cancel(item.order, quote)
        return reports

    def _go_live(self, order: Order, quote: Quote, fresh: set[UUID]) -> list[ExecReport]:
        inst = INSTRUMENTS[order.symbol]
        reports = [self._report(ExecType.ACK, order, quote.ts, leaves=order.qty)]
        leaves = order.qty
        if is_marketable(order.side, order.limit_price, quote):
            levels = take(
                order.side, order.qty, order.limit_price, quote, inst.tick_size, self.depth_levels
            )
            for level in levels:
                leaves -= level.size
                reports.append(self._fill(order, level, quote.ts, inst, maker=False, leaves=leaves))
        if leaves == 0:
            return reports
        if order.tif is TimeInForce.IOC or order.order_type is OrderType.MARKET:
            reports.append(
                self._report(ExecType.CANCELLED, order, quote.ts, reason="IOC remainder")
            )
            return reports
        if order.limit_price is None:  # unreachable: market orders are IOC
            return reports
        queue = initial_queue(order.side, order.limit_price, quote, inst.tick_size)
        self.resting[order.order_id] = Resting(order, leaves, queue)
        fresh.add(order.order_id)
        return reports

    def _cancel(self, order: Order, quote: Quote) -> list[ExecReport]:
        if self.resting.pop(order.order_id, None) is not None:
            return [self._report(ExecType.CANCELLED, order, quote.ts, reason="cancelled")]
        return [self._report(ExecType.CANCEL_REJECTED, order, quote.ts, reason="not working")]

    def _match_resting(self, quote: Quote, fresh: set[UUID]) -> list[ExecReport]:
        reports: list[ExecReport] = []
        for oid, rest in list(self.resting.items()):
            if rest.order.symbol != quote.symbol or oid in fresh:
                continue
            if rest.order.limit_price is None:
                continue
            step = passive_step(
                rest.order.side, rest.order.limit_price, rest.leaves, rest.queue_ahead, quote
            )
            rest.queue_ahead = step.queue_ahead
            if step.fill_qty == 0:
                continue
            self.dirty = True
            rest.leaves -= step.fill_qty
            inst = INSTRUMENTS[rest.order.symbol]
            level = Level(rest.order.limit_price, step.fill_qty)
            reports.append(
                self._fill(rest.order, level, quote.ts, inst, maker=True, leaves=rest.leaves)
            )
            if rest.leaves == 0:
                del self.resting[oid]
        return reports

    # ---- funding ----------------------------------------------------------------------------

    def _settle_funding(self, quote: Quote) -> list[ExecReport]:
        inst = INSTRUMENTS.get(quote.symbol)
        prev = self.last_quote.get(quote.symbol)
        if inst is None or inst.funding_interval_hours is None or prev is None:
            return []
        boundary = _last_boundary(quote.ts, inst.funding_interval_hours)
        if not (prev.ts < boundary <= quote.ts) or prev.funding_rate is None:
            return []
        reports = []
        for (sid, sym), qty in sorted(self.positions.items()):
            if sym != quote.symbol or qty == 0:
                continue
            payment = FundingPayment(
                funding_id=f"{sym}-{sid}-{boundary:%Y%m%dT%H%M}",
                strategy_id=sid,
                symbol=sym,
                position_qty=qty,
                mark_price=quote.mid,
                rate=prev.funding_rate,
                amount=funding_amount(qty, quote.mid, prev.funding_rate, inst),
                settlement_ts=boundary,
            )
            reports.append(
                ExecReport(
                    exec_type=ExecType.FUNDING,
                    ts=quote.ts,
                    strategy_id=sid,
                    symbol=sym,
                    funding=payment,
                )
            )
        return reports

    # ---- report builders --------------------------------------------------------------------

    def _fill(
        self,
        order: Order,
        level: Level,
        ts: datetime,
        inst: Instrument,
        *,
        maker: bool,
        leaves: int,
    ) -> ExecReport:
        n = self.fills_by_order.get(order.order_id, 0) + 1
        self.fills_by_order[order.order_id] = n
        key = (order.strategy_id, order.symbol)
        self.positions[key] = self.positions.get(key, 0) + order.side.sign * level.size
        return ExecReport(
            exec_type=ExecType.FILL,
            ts=ts,
            order_id=order.order_id,
            strategy_id=order.strategy_id,
            symbol=order.symbol,
            exec_id=f"{order.order_id}-{n}",
            side=order.side,
            qty=level.size,
            price=level.price,
            fee=inst.fee(level.size, level.price, maker=maker),
            liquidity=Liquidity.MAKER if maker else Liquidity.TAKER,
            leaves_qty=leaves,
            cum_qty=order.qty - leaves,
        )

    def _report(
        self,
        kind: ExecType,
        order: Order,
        ts: datetime,
        *,
        reason: str | None = None,
        leaves: int = 0,
    ) -> ExecReport:
        return ExecReport(
            exec_type=kind,
            ts=ts,
            order_id=order.order_id,
            strategy_id=order.strategy_id,
            symbol=order.symbol,
            side=order.side,
            reason=reason,
            leaves_qty=leaves,
        )


def _last_boundary(ts: datetime, hours: int) -> datetime:
    midnight = ts.replace(hour=0, minute=0, second=0, microsecond=0)
    elapsed = (ts - midnight).total_seconds()
    return midnight + timedelta(hours=hours * int(elapsed // (hours * 3600)))
