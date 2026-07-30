from __future__ import annotations

from dataclasses import replace
from datetime import timedelta
from decimal import Decimal

import pytest

from desk.domain.enums import KillSwitchStatus, OrderType, RejectReason, Side, TimeInForce
from desk.domain.models import OrderRequest
from desk.domain.risk.breaker import BreakerState
from desk.domain.risk.checks import RiskContext
from desk.domain.risk.engine import evaluate
from desk.domain.risk.exposure import Book, Covariance
from desk.domain.risk.limits import RiskLimits
from desk.domain.risk.rate_limit import RateWindow
from desk.domain.vol import cov_from_vols_corr
from tests.factories import T0, make_quote

SYMS = ("FUTA", "FUTB", "PERPX", "ETFX")
VOLS = (0.02, 0.027, 0.04, 0.012)
CORR = (
    (1.0, 0.75, 0.4, 0.85),
    (0.75, 1.0, 0.3, 0.65),
    (0.4, 0.3, 1.0, 0.35),
    (0.85, 0.65, 0.35, 1.0),
)
QUOTES = {
    "FUTA": make_quote("FUTA", "4999.75", "5000.25"),
    "FUTB": make_quote("FUTB", "1999.9", "2000.1"),
    "PERPX": make_quote("PERPX", "59999.5", "60000.5"),
    "ETFX": make_quote("ETFX", "99.99", "100.01"),
}


def ctx(**overrides: object) -> RiskContext:
    base = RiskContext(
        now_sim=T0,
        now_wall=1000.0,
        quotes=QUOTES,
        sigma_1m=dict.fromkeys(SYMS, 0.0005),
        covariance=Covariance(SYMS, cov_from_vols_corr(VOLS, CORR)),
        strategy_books={},
        desk_books={},
    )
    return replace(base, **overrides)  # type: ignore[arg-type]


def req(
    symbol: str = "FUTA",
    qty: int = 1,
    price: str | None = "5000.25",
    side: Side = Side.BUY,
    strategy: str = "manual",
    order_type: OrderType = OrderType.LIMIT,
) -> OrderRequest:
    return OrderRequest(
        client_order_id="c1",
        strategy_id=strategy,
        symbol=symbol,
        side=side,
        qty=qty,
        order_type=order_type,
        limit_price=Decimal(price) if price else None,
        tif=TimeInForce.IOC if order_type is OrderType.MARKET else TimeInForce.GTC,
    )


def test_small_order_passes_all_checks(limits: RiskLimits) -> None:
    decision = evaluate(req(), ctx(), limits)
    assert decision.accepted, decision.detail
    assert decision.arrival_mid == Decimal("5000")
    assert len(decision.checks) == 12
    assert "desk_var" in decision.metrics


@pytest.mark.parametrize(
    ("order", "reason"),
    [
        (req(qty=25), RejectReason.MAX_ORDER_QTY),
        (req(qty=18), RejectReason.MAX_ORDER_NOTIONAL),
        (req(price="5250.00"), RejectReason.FAT_FINGER),
        (req(price="5000.10"), RejectReason.INVALID_ORDER),
        (req(symbol="NOPE"), RejectReason.UNKNOWN_INSTRUMENT),
        (req(qty=12), RejectReason.POSITION_LIMIT),
        (req(qty=9), RejectReason.GROSS_EXPOSURE),
        (req(qty=5), RejectReason.NET_EXPOSURE),
        (req("PERPX", 1500, "60000.5"), RejectReason.VAR_LIMIT),
    ],
)
def test_each_limit_rejects_with_its_reason(
    limits: RiskLimits, order: OrderRequest, reason: RejectReason
) -> None:
    decision = evaluate(order, ctx(), limits)
    assert not decision.accepted
    assert decision.reason is reason, decision.detail


def test_stale_and_missing_quotes_are_rejected(limits: RiskLimits) -> None:
    stale = ctx(now_sim=T0 + timedelta(seconds=6))
    assert evaluate(req(), stale, limits).reason is RejectReason.STALE_PRICE
    missing = ctx(quotes={k: v for k, v in QUOTES.items() if k != "FUTA"})
    assert evaluate(req(), missing, limits).reason is RejectReason.STALE_PRICE


