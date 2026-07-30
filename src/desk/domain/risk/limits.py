"""Typed risk limit configuration.

The numbers live in `config/risk_limits.toml`; `docs/risk-methodology.md` explains how each one is
sized. Validation happens once at start-up so a typo fails fast instead of silently disabling a
limit.
"""

from __future__ import annotations

import tomllib
from collections.abc import Mapping
from decimal import Decimal
from typing import Self

from pydantic import Field, model_validator

from desk.domain.models import Frozen


class InstrumentLimits(Frozen):
    max_order_qty: int = Field(gt=0)
    max_order_notional: Decimal = Field(gt=0)
    max_position: int = Field(gt=0)  # desk-wide, contracts, either side
    fat_finger_bps: Decimal = Field(gt=0)  # minimum price band around the reference mid
    fat_finger_sigmas: float = Field(default=6.0, gt=0)  # band also >= k one-minute sigmas
    max_quote_age_s: float = Field(default=5.0, gt=0)  # simulated seconds


class StrategyLimits(Frozen):
    max_gross_notional: Decimal = Field(gt=0)
    max_net_notional: Decimal = Field(gt=0)
    var_limit: Decimal = Field(gt=0)  # 1-day parametric VaR at the desk confidence level
    max_orders_per_sec: int = Field(gt=0)
    max_position: Mapping[str, int] = Field(default_factory=dict)  # optional tighter limits


class DeskLimits(Frozen):
    capital: Decimal = Field(gt=0)
    max_gross_notional: Decimal = Field(gt=0)
    max_net_notional: Decimal = Field(gt=0)
    var_limit: Decimal = Field(gt=0)
    var_confidence: float = Field(default=0.99, gt=0.5, lt=1)


class KillSwitchLimits(Frozen):
    drawdown_limit: Decimal = Field(gt=0)  # from intraday peak equity
    daily_loss_limit: Decimal = Field(gt=0)  # from start-of-day equity
    cooldown_s: float = Field(gt=0)  # simulated seconds


class BreakerLimits(Frozen):
    max_rejects: int = Field(gt=0)
    window_s: float = Field(gt=0)  # wall-clock seconds
    cooldown_s: float = Field(gt=0)  # wall-clock seconds


class RiskLimits(Frozen):
    desk: DeskLimits
    kill_switch: KillSwitchLimits
    breaker: BreakerLimits
    instruments: Mapping[str, InstrumentLimits]
    strategies: Mapping[str, StrategyLimits]

    @model_validator(mode="after")
    def _check(self) -> Self:
        if "default" not in self.strategies:
            raise ValueError("strategies.default is required")
        if self.kill_switch.daily_loss_limit < self.kill_switch.drawdown_limit:
            raise ValueError("daily_loss_limit must be >= drawdown_limit")
        for name, strat in self.strategies.items():
            unknown = set(strat.max_position) - set(self.instruments)
            if unknown:
                raise ValueError(f"strategy {name} limits unknown instruments {sorted(unknown)}")
        return self

    def for_strategy(self, strategy_id: str) -> StrategyLimits:
        return self.strategies.get(strategy_id, self.strategies["default"])

    def position_limit(self, strategy_id: str, symbol: str) -> int:
        """Tightest applicable per-instrument position limit for this strategy's own book."""
        desk = self.instruments[symbol].max_position
        override = self.for_strategy(strategy_id).max_position.get(symbol)
        return desk if override is None else min(desk, override)


def parse_limits(text: str) -> RiskLimits:
    return RiskLimits.model_validate(tomllib.loads(text, parse_float=Decimal))
