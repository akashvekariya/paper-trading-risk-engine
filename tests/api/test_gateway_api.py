"""API tests through FastAPI's TestClient. Venue reports are injected via the client's portal,
so they run on the same event loop as the app."""

from __future__ import annotations

from collections.abc import Iterator
from decimal import Decimal
from typing import Any

import pytest
from fastapi.testclient import TestClient

from desk import PROJECT_NAME, __version__
from desk.domain.risk.limits import RiskLimits
from desk.gateway.app import create_app
from desk.gateway.publisher import MemoryVenuePublisher
from desk.gateway.repository import MemoryRepository
from desk.gateway.service import DeskService
from tests.gateway_fixtures import FakeClock, ack, build_service, cancelled, fill, funding


@pytest.fixture
def clock() -> FakeClock:
    return FakeClock()


@pytest.fixture
def repo() -> MemoryRepository:
    return MemoryRepository()


@pytest.fixture
def publisher() -> MemoryVenuePublisher:
    return MemoryVenuePublisher()


@pytest.fixture
def service(
    limits: RiskLimits, repo: MemoryRepository, publisher: MemoryVenuePublisher, clock: FakeClock
) -> DeskService:
    return build_service(limits, repo=repo, publisher=publisher, clock=clock)


@pytest.fixture
def client(service: DeskService) -> Iterator[TestClient]:
    with TestClient(create_app(service=service)) as c:
        yield c


def order(cid: str, **kw: Any) -> dict[str, Any]:
    body = {
        "client_order_id": cid,
        "strategy_id": "api-test",
        "symbol": "ETFX",
        "side": "BUY",
        "qty": 100,
        "order_type": "LIMIT",
        "limit_price": "100.01",
        "tif": "GTC",
    }
    body.update(kw)
    return body


def test_place_order_accepted(client: TestClient, publisher: MemoryVenuePublisher) -> None:
    resp = client.post("/orders", json=order("a1"))
    assert resp.status_code == 201
    body = resp.json()
    assert body["status"] == "NEW"
    assert body["risk"]["accepted"] is True
    assert body["arrival_mid"] == "100.00"
    assert [kind for kind, _ in publisher.sent] == ["NEW"]


def test_idempotent_retry_returns_original(
    client: TestClient, publisher: MemoryVenuePublisher, repo: MemoryRepository
) -> None:
    first = client.post("/orders", json=order("dup-1")).json()
    again = client.post("/orders", json=order("dup-1"))
    assert again.status_code == 200
    assert again.json()["duplicate"] is True
    assert again.json()["order_id"] == first["order_id"]
    assert len(publisher.sent) == 1
    assert len(repo.orders) == 1


def test_same_client_id_different_order_conflicts(client: TestClient) -> None:
    client.post("/orders", json=order("dup-2"))
    resp = client.post("/orders", json=order("dup-2", qty=200))
    assert resp.status_code == 409


def test_validation_error_is_422(client: TestClient) -> None:
    resp = client.post("/orders", json=order("bad", limit_price=None))
    assert resp.status_code == 422


@pytest.mark.parametrize(
    ("overrides", "reason"),
    [
        ({"symbol": "FUTA", "qty": 25, "limit_price": "5000.25"}, "MAX_ORDER_QTY"),
        ({"symbol": "FUTA", "qty": 18, "limit_price": "5000.25"}, "MAX_ORDER_NOTIONAL"),
        ({"symbol": "FUTA", "qty": 1, "limit_price": "5250.00"}, "FAT_FINGER"),
        ({"symbol": "FUTA", "qty": 12, "limit_price": "5000.25"}, "POSITION_LIMIT"),
        ({"symbol": "FUTA", "qty": 9, "limit_price": "5000.25"}, "GROSS_EXPOSURE"),
        ({"symbol": "FUTA", "qty": 5, "limit_price": "5000.25"}, "NET_EXPOSURE"),
        ({"symbol": "PERPX", "qty": 1500, "limit_price": "60000.5"}, "VAR_LIMIT"),
        ({"symbol": "NOPE", "qty": 1, "limit_price": "1"}, "UNKNOWN_INSTRUMENT"),
    ],
)
def test_risk_rejects_are_recorded_orders(
    client: TestClient, overrides: dict[str, Any], reason: str
) -> None:
    resp = client.post("/orders", json=order("r1", strategy_id="manual", **overrides))
    assert resp.status_code == 201
    body = resp.json()
    assert body["status"] == "REJECTED"
    assert body["reject_reason"] == reason
    assert body["risk"]["accepted"] is False


def test_rate_limit_on_manual_book(client: TestClient, clock: FakeClock) -> None:
    ok = client.post("/orders", json=order("rl1", strategy_id="manual", qty=1)).json()
    assert ok["status"] == "NEW"
    second = client.post("/orders", json=order("rl2", strategy_id="manual", qty=1)).json()
    assert second["reject_reason"] == "RATE_LIMIT"
    clock.advance(1.1)
    third = client.post("/orders", json=order("rl3", strategy_id="manual", qty=1)).json()
    assert third["status"] == "NEW"


