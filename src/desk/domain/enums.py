"""Enumerations shared by every service.

String enums so they serialise to readable values in Postgres, Redis and JSON.
"""

from __future__ import annotations

from enum import StrEnum


class Side(StrEnum):
    BUY = "BUY"
    SELL = "SELL"

    @property
    def sign(self) -> int:
        """+1 for buys, -1 for sells: signed quantity = side.sign * qty."""
        return 1 if self is Side.BUY else -1

    @property
    def opposite(self) -> Side:
        return Side.SELL if self is Side.BUY else Side.BUY


class OrderType(StrEnum):
    LIMIT = "LIMIT"
    MARKET = "MARKET"


class TimeInForce(StrEnum):
    IOC = "IOC"  # immediate or cancel: whatever does not fill on arrival is cancelled
    GTC = "GTC"  # rests in the book until filled or cancelled


class OrderStatus(StrEnum):
    NEW = "NEW"
    ACKED = "ACKED"
    PARTIALLY_FILLED = "PARTIALLY_FILLED"
    FILLED = "FILLED"
    CANCELLED = "CANCELLED"
    REJECTED = "REJECTED"

    @property
    def is_terminal(self) -> bool:
        return self in TERMINAL_STATUSES

    @property
    def is_open(self) -> bool:
        return not self.is_terminal


TERMINAL_STATUSES = frozenset({OrderStatus.FILLED, OrderStatus.CANCELLED, OrderStatus.REJECTED})


class OrderEventType(StrEnum):
    ACK = "ACK"
    FILL = "FILL"
    CANCEL = "CANCEL"
    REJECT = "REJECT"


class ExecType(StrEnum):
    """Messages the exchange simulator sends back on the venue.reports stream."""

    ACK = "ACK"
    FILL = "FILL"
    CANCELLED = "CANCELLED"
    REJECTED = "REJECTED"
    CANCEL_REJECTED = "CANCEL_REJECTED"
    FUNDING = "FUNDING"


class Liquidity(StrEnum):
    MAKER = "MAKER"
    TAKER = "TAKER"


class InstrumentKind(StrEnum):
    FUTURE = "FUTURE"
    PERP = "PERP"
    ETF = "ETF"


class Regime(StrEnum):
    CALM = "CALM"
    NORMAL = "NORMAL"
    STRESS = "STRESS"


class RejectReason(StrEnum):
    """Why an order was refused. Every reject in the desk carries one of these."""

    KILL_SWITCH = "KILL_SWITCH"
    REJECT_STORM = "REJECT_STORM"
    RATE_LIMIT = "RATE_LIMIT"
    UNKNOWN_INSTRUMENT = "UNKNOWN_INSTRUMENT"
    INVALID_ORDER = "INVALID_ORDER"
    MAX_ORDER_QTY = "MAX_ORDER_QTY"
    STALE_PRICE = "STALE_PRICE"
    FAT_FINGER = "FAT_FINGER"
    MAX_ORDER_NOTIONAL = "MAX_ORDER_NOTIONAL"
    POSITION_LIMIT = "POSITION_LIMIT"
    GROSS_EXPOSURE = "GROSS_EXPOSURE"
    NET_EXPOSURE = "NET_EXPOSURE"
    VAR_LIMIT = "VAR_LIMIT"
    VENUE_REJECT = "VENUE_REJECT"


class KillSwitchStatus(StrEnum):
    ARMED = "ARMED"  # trading allowed, drawdown monitored
    COOLDOWN = "COOLDOWN"  # intraday drawdown breached: reduce-only until the cooldown ends
    HALTED_DAY = "HALTED_DAY"  # daily loss limit breached: reduce-only until a manual release
    MANUAL = "MANUAL"  # engaged by an operator: reduce-only until a manual release

    @property
    def allows_new_risk(self) -> bool:
        return self is KillSwitchStatus.ARMED
