"""Strategy process: consumes ticks, decides on the simulated-time grid, talks to the gateway."""

from __future__ import annotations

from desk.bus import streams
from desk.config import StrategySettings
from desk.domain.models import OrderRequest, Quote
from desk.logs import get_logger
from desk.runtime import stop_on_signals
from desk.strategy.client import GatewayClient
from desk.strategy.engine import Decision, StrategyEngine, client_order_id, default_strategies
from desk.strategy.strategies import Strategy

log = get_logger(__name__)


async def execute_decision(
    engine: StrategyEngine, client: GatewayClient, decision: Decision
) -> None:
    allows = await client.allows_new_risk()
    for strat in engine.strategies:
        await _run_strategy(engine, client, strat, decision, allows)


async def _run_strategy(
    engine: StrategyEngine, client: GatewayClient, strat: Strategy, decision: Decision, allows: bool
) -> None:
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
        if body["status"] == "REJECTED":
            log.info("order_rejected", strategy=strat.strategy_id, symbol=intent.symbol,
                     reason=body["reject_reason"], detail=body["reject_detail"])  # fmt: skip


async def run(settings: StrategySettings) -> None:
    redis = streams.connect(settings.redis_url)
    client = GatewayClient(settings.gateway_url)
    engine = StrategyEngine(
        default_strategies(settings.mr_target_vol, settings.trend_target_vol),
        settings.decision_interval_s,
    )
    await client.wait_ready()
    stop = stop_on_signals()

    async def on_tick(_: str, fields: streams.Fields) -> None:
        decision = engine.on_quote(Quote.model_validate_json(fields["json"]))
        if decision is not None:
            await execute_decision(engine, client, decision)

    log.info("strategy_started", strategies=[s.strategy_id for s in engine.strategies])
    try:
        await streams.consume(
            redis, [streams.TICKS], "strategy", settings.consumer_name, on_tick, stop
        )
    finally:
        await client.close()
        await redis.aclose()