def test_fat_finger_band_widens_with_volatility(limits: RiskLimits) -> None:
    order = req(price="5070.00")  # 140 bps through the mid
    assert evaluate(order, ctx(), limits).reason is RejectReason.FAT_FINGER
    stressed = ctx(sigma_1m=dict.fromkeys(SYMS, 0.002))  # 8 sigma = 160 bps
    decision = evaluate(order, stressed, limits)
    assert decision.reason is not RejectReason.FAT_FINGER
    assert decision.metrics["band_bps"] == pytest.approx(160)


def test_market_order_is_collared_for_notional(limits: RiskLimits) -> None:
    decision = evaluate(req(qty=1, price=None, order_type=OrderType.MARKET), ctx(), limits)
    assert decision.accepted
    assert decision.metrics["order_notional"] == pytest.approx(5000 * 1.01 * 50)


def test_kill_switch_blocks_new_risk_but_allows_reductions(limits: RiskLimits) -> None:
    halted = ctx(kill_switch=KillSwitchStatus.COOLDOWN)
    assert evaluate(req(), halted, limits).reason is RejectReason.KILL_SWITCH
    long_book = {"FUTA": Book(qty=3)}
    reducing = ctx(
        kill_switch=KillSwitchStatus.COOLDOWN, strategy_books=long_book, desk_books=long_book
    )
    sell = req(side=Side.SELL, qty=2, price="4999.75")
    decision = evaluate(sell, reducing, limits)
    assert decision.accepted and decision.reduce_only
    flip = req(side=Side.SELL, qty=4, price="4999.75")
    assert evaluate(flip, reducing, limits).reason is RejectReason.KILL_SWITCH


def test_reduce_only_counts_working_orders(limits: RiskLimits) -> None:
    book = {"FUTA": Book(qty=3, open_sell=2)}
    halted = ctx(kill_switch=KillSwitchStatus.MANUAL, strategy_books=book, desk_books=book)
    assert evaluate(req(side=Side.SELL, qty=2, price="4999.75"), halted, limits).reason is (
        RejectReason.KILL_SWITCH
    )


def test_breaker_and_rate_limit(limits: RiskLimits) -> None:
    tripped = ctx(breaker=BreakerState(tripped_until=1010.0))
    assert evaluate(req(), tripped, limits).reason is RejectReason.REJECT_STORM
    busy = ctx(rate=RateWindow(times=(999.5,)))  # manual book allows 1 order/s
    assert evaluate(req(), busy, limits).reason is RejectReason.RATE_LIMIT
    assert evaluate(req(), ctx(rate=RateWindow(times=(998.9,))), limits).accepted


def test_worst_case_includes_working_orders(limits: RiskLimits) -> None:
    book = {"FUTA": Book(qty=5, open_buy=4)}
    decision = evaluate(req(qty=2), ctx(strategy_books=book, desk_books=book), limits)
    assert decision.reason is RejectReason.POSITION_LIMIT
    assert decision.metrics["strategy_position_after"] == 11


def test_desk_level_limit_binds_across_strategies(limits: RiskLimits) -> None:
    desk = {"FUTA": Book(qty=25)}
    order = req(qty=6, strategy="mr_spread", price="5000.25")
    decision = evaluate(order, ctx(desk_books=desk), limits)
    assert decision.reason is RejectReason.POSITION_LIMIT
    assert "desk" in decision.detail


def test_reducing_order_skips_exposure_limits(limits: RiskLimits) -> None:
    # A book already over its gross limit (e.g. after limits were tightened) can still reduce.
    book = {"FUTA": Book(qty=9)}
    sell = req(side=Side.SELL, qty=1, price="4999.75")
    assert evaluate(sell, ctx(strategy_books=book, desk_books=book), limits).accepted


def test_var_check_uses_correlation(limits: RiskLimits) -> None:
    # Long FUTA hedged with short FUTB carries less VaR than the same gross outright.
    hedge = {"FUTB": Book(qty=-100)}
    order = req(qty=12, strategy="trend_vt", price="5000.25", symbol="FUTA")
    hedged = evaluate(order, ctx(strategy_books=hedge, desk_books=hedge), limits)
    outright = {"FUTB": Book(qty=100)}
    stacked = evaluate(order, ctx(strategy_books=outright, desk_books=outright), limits)
    assert hedged.metrics["desk_var"] < stacked.metrics["desk_var"]
