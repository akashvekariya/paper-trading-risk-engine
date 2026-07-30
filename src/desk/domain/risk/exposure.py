"""Exposure arithmetic for pre-trade checks: worst-case positions, gross, net and parametric VaR.

Worst case means "as if every open order on the relevant side fills": limits must hold even when the
resting orders all get hit at once, which is exactly what happens in a fast market.
"""

from __future__ import annotations

import math
from collections.abc import Mapping
from dataclasses import dataclass, field
from decimal import Decimal
from statistics import NormalDist

from desk.domain.enums import Side
from desk.domain.instruments import get_instrument


@dataclass(frozen=True, slots=True)
class Book:
    """Position plus working order quantity for one instrument."""

    qty: int = 0
    open_buy: int = 0
    open_sell: int = 0

    def with_order(self, side: Side, qty: int) -> Book:
        if side is Side.BUY:
            return Book(self.qty, self.open_buy + qty, self.open_sell)
        return Book(self.qty, self.open_buy, self.open_sell + qty)

    @property
    def worst_long(self) -> int:
        return self.qty + self.open_buy

    @property
    def worst_short(self) -> int:
        return self.qty - self.open_sell

    @property
    def worst_abs(self) -> int:
        return max(abs(self.worst_long), abs(self.worst_short))


@dataclass(frozen=True, slots=True)
class Covariance:
    """Daily covariance of simple returns, symbols in a fixed order."""

    symbols: tuple[str, ...]
    daily: tuple[tuple[float, ...], ...]
    source: str = "prior"  # "prior" until the EWMA estimate is warm, then "ewma"
    index: Mapping[str, int] = field(init=False, repr=False, compare=False)

    def __post_init__(self) -> None:
        object.__setattr__(self, "index", {s: i for i, s in enumerate(self.symbols)})

    def portfolio_sigma(self, exposures: Mapping[str, float]) -> float:
        """Daily P&L sigma (in currency) of a vector of signed notional exposures."""
        vec = [exposures.get(s, 0.0) for s in self.symbols]
        total = 0.0
        for i, ei in enumerate(vec):
            if ei == 0.0:
                continue
            row = self.daily[i]
            for j, ej in enumerate(vec):
                total += ei * row[j] * ej
        return math.sqrt(max(total, 0.0))


def z_score(confidence: float) -> float:
    return NormalDist().inv_cdf(confidence)


def _notional(symbol: str, qty: int, marks: Mapping[str, Decimal]) -> Decimal:
    mark = marks.get(symbol)
    if mark is None:
        return Decimal(0)
    return qty * mark * get_instrument(symbol).multiplier


def gross_notional(books: Mapping[str, Book], marks: Mapping[str, Decimal]) -> Decimal:
    return sum((abs(_notional(s, b.worst_abs, marks)) for s, b in books.items()), Decimal(0))


def net_notional(books: Mapping[str, Book], marks: Mapping[str, Decimal]) -> Decimal:
    long_case = sum((_notional(s, b.worst_long, marks) for s, b in books.items()), Decimal(0))
    short_case = sum((_notional(s, b.worst_short, marks) for s, b in books.items()), Decimal(0))
    return max(abs(long_case), abs(short_case))


def var_exposures(
    books: Mapping[str, Book], marks: Mapping[str, Decimal], symbol: str, side: Side
) -> dict[str, float]:
    """Signed notionals: positions everywhere, plus same-side working orders on `symbol`."""
    out: dict[str, float] = {}
    for sym, book in books.items():
        qty = book.qty
        if sym == symbol:
            qty = book.worst_long if side is Side.BUY else book.worst_short
        out[sym] = float(_notional(sym, qty, marks))
    return out


def parametric_var(exposures: Mapping[str, float], cov: Covariance, confidence: float) -> float:
    return z_score(confidence) * cov.portfolio_sigma(exposures)