def test_reject_storm_trips_breaker(client: TestClient, repo: MemoryRepository) -> None:
    for i in range(8):
        bad = order(f"storm-{i}", symbol="FUTA", qty=25, limit_price="5000.25")
        assert client.post("/orders", json=bad).json()["status"] == "REJECTED"
    good = client.post("/orders", json=order("after-storm")).json()
    assert good["reject_reason"] == "REJECT_STORM"
    assert any(r.event == "BREAKER_TRIP" for r in repo.risk_events)


def test_cancel_flow(client: TestClient, publisher: MemoryVenuePublisher) -> None:
    placed = client.post("/orders", json=order("c1", limit_price="99.50")).json()
    oid = placed["order_id"]
    resp = client.post(f"/orders/{oid}/cancel")
    assert resp.status_code == 202
    assert resp.json()["cancel_requested"] is True
    assert [k for k, _ in publisher.sent] == ["NEW", "CANCEL"]
    service: DeskService = client.app.state.service  # type: ignore[attr-defined]
    client.portal.call(service.on_exec_report, cancelled(placed_uuid(placed)))
    assert client.get(f"/orders/{oid}").json()["status"] == "CANCELLED"
    assert client.post(f"/orders/{oid}/cancel").status_code == 409
    assert client.post("/orders/00000000-0000-0000-0000-000000000000/cancel").status_code == 404
    assert client.get("/orders/00000000-0000-0000-0000-000000000000").status_code == 404


def placed_uuid(body: dict[str, Any]) -> Any:
    from uuid import UUID

    return UUID(body["order_id"])


def test_fills_update_order_positions_and_pnl(client: TestClient) -> None:
    service: DeskService = client.app.state.service  # type: ignore[attr-defined]
    placed = client.post("/orders", json=order("f1")).json()
    oid = placed_uuid(placed)
    client.portal.call(service.on_exec_report, ack(oid))
    client.portal.call(service.on_exec_report, fill(oid, 40, "100.01", "x-1", fee="0.12"))
    client.portal.call(service.on_exec_report, fill(oid, 60, "100.00", "x-2", fee="0.18"))
    client.portal.call(service.on_exec_report, fill(oid, 60, "100.00", "x-2"))  # duplicate
    got = client.get(f"/orders/{oid}").json()
    assert got["status"] == "FILLED"
    assert got["avg_fill_price"] == "100.004"
    positions = client.get("/positions", params={"strategy_id": "api-test"}).json()
    assert positions[0]["qty"] == 100
    assert Decimal(positions[0]["fees"]) == Decimal("0.30")
    open_orders = client.get("/orders", params={"open": True}).json()
    assert open_orders == []
    pnl = client.get("/pnl").json()
    assert pnl["books"][0]["book"] == "DESK"
    assert float(pnl["books"][0]["gross_notional"]) == pytest.approx(10_000)


def test_kill_switch_engage_blocks_and_cancels(
    client: TestClient, publisher: MemoryVenuePublisher
) -> None:
    resting = client.post("/orders", json=order("k0", limit_price="99.50")).json()
    resp = client.post("/risk/killswitch", json={"action": "engage", "reason": "test"})
    assert resp.json()["status"] == "MANUAL"
    assert ("CANCEL", resting["order_id"]) in [(k, str(o.order_id)) for k, o in publisher.sent]
    blocked = client.post("/orders", json=order("k1")).json()
    assert blocked["reject_reason"] == "KILL_SWITCH"
    assert client.get("/risk/killswitch").json()["allows_new_risk"] is False
    released = client.post("/risk/killswitch", json={"action": "release"}).json()
    assert released["status"] == "ARMED"
    assert client.post("/orders", json=order("k2")).json()["status"] == "NEW"


def test_funding_report_updates_position(client: TestClient) -> None:
    service: DeskService = client.app.state.service  # type: ignore[attr-defined]
    client.portal.call(service.on_exec_report, funding("api-test", 100, "-0.60"))
    client.portal.call(service.on_exec_report, funding("api-test", 100, "-0.60"))  # duplicate
    pos = client.get("/positions").json()
    assert Decimal(pos[0]["funding"]) == Decimal("-0.60")


def test_read_endpoints(client: TestClient) -> None:
    assert client.get("/healthz").json()["status"] == "ok"
    assert client.get("/readyz").json()["market_data"] is True
    assert "desk" in client.get("/risk/limits").json()
    quotes = client.get("/marketdata").json()
    assert [q["symbol"] for q in quotes] == ["ETFX", "FUTA", "FUTB", "PERPX"]
    client.post("/orders", json=order("ev", symbol="FUTA", qty=25, limit_price="5000.25"))
    events = client.get("/risk/events").json()
    assert events[-1]["reason"] == "MAX_ORDER_QTY"
    listed = client.get("/orders", params={"strategy_id": "api-test"}).json()
    assert len(listed) == 1


def test_openapi_metadata(client: TestClient) -> None:
    info = client.get("/openapi.json").json()["info"]
    assert info["title"] == PROJECT_NAME
    assert info["version"] == __version__
