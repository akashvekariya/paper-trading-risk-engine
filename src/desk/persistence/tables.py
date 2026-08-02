"""Table definitions. Alembic migrations in /migrations create exactly these tables.

Conventions: `sim_ts` is simulated market time, `wall_ts` is when the row was written (Grafana
plots wall time so dashboards follow a live session). Money and prices are NUMERIC, never float.
`ledger_seq` is the desk-wide sequence the gateway assigns to every fill and funding payment; P&L
snapshots record the highest sequence they include so reconciliation can replay exactly that set.
"""

from __future__ import annotations

from sqlalchemy import (
    BigInteger,
    Boolean,
    CheckConstraint,
    Column,
    DateTime,
    Float,
    ForeignKey,
    Index,
    Integer,
    MetaData,
    Numeric,
    Table,
    Text,
    UniqueConstraint,
    func,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB, UUID

metadata = MetaData(
    naming_convention={
        "ix": "ix_%(column_0_label)s",
        "uq": "uq_%(table_name)s_%(column_0_name)s",
        "ck": "ck_%(table_name)s_%(constraint_name)s",
        "fk": "fk_%(table_name)s_%(column_0_name)s_%(referred_table_name)s",
        "pk": "pk_%(table_name)s",
    }
)

PRICE = Numeric(24, 10)
MONEY = Numeric(28, 10)


def _wall_ts() -> Column[object]:
    return Column("wall_ts", DateTime(timezone=True), nullable=False, server_default=func.now())


orders = Table(
    "orders",
    metadata,
    Column("order_id", UUID(as_uuid=True), primary_key=True),
    Column("client_order_id", Text, nullable=False),
    Column("strategy_id", Text, nullable=False),
    Column("symbol", Text, nullable=False),
    Column("side", Text, nullable=False),
    Column("order_type", Text, nullable=False),
    Column("tif", Text, nullable=False),
    Column("qty", Integer, nullable=False),
    Column("limit_price", PRICE),
    Column("status", Text, nullable=False),
    Column("filled_qty", Integer, nullable=False, server_default=text("0")),
    Column("avg_fill_price", PRICE),
    Column("arrival_mid", PRICE),
    Column("reject_reason", Text),
    Column("reject_detail", Text),
    Column("cancel_requested", Boolean, nullable=False, server_default=text("false")),
    Column("version", Integer, nullable=False, server_default=text("1")),
    Column("sim_created_ts", DateTime(timezone=True), nullable=False),
    Column("sim_updated_ts", DateTime(timezone=True), nullable=False),
    Column("wall_created_ts", DateTime(timezone=True), nullable=False, server_default=func.now()),
    Column("wall_updated_ts", DateTime(timezone=True), nullable=False, server_default=func.now()),
    Column("gateway_latency_us", Integer),
    Column("ack_latency_ms", Float),
    UniqueConstraint("strategy_id", "client_order_id", name="uq_orders_strategy_client_order"),
    CheckConstraint("qty > 0", name="qty_positive"),
    CheckConstraint("filled_qty >= 0 AND filled_qty <= qty", name="filled_within_qty"),
    CheckConstraint("side IN ('BUY','SELL')", name="side_valid"),
    CheckConstraint(
        "status IN ('NEW','ACKED','PARTIALLY_FILLED','FILLED','CANCELLED','REJECTED')",
        name="status_valid",
    ),
)
Index(
    "ix_orders_open",
    orders.c.status,
    postgresql_where=text("status IN ('NEW','ACKED','PARTIALLY_FILLED')"),
)
Index("ix_orders_strategy_symbol", orders.c.strategy_id, orders.c.symbol)
Index("ix_orders_wall_created", orders.c.wall_created_ts)

order_events = Table(
    "order_events",
    metadata,
    Column("id", BigInteger, primary_key=True, autoincrement=True),
    Column("order_id", UUID(as_uuid=True), ForeignKey("orders.order_id"), nullable=False),
    Column("event_type", Text, nullable=False),
    Column("from_status", Text),
    Column("to_status", Text, nullable=False),
    Column("qty", Integer, nullable=False, server_default=text("0")),
    Column("price", PRICE),
    Column("version", Integer, nullable=False),
    Column("sim_ts", DateTime(timezone=True), nullable=False),
    _wall_ts(),
    Column("detail", Text),
)
Index("ix_order_events_order", order_events.c.order_id, order_events.c.id)

fills = Table(
    "fills",
    metadata,
    Column("ledger_seq", BigInteger, primary_key=True, autoincrement=False),
    Column("exec_id", Text, nullable=False, unique=True),
    Column("order_id", UUID(as_uuid=True), ForeignKey("orders.order_id"), nullable=False),
    Column("strategy_id", Text, nullable=False),
    Column("symbol", Text, nullable=False),
    Column("side", Text, nullable=False),
    Column("qty", Integer, nullable=False),
    Column("price", PRICE, nullable=False),
    Column("fee", MONEY, nullable=False),
    Column("liquidity", Text, nullable=False),
    Column("sim_ts", DateTime(timezone=True), nullable=False),
    _wall_ts(),
    CheckConstraint("qty > 0", name="qty_positive"),
)
Index("ix_fills_order", fills.c.order_id)
Index("ix_fills_strategy_symbol", fills.c.strategy_id, fills.c.symbol)

funding_payments = Table(
    "funding_payments",
    metadata,
    Column("ledger_seq", BigInteger, primary_key=True, autoincrement=False),
    Column("funding_id", Text, nullable=False, unique=True),
    Column("strategy_id", Text, nullable=False),
    Column("symbol", Text, nullable=False),
    Column("position_qty", Integer, nullable=False),
    Column("mark_price", PRICE, nullable=False),
    Column("rate", Numeric(18, 10), nullable=False),
    Column("amount", MONEY, nullable=False),
    Column("settlement_ts", DateTime(timezone=True), nullable=False),
    _wall_ts(),
)

positions = Table(
    "positions",
    metadata,
    Column("strategy_id", Text, primary_key=True),
    Column("symbol", Text, primary_key=True),
    Column("qty", Integer, nullable=False),
    Column("avg_price", PRICE, nullable=False),
    Column("realized_pnl", MONEY, nullable=False),
    Column("fees", MONEY, nullable=False),
    Column("funding", MONEY, nullable=False),
    Column("cash_flow", MONEY, nullable=False),
    Column("last_ledger_seq", BigInteger, nullable=False),
    Column("sim_updated_ts", DateTime(timezone=True), nullable=False),
    Column("wall_updated_ts", DateTime(timezone=True), nullable=False, server_default=func.now()),
)

pnl_snapshots = Table(
    "pnl_snapshots",
    metadata,
    Column("id", BigInteger, primary_key=True, autoincrement=True),
    Column("sim_ts", DateTime(timezone=True), nullable=False),
    _wall_ts(),
    Column("book", Text, nullable=False),  # strategy id, or DESK for the aggregate
    Column("realized", MONEY, nullable=False),
    Column("unrealized", MONEY, nullable=False),
    Column("fees", MONEY, nullable=False),
    Column("funding", MONEY, nullable=False),
    Column("total", MONEY, nullable=False),
    Column("equity", MONEY),
    Column("peak_equity", MONEY),
    Column("drawdown", MONEY),
    Column("gross_notional", MONEY, nullable=False),
    Column("net_notional", MONEY, nullable=False),
    Column("var_99", MONEY, nullable=False),
    Column("gross_util", Float, nullable=False),
    Column("net_util", Float, nullable=False),
    Column("var_util", Float, nullable=False),
    Column("kill_switch", Text),
    Column("ledger_seq", BigInteger, nullable=False),
    Column("cov_source", Text),
)
Index("ix_pnl_snapshots_book_wall", pnl_snapshots.c.book, pnl_snapshots.c.wall_ts)
Index("ix_pnl_snapshots_book_sim", pnl_snapshots.c.book, pnl_snapshots.c.sim_ts)

position_snapshots = Table(
    "position_snapshots",
    metadata,
    Column("id", BigInteger, primary_key=True, autoincrement=True),
    Column("sim_ts", DateTime(timezone=True), nullable=False),
    _wall_ts(),
    Column("strategy_id", Text, nullable=False),
    Column("symbol", Text, nullable=False),
    Column("qty", Integer, nullable=False),
    Column("mark", PRICE),
    Column("notional", MONEY, nullable=False),
    Column("limit_util", Float, nullable=False),
    Column("ledger_seq", BigInteger, nullable=False),
)
Index("ix_position_snapshots_wall", position_snapshots.c.wall_ts)
Index("ix_position_snapshots_sim", position_snapshots.c.sim_ts)

risk_events = Table(
    "risk_events",
    metadata,
    Column("id", BigInteger, primary_key=True, autoincrement=True),
    Column("sim_ts", DateTime(timezone=True), nullable=False),
    _wall_ts(),
    Column("event", Text, nullable=False),  # ORDER_CHECK, BREAKER_TRIP, VENUE_REJECT
    Column("order_id", UUID(as_uuid=True)),
    Column("client_order_id", Text),
    Column("strategy_id", Text),
    Column("symbol", Text),
    Column("decision", Text, nullable=False),  # ACCEPT / REJECT / INFO
    Column("reason", Text),
    Column("failed_check", Text),
    Column("detail", Text),
    Column("latency_us", Integer),
    Column("metrics", JSONB),
)
Index("ix_risk_events_wall", risk_events.c.wall_ts)
Index("ix_risk_events_decision_reason", risk_events.c.decision, risk_events.c.reason)

kill_switch_events = Table(
    "kill_switch_events",
    metadata,
    Column("id", BigInteger, primary_key=True, autoincrement=True),
    Column("sim_ts", DateTime(timezone=True), nullable=False),
    _wall_ts(),
    Column("from_status", Text, nullable=False),
    Column("to_status", Text, nullable=False),
    Column("trigger", Text, nullable=False),
    Column("equity", MONEY, nullable=False),
    Column("peak_equity", MONEY, nullable=False),
    Column("drawdown", MONEY, nullable=False),
    Column("detail", Text),
    Column("state", JSONB, nullable=False),  # full state after the transition, for recovery
)

ticks = Table(
    "ticks",
    metadata,
    Column("id", BigInteger, primary_key=True, autoincrement=True),
    Column("sim_ts", DateTime(timezone=True), nullable=False),
    Column("symbol", Text, nullable=False),
    Column("bid", PRICE, nullable=False),
    Column("ask", PRICE, nullable=False),
    Column("bid_size", Integer, nullable=False),
    Column("ask_size", Integer, nullable=False),
    Column("buy_volume", Integer, nullable=False),
    Column("sell_volume", Integer, nullable=False),
    Column("regime", Text, nullable=False),
    Column("stress_event", Boolean, nullable=False),
    Column("funding_rate", Numeric(18, 10)),
    UniqueConstraint("symbol", "sim_ts", name="uq_ticks_symbol_sim_ts"),
)

# Added in migration 0002: end-of-day reconciliation results.
recon_runs = Table(
    "recon_runs",
    metadata,
    Column("id", BigInteger, primary_key=True, autoincrement=True),
    _wall_ts(),
    Column("sim_asof", DateTime(timezone=True)),
    Column("ledger_seq", BigInteger, nullable=False),
    Column("status", Text, nullable=False),  # CLEAN / BREAKS
    Column("breaks", Integer, nullable=False),
    Column("summary", JSONB, nullable=False),
)

recon_breaks = Table(
    "recon_breaks",
    metadata,
    Column("id", BigInteger, primary_key=True, autoincrement=True),
    Column("run_id", BigInteger, ForeignKey("recon_runs.id"), nullable=False),
    Column("kind", Text, nullable=False),
    Column("strategy_id", Text),
    Column("symbol", Text),
    Column("field", Text),
    Column("expected", Text),
    Column("actual", Text),
    Column("detail", Text),
)
Index("ix_recon_breaks_run", recon_breaks.c.run_id)
