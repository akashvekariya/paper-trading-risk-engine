"""Pure pre-trade risk checks.

Each check takes the order, an immutable snapshot of desk state and the limits, and returns a
`CheckResult`. No I/O, no clocks, no globals: the gateway builds the snapshot, the checks decide.
That makes every limit unit-testable and lets the same code run in a backtest or a what-if tool.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from datetime import datetime
from decimal import Decimal

from desk.domain.enums import KillSwitchStatus, OrderType, RejectReason, Side
from desk.domain.instruments import INSTRUMENTS, Instrument
from desk.domain.models import OrderRequest, Quote
from desk.domain.risk import breaker, rate_limit
from desk.domain.risk.exposure import (
    Book,
    Covariance,
    gross_notional,
    net_notional,
    parametric_var,
    var_exposures,
)
from desk.domain.risk.limits import RiskLimits

BPS = Decimal(10_000)


@dataclass(frozen=True, slots=True)
class RiskContext:
    """Everything a check may look at, frozen at the moment the order arrives."""

    now_sim: datetime
    now_wall: float
    quotes: Mapping[str, Quote]
    sigma_1m: Mapping[str, float]  # one-minute return sigma per instrument
    covariance: Covariance
    strategy_books: Mapping[str, Book]  # this strategy, by symbol
    desk_books: Mapping[str, Book]  # all strategies, by symbol
    kill_switch: KillSwitchStatus = KillSwitchStatus.ARMED
    breaker: breaker.BreakerState = field(default_factory=breaker.BreakerState)
    rate: rate_limit.RateWindow = field(default_factory=rate_limit.RateWindow)

    @property
    def marks(self) -> dict[str, Decimal]:
        return {s: q.mid for s, q in self.quotes.items()}


@dataclass(frozen=True, slots=True)
class OrderView:
    """Derived facts about the order, computed once and shared by all checks."""

    req: OrderRequest
    instrument: Instrument | None
    ref_mid: Decimal | None
    band_bps: Decimal
    check_price: Decimal | None
    reduce_only: bool


@dataclass(frozen=True, slots=True)
class CheckResult:
    name: str
    passed: bool
    reason: RejectReason | None = None
    detail: str = ""
    metrics: Mapping[str, float] = field(default_factory=dict)


Check = Callable[[OrderView, RiskContext, RiskLimits], CheckResult]


def _ok(name: str, **metrics: float) -> CheckResult:
    return CheckResult(name=name, passed=True, metrics=metrics)


def _fail(name: str, reason: RejectReason, detail: str, **metrics: float) -> CheckResult:
    return CheckResult(name=name, passed=False, reason=reason, detail=detail, metrics=metrics)


def build_view(req: OrderRequest, ctx: RiskContext, limits: RiskLimits) -> OrderView:
    inst = INSTRUMENTS.get(req.symbol)
    quote = ctx.quotes.get(req.symbol)
    ref = quote.mid if quote is not None else None
    inst_limits = limits.instruments.get(req.symbol)
    band = Decimal(0)
    if inst_limits is not None:
        sigma_bps = Decimal(str(ctx.sigma_1m.get(req.symbol, 0.0))) * BPS
        band = max(
            inst_limits.fat_finger_bps, Decimal(str(inst_limits.fat_finger_sigmas)) * sigma_bps
        )
    if req.order_type is OrderType.LIMIT:
        check_price = req.limit_price
    elif ref is not None:  # market orders are collared at the edge of the band
        check_price = ref * (1 + req.side.sign * band / BPS)
    else:
        check_price = None
    book = ctx.strategy_books.get(req.symbol, Book())
    same_side_working = book.open_sell if req.side is Side.SELL else book.open_buy
    reduce_only = (book.qty * req.side.sign < 0) and (req.qty + same_side_working <= abs(book.qty))
    return OrderView(req, inst, ref, band, check_price, reduce_only)


def check_kill_switch(v: OrderView, ctx: RiskContext, limits: RiskLimits) -> CheckResult:
    if ctx.kill_switch.allows_new_risk or v.reduce_only:
        return _ok("kill_switch")
    return _fail(
        "kill_switch", RejectReason.KILL_SWITCH, f"kill switch {ctx.kill_switch}: reduce-only"
    )


def check_breaker(v: OrderView, ctx: RiskContext, limits: RiskLimits) -> CheckResult:
    if breaker.is_tripped(ctx.breaker, ctx.now_wall):
        left = (ctx.breaker.tripped_until or ctx.now_wall) - ctx.now_wall
        return _fail(
            "breaker", RejectReason.REJECT_STORM, f"reject storm: blocked {left:.1f}s more"
        )
    return _ok("breaker")


def check_rate(v: OrderView, ctx: RiskContext, limits: RiskLimits) -> CheckResult:
    cap = limits.for_strategy(v.req.strategy_id).max_orders_per_sec
    if rate_limit.would_allow(ctx.rate, ctx.now_wall, cap):
        return _ok("rate_limit")
    return _fail("rate_limit", RejectReason.RATE_LIMIT, f"more than {cap} orders/s")


def check_instrument(v: OrderView, ctx: RiskContext, limits: RiskLimits) -> CheckResult:
    if v.instrument is None or v.req.symbol not in limits.instruments:
        return _fail("instrument", RejectReason.UNKNOWN_INSTRUMENT, f"unknown {v.req.symbol}")
    price = v.req.limit_price
    if price is not None and not v.instrument.is_on_tick(price):
        return _fail(
            "instrument",
            RejectReason.INVALID_ORDER,
            f"price {price} not on tick {v.instrument.tick_size}",
        )
    return _ok("instrument")


def check_max_qty(v: OrderView, ctx: RiskContext, limits: RiskLimits) -> CheckResult:
    cap = limits.instruments[v.req.symbol].max_order_qty
    if v.req.qty <= cap:
        return _ok("max_order_qty", order_qty=v.req.qty)
    return _fail("max_order_qty", RejectReason.MAX_ORDER_QTY, f"qty {v.req.qty} > {cap}")


def check_stale_price(v: OrderView, ctx: RiskContext, limits: RiskLimits) -> CheckResult:
    quote = ctx.quotes.get(v.req.symbol)
    if quote is None:
        return _fail("stale_price", RejectReason.STALE_PRICE, "no reference price")
    age = (ctx.now_sim - quote.ts).total_seconds()
    max_age = limits.instruments[v.req.symbol].max_quote_age_s
    if age > max_age:
        return _fail("stale_price", RejectReason.STALE_PRICE, f"quote {age:.1f}s old > {max_age}s")
    return _ok("stale_price", quote_age_s=age)


def check_fat_finger(v: OrderView, ctx: RiskContext, limits: RiskLimits) -> CheckResult:
    if v.req.order_type is OrderType.MARKET or v.req.limit_price is None or v.ref_mid is None:
        return _ok("fat_finger", band_bps=float(v.band_bps))
    dev = abs(v.req.limit_price - v.ref_mid) / v.ref_mid * BPS
    metrics = {"deviation_bps": float(dev), "band_bps": float(v.band_bps)}
    if dev <= v.band_bps:
        return _ok("fat_finger", **metrics)
    return _fail(
        "fat_finger",
        RejectReason.FAT_FINGER,
        f"price {v.req.limit_price} is {dev:.0f}bps from mid {v.ref_mid} (band {v.band_bps:.0f})",
        **metrics,
    )


def check_max_notional(v: OrderView, ctx: RiskContext, limits: RiskLimits) -> CheckResult:
    if v.instrument is None or v.check_price is None:
        return _fail("max_order_notional", RejectReason.INVALID_ORDER, "cannot price the order")
    notional = v.instrument.notional(v.req.qty, v.check_price)
    cap = limits.instruments[v.req.symbol].max_order_notional
    if notional <= cap:
        return _ok("max_order_notional", order_notional=float(notional))
    return _fail(
        "max_order_notional",
        RejectReason.MAX_ORDER_NOTIONAL,
        f"notional {notional:.0f} > {cap}",
        order_notional=float(notional),
    )


def check_position(v: OrderView, ctx: RiskContext, limits: RiskLimits) -> CheckResult:
    if v.reduce_only:
        return _ok("position_limit")
    sym, side, qty = v.req.symbol, v.req.side, v.req.qty
    strat_after = ctx.strategy_books.get(sym, Book()).with_order(side, qty).worst_abs
    desk_after = ctx.desk_books.get(sym, Book()).with_order(side, qty).worst_abs
    strat_cap = limits.position_limit(v.req.strategy_id, sym)
    desk_cap = limits.instruments[sym].max_position
    metrics = {"strategy_position_after": strat_after, "desk_position_after": desk_after}
    if strat_after > strat_cap:
        return _fail(
            "position_limit",
            RejectReason.POSITION_LIMIT,
            f"strategy worst-case position {strat_after} > {strat_cap}",
            **metrics,
        )
    if desk_after > desk_cap:
        return _fail(
            "position_limit",
            RejectReason.POSITION_LIMIT,
            f"desk worst-case position {desk_after} > {desk_cap}",
            **metrics,
        )
    return _ok("position_limit", **metrics)


def _after(books: Mapping[str, Book], v: OrderView) -> dict[str, Book]:
    out = dict(books)
    out[v.req.symbol] = out.get(v.req.symbol, Book()).with_order(v.req.side, v.req.qty)
    return out


def _limit_check(
    *,
    name: str,
    reason: RejectReason,
    measure: Callable[[Mapping[str, Book]], Decimal],
    v: OrderView,
    ctx: RiskContext,
    caps: tuple[Decimal, Decimal],
) -> CheckResult:
    if v.reduce_only:
        return _ok(name)
    strat = measure(_after(ctx.strategy_books, v))
    desk = measure(_after(ctx.desk_books, v))
    metrics = {
        f"strategy_{name}": float(strat),
        f"desk_{name}": float(desk),
        f"desk_{name}_util": float(desk / caps[1]),
    }
    for scope, value, cap in (("strategy", strat, caps[0]), ("desk", desk, caps[1])):
        if value > cap:
            return _fail(name, reason, f"{scope} {name} {value:.0f} > {cap}", **metrics)
    return _ok(name, **metrics)


def check_gross(v: OrderView, ctx: RiskContext, limits: RiskLimits) -> CheckResult:
    marks = ctx.marks
    caps = (
        limits.for_strategy(v.req.strategy_id).max_gross_notional,
        limits.desk.max_gross_notional,
    )
    return _limit_check(
        name="gross",
        reason=RejectReason.GROSS_EXPOSURE,
        measure=lambda b: gross_notional(b, marks),
        v=v,
        ctx=ctx,
        caps=caps,
    )


def check_net(v: OrderView, ctx: RiskContext, limits: RiskLimits) -> CheckResult:
    marks = ctx.marks
    caps = (limits.for_strategy(v.req.strategy_id).max_net_notional, limits.desk.max_net_notional)
    return _limit_check(
        name="net",
        reason=RejectReason.NET_EXPOSURE,
        measure=lambda b: net_notional(b, marks),
        v=v,
        ctx=ctx,
        caps=caps,
    )


def check_var(v: OrderView, ctx: RiskContext, limits: RiskLimits) -> CheckResult:
    marks, conf = ctx.marks, limits.desk.var_confidence

    def measure(books: Mapping[str, Book]) -> Decimal:
        exposures = var_exposures(books, marks, v.req.symbol, v.req.side)
        return Decimal(str(round(parametric_var(exposures, ctx.covariance, conf), 2)))

    caps = (limits.for_strategy(v.req.strategy_id).var_limit, limits.desk.var_limit)
    return _limit_check(
        name="var", reason=RejectReason.VAR_LIMIT, measure=measure, v=v, ctx=ctx, caps=caps
    )


# Order matters: cheap, state-free checks first; anything needing a valid instrument and a fresh
# reference price only after those are established.
CHECKS: tuple[Check, ...] = (
    check_kill_switch,
    check_breaker,
    check_rate,
    check_instrument,
    check_max_qty,
    check_stale_price,
    check_fat_finger,
    check_max_notional,
    check_position,
    check_gross,
    check_net,
    check_var,
)
