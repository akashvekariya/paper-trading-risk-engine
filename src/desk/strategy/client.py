"""Thin async client for the gateway API, with retries that are safe thanks to idempotency."""

from __future__ import annotations

import asyncio
from decimal import Decimal
from typing import Any

import httpx

from desk.domain.enums import Side
from desk.domain.models import OrderRequest
from desk.logs import get_logger
from desk.strategy.execution import WorkingOrder

log = get_logger(__name__)


class GatewayClient:
    def __init__(self, base_url: str, *, timeout_s: float = 3.0, retries: int = 3) -> None:
        self._http = httpx.AsyncClient(base_url=base_url, timeout=timeout_s)
        self._retries = retries

    async def close(self) -> None:
        await self._http.aclose()

    async def _call(self, method: str, url: str, **kw: Any) -> httpx.Response:
        for attempt in range(1, self._retries + 1):
            try:
                resp = await self._http.request(method, url, **kw)
            except httpx.TransportError as exc:
                if attempt == self._retries:
                    raise
                log.warning("gateway_retry", url=url, attempt=attempt, error=repr(exc))
                await asyncio.sleep(0.2 * attempt)
                continue
            if resp.status_code >= 500 and attempt < self._retries:
                await asyncio.sleep(0.2 * attempt)
                continue
            return resp
        raise RuntimeError("unreachable")

    async def wait_ready(self, attempts: int = 60) -> None:
        for _ in range(attempts):
            try:
                if (await self._http.get("/healthz")).status_code == 200:
                    return
            except httpx.TransportError:
                pass
            await asyncio.sleep(1.0)
        raise RuntimeError("gateway not reachable")

    async def positions(self, strategy_id: str) -> dict[str, int]:
        resp = await self._call("GET", "/positions", params={"strategy_id": strategy_id})
        resp.raise_for_status()
        return {p["symbol"]: int(p["qty"]) for p in resp.json()}

    async def working_orders(self, strategy_id: str) -> list[WorkingOrder]:
        params = {"strategy_id": strategy_id, "open": "true", "limit": 1000}
        resp = await self._call("GET", "/orders", params=params)
        resp.raise_for_status()
        return [
            WorkingOrder(
                order_id=o["order_id"],
                symbol=o["symbol"],
                side=Side(o["side"]),
                price=None if o["limit_price"] is None else _dec(o["limit_price"]),
                leaves=int(o["leaves_qty"]),
                cancel_requested=bool(o["cancel_requested"]),
            )
            for o in resp.json()
        ]

    async def allows_new_risk(self) -> bool:
        resp = await self._call("GET", "/risk/killswitch")
        resp.raise_for_status()
        return bool(resp.json()["allows_new_risk"])

    async def place(self, req: OrderRequest) -> dict[str, Any] | None:
        """The gateway's order record, or None if this client order id was already used for a
        different order (409): after a restart the strategy can recompute a decision it had
        already acted on, and the gateway rightly refuses to book a second, different order."""
        resp = await self._call("POST", "/orders", content=req.model_dump_json(),
                                headers={"content-type": "application/json"})  # fmt: skip
        if resp.status_code == 409:
            log.warning("client_order_id_conflict", client_order_id=req.client_order_id)
            return None
        resp.raise_for_status()
        body: dict[str, Any] = resp.json()
        return body

    async def cancel(self, order_id: str) -> int:
        resp = await self._call("POST", f"/orders/{order_id}/cancel")
        return resp.status_code


def _dec(value: Any) -> Decimal:
    return Decimal(str(value))
