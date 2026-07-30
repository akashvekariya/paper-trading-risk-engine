"""Instrument reference data for the four fictional contracts the desk trades.

All quantities are integer contracts (or shares). Notional = qty * price * multiplier.
"""

from __future__ import annotations

from decimal import ROUND_DOWN, ROUND_HALF_EVEN, ROUND_UP, Decimal
from types import MappingProxyType
from typing import Final

from pydantic import BaseModel, ConfigDict, Field

from desk.domain.enums import InstrumentKind


class Instrument(BaseModel):
    model_config = ConfigDict(frozen=True)

    symbol: str
    kind: InstrumentKind
    description: str
    tick_size: Decimal = Field(gt=0)
    multiplier: Decimal = Field(gt=0)
    taker_fee_bps: Decimal = Decimal("0")
    maker_fee_bps: Decimal = Decimal("0")  # negative = rebate
    fee_per_contract: Decimal = Decimal("0")
    funding_interval_hours: int | None = None  # perps only

    def notional(self, qty: int, price: Decimal) -> Decimal:
        """Absolute notional of `qty` contracts at `price`."""
        return abs(qty) * price * self.multiplier

    def round_price(self, price: Decimal, mode: str = ROUND_HALF_EVEN) -> Decimal:
        """Snap a price to the tick grid."""
        ticks = (price / self.tick_size).to_integral_value(rounding=mode)
        return ticks * self.tick_size

    def floor_price(self, price: Decimal) -> Decimal:
        return self.round_price(price, ROUND_DOWN)

    def ceil_price(self, price: Decimal) -> Decimal:
        return self.round_price(price, ROUND_UP)

    def is_on_tick(self, price: Decimal) -> bool:
        return (price / self.tick_size) == (price / self.tick_size).to_integral_value()

    def fee(self, qty: int, price: Decimal, *, maker: bool) -> Decimal:
        """Exchange fee for a fill. Positive = paid by the desk, negative = rebate."""
        bps = self.maker_fee_bps if maker else self.taker_fee_bps
        return self.notional(qty, price) * bps / Decimal(10_000) + abs(qty) * self.fee_per_contract


FUTA: Final = Instrument(
    symbol="FUTA",
    kind=InstrumentKind.FUTURE,
    description="Index future A (large-cap equity index, fictional)",
    tick_size=Decimal("0.25"),
    multiplier=Decimal("50"),
    fee_per_contract=Decimal("1.10"),
)
FUTB: Final = Instrument(
    symbol="FUTB",
    kind=InstrumentKind.FUTURE,
    description="Index future B (broader index, cointegrated with A, fictional)",
    tick_size=Decimal("0.10"),
    multiplier=Decimal("20"),
    fee_per_contract=Decimal("1.10"),
)
PERPX: Final = Instrument(
    symbol="PERPX",
    kind=InstrumentKind.PERP,
    description="Crypto perpetual swap, 0.01 coin per contract, 8h funding (fictional)",
    tick_size=Decimal("0.5"),
    multiplier=Decimal("0.01"),
    taker_fee_bps=Decimal("4.0"),
    maker_fee_bps=Decimal("-0.5"),
    funding_interval_hours=8,
)
ETFX: Final = Instrument(
    symbol="ETFX",
    kind=InstrumentKind.ETF,
    description="Equity ETF, shares (fictional)",
    tick_size=Decimal("0.01"),
    multiplier=Decimal("1"),
    taker_fee_bps=Decimal("0.30"),
    maker_fee_bps=Decimal("-0.20"),
)

INSTRUMENTS: Final = MappingProxyType({i.symbol: i for i in (FUTA, FUTB, PERPX, ETFX)})
SYMBOLS: Final = tuple(INSTRUMENTS)


def get_instrument(symbol: str) -> Instrument:
    try:
        return INSTRUMENTS[symbol]
    except KeyError as exc:
        raise KeyError(f"unknown instrument {symbol!r}") from exc
