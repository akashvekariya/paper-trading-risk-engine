"""In-process session runner: the same market model, venue, gateway service and strategies as the
compose stack, wired together directly (no Redis, no HTTP, no Postgres) and stepped in
simulated time. A full session runs in seconds, deterministically.

Uses: fast end-to-end tests, calibrating limits against the stress scenario, and trying a change
before running the real stack. `python -m desk.replay --minutes 90` prints a summary.
"""

from __future__ import annotations

import argparse
import asyncio
from dataclasses import dataclass, field
from datetime import datetime
from decimal import Decimal
from uuid import UUID

from desk.config import MarketSimSettings
from desk.domain.enums import KillSwitchStatus
from desk.domain.models import Order, OrderRequest, Quote
from desk.domain.risk.limits import RiskLimits, parse_limits
from desk.exchange.venue import Venue
from desk.gateway.marketdata import MarketData
from desk.gateway.repository import MemoryRepository
from desk.gateway.service import DeskService
from desk.marketsim.model import MarketModel
from desk.marketsim.scenario import Scenario
from desk.strategy.engine import Decision, StrategyEngine, client_order_id, default_strategies
from desk.strategy.execution import WorkingOrder
from desk.strategy.strategies import Strategy


@dataclass
class _VenueBridge:
    """VenuePublisher that hands requests straight to the in-process venue."""

    venue: Venue
    outbox: list[object] = field(default_factory=list)

    async def send_new(self, order: Order) -> None:
        self.outbox.extend(self.venue.on_request("NEW", order))

    async def send_cancel(self, order: Order) -> None:
        self.outbox.extend(self.venue.on_request("CANCEL", order))


@dataclass
class ReplayResult:
    scenario: Scenario
    repo: MemoryRepository
    service: DeskService
    ticks: list[Quote]

    @property
    def kill_switch_trips(self) -> list[datetime]:
        return [t.ts for t, _ in self.repo.kill_switch if t.to_status is not KillSwitchStatus.ARMED]


class _SimClock:
    def __init__(self) -> None:
        self.now = 0.0

    def __call__(self) -> float:
        return self.now


async def _drain(service: DeskService, bridge: _VenueBridge) -> None:
    while bridge.outbox:
        report = bridge.outbox.pop(0)
        await service.on_exec_report(report)  # type: ignore[arg-type]


def _working(service: DeskService, strategy_id: str) -> list[WorkingOrder]:
    return [
        WorkingOrder(
            str(o.order_id), o.symbol, o.side, o.limit_price, o.leaves_qty, o.cancel_requested
        )
        for o in service.state.open_orders.values()
        if o.strategy_id == strategy_id
    ]


async def _decide(
    service: DeskService, engine: StrategyEngine, strat: Strategy, d: Decision
) -> None:
    positions = {
        sym: p.qty for (sid, sym), p in service.state.positions.items() if sid == strat.strategy_id
    }
    allows = service.kill_switch_state().allows_new_risk
    plan = engine.plan(
        strat, d, positions, _working(service, strat.strategy_id), allows_new_risk=allows
    )
    for oid in plan.cancels:
        await service.cancel(UUID(oid))
    for intent in plan.orders:
        await service.submit(
            OrderRequest(
                client_order_id=client_order_id(strat.strategy_id, intent.symbol, d.ts),
                strategy_id=strat.strategy_id, symbol=intent.symbol, side=intent.side,
                qty=intent.qty, limit_price=intent.limit_price, tif=intent.tif,
            )
        )  # fmt: skip


async def run_session(
    scenario: Scenario,
    limits: RiskLimits,
    *,
    strategies: list[Strategy] | None = None,
    keep_ticks: bool = True,
) -> ReplayResult:
    venue = Venue(seed=scenario.seed)
    bridge = _VenueBridge(venue)
    clock = _SimClock()
    repo = MemoryRepository()
    service = DeskService(
        repo=repo, publisher=bridge, limits=limits, market=MarketData(), wall_clock=clock
    )
    engine = StrategyEngine(strategies or default_strategies())
    ticks: list[Quote] = []
    for step in MarketModel(scenario).run():
        clock.now = (step[0].ts - scenario.start).total_seconds()
        for quote in step:
            bridge.outbox.extend(venue.on_tick(quote))
            await _drain(service, bridge)
            await service.on_quote(quote)
            await _drain(service, bridge)
            decision = engine.on_quote(quote)
            if decision is not None:
                for strat in engine.strategies:
                    await _decide(service, engine, strat, decision)
                await _drain(service, bridge)
        if keep_ticks:
            ticks.extend(step)
    return ReplayResult(scenario, repo, service, ticks)


def _summary(result: ReplayResult) -> str:
    repo = result.repo
    desk = repo.snapshots[-1].books[0] if repo.snapshots else None
    lines = [
        f"orders={len(repo.orders)} fills={len(repo.fills)} funding={len(repo.funding)}",
        f"rejects={sum(1 for r in repo.risk_events if r.decision == 'REJECT')}",
        "kill switch: "
        + ", ".join(
            f"{t.ts:%H:%M:%S} {t.to_status.value} ({t.trigger})" for t, _ in repo.kill_switch
        ),
    ]
    if desk is not None:
        lines.append(
            f"desk total={desk.total:.0f} realized={desk.realized:.0f} "
            f"unrealized={desk.unrealized:.0f} fees={desk.fees:.0f} funding={desk.funding:.0f} "
            f"max_dd={_max_dd(repo):.0f}"
        )
    return "\n".join(lines)


def _max_dd(repo: MemoryRepository) -> Decimal:
    return max((s.books[0].drawdown or Decimal(0) for s in repo.snapshots), default=Decimal(0))


def main() -> None:
    parser = argparse.ArgumentParser(description="Run a seeded session in-process")
    parser.add_argument("--minutes", type=float, default=None, help="override session length")
    parser.add_argument("--limits", default="config/risk_limits.toml")
    args = parser.parse_args()
    settings = MarketSimSettings()
    if args.minutes is not None:
        settings = settings.model_copy(update={"duration_s": args.minutes * 60})
    with open(args.limits) as fh:
        limits = parse_limits(fh.read())
    result = asyncio.run(run_session(Scenario.from_settings(settings), limits, keep_ticks=False))
    print(_summary(result))


if __name__ == "__main__":
    main()
