"""HTTP routes. Thin: validate, call DeskService, map domain errors to status codes."""

from __future__ import annotations

from decimal import Decimal
from typing import Annotated, Any
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Query, Request, Response, status

from desk.domain.instruments import get_instrument
from desk.domain.models import OrderRequest
from desk.domain.positions import position_pnl
from desk.gateway.schemas import (
    BookOut,
    KillSwitchIn,
    KillSwitchOut,
    OrderOut,
    PnlOut,
    PositionOut,
    QuoteOut,
)
from desk.gateway.service import (
    DeskService,
    IdempotencyConflictError,
    OrderNotCancellableError,
    OrderNotFoundError,
)

router = APIRouter()


def get_service(request: Request) -> DeskService:
    service: DeskService = request.app.state.service
    return service


Service = Annotated[DeskService, Depends(get_service)]


@router.get("/healthz", tags=["ops"])
async def healthz(service: Service) -> dict[str, Any]:
    return {"status": "ok", "sim_ts": service.market.now}


@router.post("/orders", status_code=status.HTTP_201_CREATED, tags=["orders"])
async def place_order(req: OrderRequest, service: Service, response: Response) -> OrderOut:
    """Place an order. Risk rejects are recorded orders with status REJECTED (still 201).
    Re-sending the same client_order_id returns the original order with `duplicate: true`."""
    try:
        result = await service.submit(req)
    except IdempotencyConflictError as exc:
        raise HTTPException(status.HTTP_409_CONFLICT, str(exc)) from exc
    if result.duplicate:
        response.status_code = status.HTTP_200_OK
    return OrderOut.of(result.order, duplicate=result.duplicate, decision=result.decision)


@router.get("/orders", tags=["orders"])
async def list_orders(
    service: Service,
    strategy_id: str | None = None,
    open_only: Annotated[bool, Query(alias="open")] = False,
    limit: Annotated[int, Query(ge=1, le=1000)] = 100,
) -> list[OrderOut]:
    if open_only:
        orders = [
            o
            for o in service.state.open_orders.values()
            if strategy_id is None or o.strategy_id == strategy_id
        ][:limit]
    else:
        orders = await service.repo.list_orders(
            strategy_id=strategy_id, open_only=False, limit=limit
        )
    return [OrderOut.of(o) for o in orders]


@router.get("/orders/{order_id}", tags=["orders"])
async def get_order(order_id: UUID, service: Service) -> OrderOut:
    try:
        return OrderOut.of(await service.get_order(order_id))
    except OrderNotFoundError as exc:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "order not found") from exc


@router.post("/orders/{order_id}/cancel", status_code=status.HTTP_202_ACCEPTED, tags=["orders"])
async def cancel_order(order_id: UUID, service: Service) -> OrderOut:
    """Request a cancel. The order becomes CANCELLED when the venue confirms."""
    try:
        return OrderOut.of(await service.cancel(order_id))
    except OrderNotFoundError as exc:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "order not found") from exc
    except OrderNotCancellableError as exc:
        raise HTTPException(status.HTTP_409_CONFLICT, str(exc)) from exc


@router.get("/positions", tags=["positions"])
async def positions(service: Service, strategy_id: str | None = None) -> list[PositionOut]:
    marks = service.market.mids()
    out = []
    for (sid, sym), pos in sorted(service.state.positions.items()):
        if strategy_id is not None and sid != strategy_id:
            continue
        mark = marks.get(sym)
        pnl = position_pnl(pos, mark)
        mult = get_instrument(sym).multiplier
        notional = pos.qty * mark * mult if mark is not None else Decimal(0)
        out.append(
            PositionOut(
                strategy_id=sid,
                symbol=sym,
                qty=pos.qty,
                avg_price=pos.avg_price,
                mark=mark,
                notional=notional,
                realized_pnl=pnl.realized,
                unrealized_pnl=pnl.unrealized,
                fees=pnl.fees,
                funding=pnl.funding,
                total_pnl=pnl.total,
            )
        )
    return out


@router.get("/pnl", tags=["positions"])
async def pnl(service: Service) -> PnlOut:
    snap = service.current_snapshot()
    desk = snap.books[0]
    return PnlOut(
        sim_ts=snap.sim_ts,
        equity=desk.equity,
        peak_equity=desk.peak_equity,
        drawdown=desk.drawdown,
        kill_switch=desk.kill_switch,
        covariance=desk.cov_source,
        books=[BookOut.model_validate(b, from_attributes=True) for b in snap.books],
    )


@router.get("/risk/killswitch", tags=["risk"])
async def get_kill_switch(service: Service) -> KillSwitchOut:
    return KillSwitchOut.of(service.kill_switch_state())


@router.post("/risk/killswitch", tags=["risk"])
async def set_kill_switch(body: KillSwitchIn, service: Service) -> KillSwitchOut:
    """Engage (reduce-only, open orders cancelled) or release the desk kill switch."""
    if body.action == "engage":
        state = await service.engage_kill_switch(body.reason or "operator engaged")
    else:
        state = await service.release_kill_switch(body.reason or "operator released")
    return KillSwitchOut.of(state)


@router.get("/risk/limits", tags=["risk"])
async def risk_limits(service: Service) -> dict[str, Any]:
    return service.limits.model_dump(mode="json")


@router.get("/risk/events", tags=["risk"])
async def risk_events(
    service: Service,
    rejects_only: bool = True,
    limit: Annotated[int, Query(ge=1, le=500)] = 50,
) -> list[dict[str, Any]]:
    return await service.repo.list_risk_events(rejects_only=rejects_only, limit=limit)


@router.get("/marketdata", tags=["marketdata"])
async def marketdata(service: Service) -> list[QuoteOut]:
    return [
        QuoteOut(
            symbol=q.symbol,
            ts=q.ts,
            bid=q.bid,
            ask=q.ask,
            mid=q.mid,
            bid_size=q.bid_size,
            ask_size=q.ask_size,
            regime=q.regime.value,
            funding_rate=q.funding_rate,
        )
        for q in sorted(service.market.quotes.values(), key=lambda q: q.symbol)
    ]
