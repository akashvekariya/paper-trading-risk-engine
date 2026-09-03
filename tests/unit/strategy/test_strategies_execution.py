from __future__ import annotations

import math
from datetime import UTC, datetime, timedelta
from decimal import Decimal

from desk.domain.enums import Side, TimeInForce
from desk.strategy.engine import StrategyEngine, client_order_id, is_decision_time
from desk.strategy.execution import WorkingOrder, clip_qty, plan_orders, reduce_only
from desk.strategy.strategies import MRParams, SpreadMeanReversion, TrendParams, TrendVolTarget
from tests.factories import make_quote

QUOTES = {
    "FUTA": make_quote("FUTA", "4999.75", "5000.25"),
    "FUTB": make_quote("FUTB", "1999.9", "2000.1"),
    "ETFX": make_quote("ETFX", "99.99", "100.01"),
}


def test_mr_goes_long_spread_when_futb_is_cheap() -> None:
    mr = SpreadMeanReversion(MRParams(min_obs=5))
    for i in range(60):
        wiggle = 0.0002 * math.sin(i)
        mr.on_sample({"FUTA": 5000.0, "FUTB": 2000.0 * math.exp(wiggle)})
    for _ in range(3):
        mr.on_sample({"FUTA": 5000.0, "FUTB": 2000.0 * math.exp(-0.004)})
    assert mr.z < -2
    targets = mr.targets({"FUTA": 5000.0, "FUTB": 2000.0})
    assert targets["FUTB"] > 0 > targets["FUTA"]
    notional_a = -targets["FUTA"] * 5000 * 50
    notional_b = targets["FUTB"] * 2000 * 20
    assert abs(notional_a - notional_b) / notional_b < 0.15  # roughly dollar-neutral


def test_strategies_stay_flat_until_warm() -> None:
    mr = SpreadMeanReversion()
    trend = TrendVolTarget()
    mids = {"FUTA": 5000.0, "FUTB": 2000.0, "PERPX": 60000.0, "ETFX": 100.0}
    mr.on_sample(mids)
    trend.on_sample(mids)
    assert set(mr.targets(mids).values()) == {0}
    assert set(trend.targets(mids).values()) == {0}


def test_trend_follows_a_rally_and_sizes_by_vol() -> None:
    trend = TrendVolTarget(TrendParams(min_obs=10))
    price = 100.0
    for i in range(200):
        price *= math.exp(0.0004 + 0.0003 * (-1) ** i)
        trend.on_sample({"PERPX": 60000.0 * price / 100, "ETFX": price})
    assert trend.fraction("ETFX") > 0.5
    targets = trend.targets({"PERPX": 60000.0 * price / 100, "ETFX": price})
    assert targets["ETFX"] > 0
    assert targets["PERPX"] > 0


def test_reduce_only_clamps_targets() -> None:
    clamped = reduce_only({"A": 10, "B": -5, "C": 4, "D": -20}, {"A": 4, "B": 3, "C": 0, "D": -8})
    assert clamped == {"A": 4, "B": 0, "C": 0, "D": -8}


def test_plan_aggressive_crosses_spread_with_ioc_and_clips() -> None:
    plan = plan_orders({"FUTA": -10, "FUTB": 30}, {}, [], QUOTES, passive=False)
    by_sym = {o.symbol: o for o in plan.orders}
    assert by_sym["FUTA"].side is Side.SELL
    assert by_sym["FUTA"].limit_price == Decimal("4999.75")
    assert by_sym["FUTA"].qty == 4  # $1M clip / $250k per contract
    assert by_sym["FUTB"].limit_price == Decimal("2000.1")
    assert by_sym["FUTB"].tif is TimeInForce.IOC
    assert clip_qty("ETFX", Decimal("100"), 1_000_000) == 10_000


def test_plan_passive_keeps_queue_and_respects_band() -> None:
    keep = WorkingOrder("o1", "ETFX", Side.BUY, Decimal("99.99"), 500)
    plan = plan_orders({"ETFX": 1500}, {"ETFX": 1000}, [keep], QUOTES, passive=True)
    assert plan.cancels == ()
    assert plan.orders == ()
    moved = WorkingOrder("o2", "ETFX", Side.BUY, Decimal("99.98"), 500)
    plan = plan_orders({"ETFX": 1500}, {"ETFX": 1000}, [moved], QUOTES, passive=True)
    assert plan.cancels == ("o2",)
    assert plan.orders == ()  # no stacking: replace once the venue confirms the cancel
    in_flight = WorkingOrder("o2", "ETFX", Side.BUY, Decimal("99.98"), 500, cancel_requested=True)
    plan = plan_orders({"ETFX": 1500}, {"ETFX": 1000}, [in_flight], QUOTES, passive=True)
    assert plan == plan_orders({"ETFX": 1500}, {"ETFX": 1000}, [in_flight], QUOTES, passive=True)
    assert plan.orders == ()
    plan = plan_orders({"ETFX": 1500}, {"ETFX": 1000}, [], QUOTES, passive=True)
    assert plan.orders[0].limit_price == Decimal("99.99")
    tiny = plan_orders({"ETFX": 1050}, {"ETFX": 1000}, [keep], QUOTES, passive=True)
    assert tiny.cancels == ("o1",)  # inside the no-trade band: stop working
    assert tiny.orders == ()


