"""Strategy process: consumes ticks, decides on the simulated-time grid, talks to the gateway."""

from __future__ import annotations

import re
import time

import httpx

from desk.bus import streams
from desk.config import StrategySettings
from desk.domain.models import OrderRequest, Quote
from desk.logs import get_logger
from desk.runtime import stop_on_signals
from desk.strategy.client import GatewayClient
from desk.strategy.engine import Decision, StrategyEngine, client_order_id, default_strategies
from desk.strategy.strategies import Strategy

log = get_logger(__name__)
_BLOCKED = re.compile(r"blocked ([0-9.]+)s more")
_blocked_until: dict[str, float] = {}


def backoff_seconds(detail: str | None, default: float = 30.0) -> float:
    """How long the gateway's reject-storm breaker blocks this book (parsed from its reason)."""
    match = _BLOCKED.search(detail or "")
    return float(match.group(1)) if match else default


async def execute_decision(
    engine: StrategyEngine, client: GatewayClient, decision: Decision
) -> None:
    """Act on one decision. If the gateway is unreachable or slow, skip the decision: the next
    one recomputes targets from fresh positions, so nothing is lost by not retrying it."""
    try:
        allows = await client.allows_new_risk()
        for strat in engine.strategies:
            await _run_strategy(engine, client, strat, decision, allows)
    except httpx.HTTPError as exc:
        log.warning("decision_skipped", ts=decision.ts.isoformat(), error=repr(exc))


async def _run_strategy(
    engine: StrategyEngine, client: GatewayClient, strat: Strategy, decision: Decision, allows: bool
) -> None:
    # A blocked book stays quiet until the breaker releases it, instead of adding to the storm.
    if time.monotonic() < _blocked_until.get(strat.strategy_id, 0.0):
        return
    positions = await client.positions(strat.strategy_id)
    working = await client.working_orders(strat.strategy_id)
    plan = engine.plan(strat, decision, positions, working, allows_new_risk=allows)
    for order_id in plan.cancels:
        await client.cancel(order_id)
    for intent in plan.orders:
        req = OrderRequest(
            client_order_id=client_order_id(strat.strategy_id, intent.symbol, decision.ts),
            strategy_id=strat.strategy_id,
            symbol=intent.symbol,
            side=intent.side,
            qty=intent.qty,
            limit_price=intent.limit_price,
            tif=intent.tif,
        )
        body = await client.place(req)
        if body is None or body["status"] != "REJECTED":
            continue
        log.info("order_rejected", strategy=strat.strategy_id, symbol=intent.symbol,
                 reason=body["reject_reason"], detail=body["reject_detail"])  # fmt: skip
        if body["reject_reason"] == "REJECT_STORM":
            wait = backoff_seconds(body["reject_detail"])
            _blocked_until[strat.strategy_id] = time.monotonic() + wait
            log.warning("strategy_backing_off", strategy=strat.strategy_id, seconds=wait)
            return


def conflate(engine: StrategyEngine, batch: list[streams.Fields]) -> Decision | None:
    """Feed every quote (signals see every decision instant) but return only the newest decision.

    If the service falls behind the stream, acting on each stale decision in turn would fire a
    burst of orders priced off old quotes: the rate limit and the reject-storm breaker would
    stop the book. Conflating to the latest decision is what a live desk does when behind.
    """
    latest = None
    for fields in batch:
        decision = engine.on_quote(Quote.model_validate_json(fields["json"]))
        if decision is not None:
            latest = decision
    return latest


async def run(settings: StrategySettings) -> None:
    redis = streams.connect(settings.redis_url)
    client = GatewayClient(settings.gateway_url)
    engine = StrategyEngine(
        default_strategies(settings.mr_target_vol, settings.trend_target_vol),
        settings.decision_interval_s,
    )
    await client.wait_ready()
    stop = stop_on_signals()

    async def on_batch(batch: list[streams.Fields]) -> None:
        latest = conflate(engine, batch)
        if latest is not None:
            await execute_decision(engine, client, latest)

    log.info("strategy_started", strategies=[s.strategy_id for s in engine.strategies])
    try:
        await streams.consume_batches(
            redis, streams.TICKS, "strategy", settings.consumer_name, on_batch, stop
        )
    finally:
        await client.close()
        await redis.aclose()
