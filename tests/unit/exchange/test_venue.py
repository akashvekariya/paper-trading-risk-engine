from __future__ import annotations

from datetime import timedelta
from decimal import Decimal

from desk.domain.enums import ExecType, Liquidity, OrderType, Side, TimeInForce
from desk.exchange import state_store
from desk.exchange.venue import Venue
from tests.factories import T0, make_order, make_quote


def venue() -> Venue:
    return Venue(latency_s=0.5, jitter_s=0.0, depth_levels=3, seed=1)


def kinds(reports: list) -> list[str]:
    return [r.exec_type.value for r in reports]


def test_order_goes_live_only_after_latency() -> None:
    v = venue()
    v.on_tick(make_quote(seconds=0))
    o = make_order(qty=10, limit_price="100.01", tif=TimeInForce.IOC)
    assert v.on_request("NEW", o) == []
    assert v.on_tick(make_quote(seconds=0)) == []  # same instant: still in flight
    reports = v.on_tick(make_quote(seconds=1))
    assert kinds(reports) == ["ACK", "FILL"]
    fill = reports[1]
    assert fill.liquidity is Liquidity.TAKER
    assert fill.price == Decimal("100.01")
    assert fill.fee == Decimal("0.030003")  # 0.30 bps taker on 1000.10
    assert v.positions[("s1", "ETFX")] == 10


def test_ioc_remainder_is_cancelled_and_market_walks_book() -> None:
    v = venue()
    big = make_order(qty=1000, limit_price="100.01", tif=TimeInForce.IOC)
    v.on_request("NEW", big)
    reports = v.on_tick(make_quote(size=100, seconds=1))
    assert kinds(reports) == ["ACK", "FILL", "CANCELLED"]
    mkt = make_order(qty=200, limit_price=None, order_type=OrderType.MARKET, tif=TimeInForce.IOC)
    v.on_request("NEW", mkt)
    reports = v.on_tick(make_quote(size=100, seconds=2))
    assert [r.price for r in reports if r.exec_type is ExecType.FILL] == [
        Decimal("100.01"),
        Decimal("100.02"),
    ]


def test_passive_order_rests_queues_and_fills_as_maker() -> None:
    v = venue()
    o = make_order(qty=50, limit_price="99.99")
    v.on_request("NEW", o)
    assert kinds(v.on_tick(make_quote(size=100, seconds=1))) == ["ACK"]
    assert o.order_id in v.resting
    assert v.on_tick(make_quote(size=100, sell_volume=80, seconds=2)) == []
    reports = v.on_tick(make_quote(size=100, sell_volume=60, seconds=3))
    assert kinds(reports) == ["FILL"]
    assert reports[0].qty == 40
    assert reports[0].liquidity is Liquidity.MAKER
    assert reports[0].fee < 0  # maker rebate


def test_cancel_paths() -> None:
    v = venue()
    o = make_order(qty=5, limit_price="99.50")
    v.on_request("NEW", o)
    v.on_tick(make_quote(seconds=1))
    v.on_request("CANCEL", o)
    assert kinds(v.on_tick(make_quote(seconds=2))) == ["CANCELLED"]
    v.on_request("CANCEL", o)  # already gone
    assert kinds(v.on_tick(make_quote(seconds=3))) == ["CANCEL_REJECTED"]
    early = make_order(qty=5, limit_price="99.50")
    v.on_request("NEW", early)
    v.on_request("CANCEL", early)  # cancel races the new: the new still goes first
    assert kinds(v.on_tick(make_quote(seconds=4))) == ["ACK", "CANCELLED"]


def test_duplicate_new_is_ignored_and_bad_orders_rejected() -> None:
    v = venue()
    o = make_order(qty=5, limit_price="100.01", tif=TimeInForce.IOC)
    v.on_request("NEW", o)
    assert v.on_request("NEW", o) == []
    assert len(v.pending) == 1
    bad = make_order(qty=5, limit_price="100.005")
    assert kinds(v.on_request("NEW", bad)) == ["REJECTED"]
    huge = make_order(qty=200_000, limit_price="100.01")
    assert v.on_request("NEW", huge)[0].reason == "exceeds venue max order size"


def test_funding_settles_at_boundary_for_open_positions() -> None:
    v = venue()
    o = make_order(
        qty=100, symbol="PERPX", limit_price="60000.5", tif=TimeInForce.IOC, side=Side.BUY
    )
    early = T0 - timedelta(seconds=120)
    o = o.model_copy(update={"created_ts": early, "updated_ts": early})
    v.on_tick(make_quote("PERPX", "59999.5", "60000.5", seconds=-120, funding_rate="0.0002"))
    v.on_request("NEW", o)
    v.on_tick(make_quote("PERPX", "59999.5", "60000.5", seconds=-119, funding_rate="0.0002"))
    assert v.positions[("s1", "PERPX")] == 100
    before = v.on_tick(make_quote("PERPX", "59999.5", "60000.5", seconds=-1, funding_rate="0.0002"))
    assert before == []
    reports = v.on_tick(make_quote("PERPX", "59999.5", "60000.5", seconds=0, funding_rate="0.0003"))
    assert kinds(reports) == ["FUNDING"]
    payment = reports[0].funding
    assert payment is not None
    assert payment.rate == Decimal("0.0002")  # the rate that fixed before the settlement
    assert payment.amount == Decimal("-12.00")  # long 100 * 0.01 * 60000 * 2bp, paid
    assert payment.funding_id.startswith("PERPX-s1-20260302T0800")


def test_state_snapshot_round_trip() -> None:
    v = venue()
    resting = make_order(qty=5, limit_price="99.50")
    v.on_request("NEW", resting)
    v.on_tick(make_quote(seconds=1))
    in_flight = make_order(qty=5, limit_price="99.40")
    v.on_request("NEW", in_flight)
    snap = state_store.snapshot(v)
    restored = venue()
    state_store.restore(
        restored, state_store.VenueSnapshot.model_validate_json(snap.model_dump_json()),
        {str(resting.order_id), str(in_flight.order_id)},
    )  # fmt: skip
    assert set(restored.resting) == {resting.order_id}
    assert [p.order.order_id for p in restored.pending] == [in_flight.order_id]
    assert restored.on_request("NEW", in_flight) == []  # still de-duplicated