def test_engine_decides_on_grid_once_all_symbols_quoted() -> None:
    engine = StrategyEngine([SpreadMeanReversion()], interval_s=10)
    t = datetime(2026, 3, 2, 8, 0, 10, tzinfo=UTC)
    assert is_decision_time(t, 10)
    assert not is_decision_time(t + timedelta(seconds=1), 10)
    assert engine.on_quote(make_quote("FUTA", "4999.75", "5000.25", ts=t)) is None
    decision = engine.on_quote(make_quote("FUTB", "1999.9", "2000.1", ts=t))
    assert decision is not None
    assert decision.mids == {"FUTA": 5000.0, "FUTB": 2000.0}
    assert engine.on_quote(make_quote("FUTB", "1999.9", "2000.1", ts=t)) is None  # once
    assert client_order_id("mr", "FUTA", t) == "mr-FUTA-20260302T080010"


def test_engine_counts_pending_cancels_in_reduce_only_mode() -> None:
    from desk.strategy.engine import Decision

    trend = TrendVolTarget(TrendParams(min_obs=1))
    engine = StrategyEngine([trend], interval_s=10)
    engine.quotes = dict(QUOTES) | {"PERPX": make_quote("PERPX", "59999.5", "60000.5")}
    for _ in range(3):
        trend.on_sample({"PERPX": 60000.0, "ETFX": 100.0})
    pending = WorkingOrder("w1", "ETFX", Side.SELL, Decimal("100.01"), 300, cancel_requested=True)
    decision = Decision(datetime(2026, 3, 2, 8, tzinfo=UTC), {"PERPX": 60000.0, "ETFX": 100.0})
    plan = engine.plan(trend, decision, {"ETFX": 1000}, [pending], allows_new_risk=False)
    assert not [o for o in plan.orders if o.symbol == "ETFX"]  # wait for the cancel
    plan = engine.plan(trend, decision, {"ETFX": 1000}, [], allows_new_risk=False)
    sells = [o for o in plan.orders if o.symbol == "ETFX"]
    assert sells
    assert sells[0].side is Side.SELL
    assert sells[0].qty == 1000  # flatten: the trend signal is flat
    assert sells[0].tif is TimeInForce.IOC  # de-risking crosses the spread ...
    assert sells[0].limit_price == Decimal("99.74")  # ... with 25 bps of room below the bid


def test_backoff_parses_breaker_reason() -> None:
    from desk.strategy.service import backoff_seconds

    assert backoff_seconds("reject storm: blocked 12.5s more") == 12.5
    assert backoff_seconds(None) == 30.0


def test_conflation_feeds_every_quote_but_acts_on_the_latest_decision() -> None:
    from desk.strategy.service import conflate

    mr = SpreadMeanReversion()
    engine = StrategyEngine([mr], interval_s=10)
    t = datetime(2026, 3, 2, 8, 0, 0, tzinfo=UTC)
    batch = []
    for step in (0, 10, 20):
        for sym, bid, ask in (("FUTA", "4999.75", "5000.25"), ("FUTB", "1999.9", "2000.1")):
            quote = make_quote(sym, bid, ask, ts=t + timedelta(seconds=step))
            batch.append({"type": "QUOTE", "json": quote.model_dump_json()})
    latest = conflate(engine, batch)
    assert latest is not None
    assert latest.ts == t + timedelta(seconds=20)
    assert mr.n == 3  # every decision instant still updated the signal


async def test_decision_survives_gateway_errors_and_conflicts() -> None:
    import httpx

    from desk.strategy.client import GatewayClient
    from desk.strategy.engine import Decision
    from desk.strategy.service import execute_decision

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/risk/killswitch":
            return httpx.Response(200, json={"allows_new_risk": True})
        if request.url.path == "/positions":
            return httpx.Response(200, json=[])
        if request.url.path == "/orders" and request.method == "GET":
            return httpx.Response(200, json=[])
        if request.url.path == "/orders":
            return httpx.Response(409, json={"detail": "conflict"})
        return httpx.Response(503)

    trend = TrendVolTarget(TrendParams(min_obs=1))
    engine = StrategyEngine([trend], interval_s=10)
    engine.quotes = dict(QUOTES) | {"PERPX": make_quote("PERPX", "59999.5", "60000.5")}
    price = 100.0
    for i in range(40):
        price *= math.exp(0.001 + 0.0005 * (-1) ** i)
        trend.on_sample({"PERPX": 60000.0, "ETFX": price})
    client = GatewayClient("http://gateway", retries=1)
    client._http = httpx.AsyncClient(
        base_url="http://gateway", transport=httpx.MockTransport(handler)
    )
    decision = Decision(datetime(2026, 3, 2, 8, tzinfo=UTC), {"PERPX": 60000.0, "ETFX": price})
    await execute_decision(engine, client, decision)  # 409 on place: logged, not raised

    def down(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("gateway down")

    client._http = httpx.AsyncClient(base_url="http://gateway", transport=httpx.MockTransport(down))
    await execute_decision(engine, client, decision)  # unreachable gateway: decision skipped
    await client.close()
