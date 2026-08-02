"""Builders for a DeskService wired to in-memory fakes."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import timedelta
from decimal import Decimal
from uuid import UUID

from desk.domain.enums import ExecType, Liquidity
from desk.domain.models import ExecReport, FundingPayment, Quote
from desk.domain.risk.limits import RiskLimits
from desk.gateway.marketdata import MarketData
from desk.gateway.publisher import MemoryVenuePublisher
from desk.gateway.repository import MemoryRepository
from desk.gateway.service import DeskService
from tests.factories import T0, make_quote


@dataclass
class FakeClock:
    now: float = 1_000.0

    def __call__(self) -> float:
        return self.now

    def advance(self, seconds: float) -> None:
        self.now += seconds


def base_quotes(seconds: int = 0) -> list[Quote]:
    return [
        make_quote("FUTA", "4999.75", "5000.25", seconds=seconds),
        make_quote("FUTB", "1999.9", "2000.1", seconds=seconds),
        make_quote("PERPX", "59999.5", "60000.5", seconds=seconds, funding_rate="0.0001"),
        make_quote("ETFX", "99.99", "100.01", seconds=seconds),
    ]


def build_service(
    limits: RiskLimits,
    *,
    repo: MemoryRepository | None = None,
    publisher: MemoryVenuePublisher | None = None,
    clock: FakeClock | None = None,
) -> DeskService:
    market = MarketData(sample_s=30, halflife_samples=20, min_obs=10)
    for quote in base_quotes():
        market.update(quote)
    return DeskService(
        repo=repo or MemoryRepository(),
        publisher=publisher or MemoryVenuePublisher(),
        limits=limits,
        market=market,
        snapshot_interval_s=10,
        wall_clock=clock or FakeClock(),
    )


def ack(order_id: UUID) -> ExecReport:
    return ExecReport(exec_type=ExecType.ACK, ts=T0, order_id=order_id)


def fill(order_id: UUID, qty: int, price: str, exec_id: str, fee: str = "0") -> ExecReport:
    return ExecReport(
        exec_type=ExecType.FILL,
        ts=T0 + timedelta(seconds=1),
        order_id=order_id,
        exec_id=exec_id,
        qty=qty,
        price=Decimal(price),
        fee=Decimal(fee),
        liquidity=Liquidity.TAKER,
    )


def cancelled(order_id: UUID) -> ExecReport:
    return ExecReport(exec_type=ExecType.CANCELLED, ts=T0, order_id=order_id, reason="client")


def funding(strategy_id: str, qty: int, amount: str) -> ExecReport:
    payment = FundingPayment(
        funding_id=f"PERPX-{strategy_id}-2026-03-02T08",
        strategy_id=strategy_id,
        symbol="PERPX",
        position_qty=qty,
        mark_price=Decimal("60000"),
        rate=Decimal("0.0001"),
        amount=Decimal(amount),
        settlement_ts=T0,
    )
    return ExecReport(exec_type=ExecType.FUNDING, ts=T0, funding=payment)
