"""Decision scheduling and order planning for a set of strategies, independent of transport.

Decisions happen on a fixed simulated-time grid (every `interval_s`, aligned to the epoch), once
every instrument has a quote for that instant. The grid does not depend on when the process
started, so a restarted service and the vectorised backtest sample exactly the same instants.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime

from desk.domain.models import Quote
from desk.strategy.execution import Plan, WorkingOrder, plan_orders, reduce_only
from desk.strategy.strategies import (
    MRParams,
    SpreadMeanReversion,
    Strategy,
    TrendParams,
    TrendVolTarget,
)


def default_strategies(
    mr_target_vol: float = 40_000.0, trend_target_vol: float = 30_000.0
) -> list[Strategy]:
    return [
        SpreadMeanReversion(MRParams(target_vol=mr_target_vol)),
        TrendVolTarget(TrendParams(target_vol=trend_target_vol)),
    ]


DERISK_CROSS_BPS = 25.0


def is_decision_time(ts: datetime, interval_s: float) -> bool:
    return ts.timestamp() % interval_s == 0


@dataclass(frozen=True, slots=True)
class Decision:
    ts: datetime
    mids: Mapping[str, float]


class StrategyEngine:
    def __init__(self, strategies: Sequence[Strategy], interval_s: float = 10.0) -> None:
        self.strategies = list(strategies)
        self.interval_s = interval_s
        self.symbols = sorted({s for strat in self.strategies for s in strat.symbols})
        self.quotes: dict[str, Quote] = {}
        self._last_decision: datetime | None = None

    def on_quote(self, quote: Quote) -> Decision | None:
        """Feed a quote; returns a Decision (and updates the strategies) when one is due."""
        self.quotes[quote.symbol] = quote
        ts = quote.ts
        if not is_decision_time(ts, self.interval_s) or ts == self._last_decision:
            return None
        if any(s not in self.quotes or self.quotes[s].ts != ts for s in self.symbols):
            return None
        self._last_decision = ts
        mids = {s: float(self.quotes[s].mid) for s in self.symbols}
        for strat in self.strategies:
            strat.on_sample(mids)
        return Decision(ts, mids)

    def plan(
        self,
        strat: Strategy,
        decision: Decision,
        positions: Mapping[str, int],
        working: Sequence[WorkingOrder],
        *,
        allows_new_risk: bool,
    ) -> Plan:
        # Orders with a cancel in flight may still fill: count them as if they will, so the
        # strategy neither over-trades nor sends "reductions" the gateway sees as new risk.
        effective = dict(positions)
        for w in working:
            if w.cancel_requested:
                effective[w.symbol] = effective.get(w.symbol, 0) + w.side.sign * w.leaves
        targets = strat.targets(decision.mids)
        if not allows_new_risk:
            targets = reduce_only(targets, effective)
        # De-risking under the kill switch crosses the spread with room to spare: a passive sell
        # in a falling market rarely fills, and an IOC at the touch arrives after the touch has
        # moved. The limit still caps slippage (and stays inside the gateway's fat-finger band).
        if allows_new_risk:
            return plan_orders(targets, effective, working, self.quotes, passive=strat.passive)
        return plan_orders(
            targets, effective, working, self.quotes, passive=False, cross_bps=DERISK_CROSS_BPS
        )


def client_order_id(strategy_id: str, symbol: str, ts: datetime) -> str:
    """Deterministic id: a retried or replayed decision maps to the same order."""
    return f"{strategy_id}-{symbol}-{ts:%Y%m%dT%H%M%S}"
