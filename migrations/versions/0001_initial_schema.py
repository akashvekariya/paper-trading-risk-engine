"""initial schema: orders, fills, positions, snapshots, risk and kill switch events, ticks

Revision ID: 0001
Revises:
Create Date: 2026-12-11
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0001"
down_revision: str | None = None
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "funding_payments",
        sa.Column("ledger_seq", sa.BigInteger(), autoincrement=False, nullable=False),
        sa.Column("funding_id", sa.Text(), nullable=False),
        sa.Column("strategy_id", sa.Text(), nullable=False),
        sa.Column("symbol", sa.Text(), nullable=False),
        sa.Column("position_qty", sa.Integer(), nullable=False),
        sa.Column("mark_price", sa.Numeric(precision=24, scale=10), nullable=False),
        sa.Column("rate", sa.Numeric(precision=18, scale=10), nullable=False),
        sa.Column("amount", sa.Numeric(precision=28, scale=10), nullable=False),
        sa.Column("settlement_ts", sa.DateTime(timezone=True), nullable=False),
        sa.Column(
            "wall_ts", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False
        ),
        sa.PrimaryKeyConstraint("ledger_seq", name=op.f("pk_funding_payments")),
        sa.UniqueConstraint("funding_id", name=op.f("uq_funding_payments_funding_id")),
    )
    op.create_table(
        "kill_switch_events",
        sa.Column("id", sa.BigInteger(), autoincrement=True, nullable=False),
        sa.Column("sim_ts", sa.DateTime(timezone=True), nullable=False),
        sa.Column(
            "wall_ts", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False
        ),
        sa.Column("from_status", sa.Text(), nullable=False),
        sa.Column("to_status", sa.Text(), nullable=False),
        sa.Column("trigger", sa.Text(), nullable=False),
        sa.Column("equity", sa.Numeric(precision=28, scale=10), nullable=False),
        sa.Column("peak_equity", sa.Numeric(precision=28, scale=10), nullable=False),
        sa.Column("drawdown", sa.Numeric(precision=28, scale=10), nullable=False),
        sa.Column("detail", sa.Text(), nullable=True),
        sa.Column("state", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_kill_switch_events")),
    )
    op.create_table(
        "orders",
        sa.Column("order_id", sa.UUID(), nullable=False),
        sa.Column("client_order_id", sa.Text(), nullable=False),
        sa.Column("strategy_id", sa.Text(), nullable=False),
        sa.Column("symbol", sa.Text(), nullable=False),
        sa.Column("side", sa.Text(), nullable=False),
        sa.Column("order_type", sa.Text(), nullable=False),
        sa.Column("tif", sa.Text(), nullable=False),
        sa.Column("qty", sa.Integer(), nullable=False),
        sa.Column("limit_price", sa.Numeric(precision=24, scale=10), nullable=True),
        sa.Column("status", sa.Text(), nullable=False),
        sa.Column("filled_qty", sa.Integer(), server_default=sa.text("0"), nullable=False),
        sa.Column("avg_fill_price", sa.Numeric(precision=24, scale=10), nullable=True),
        sa.Column("arrival_mid", sa.Numeric(precision=24, scale=10), nullable=True),
        sa.Column("reject_reason", sa.Text(), nullable=True),
        sa.Column("reject_detail", sa.Text(), nullable=True),
        sa.Column(
            "cancel_requested", sa.Boolean(), server_default=sa.text("false"), nullable=False
        ),
        sa.Column("version", sa.Integer(), server_default=sa.text("1"), nullable=False),
        sa.Column("sim_created_ts", sa.DateTime(timezone=True), nullable=False),
        sa.Column("sim_updated_ts", sa.DateTime(timezone=True), nullable=False),
        sa.Column(
            "wall_created_ts",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column(
            "wall_updated_ts",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column("gateway_latency_us", sa.Integer(), nullable=True),
        sa.Column("ack_latency_ms", sa.Float(), nullable=True),
        sa.CheckConstraint("side IN ('BUY','SELL')", name=op.f("ck_orders_side_valid")),
        sa.CheckConstraint(
            "status IN ('NEW','ACKED','PARTIALLY_FILLED','FILLED','CANCELLED','REJECTED')",
            name=op.f("ck_orders_status_valid"),
        ),
        sa.CheckConstraint(
            "filled_qty >= 0 AND filled_qty <= qty", name=op.f("ck_orders_filled_within_qty")
        ),
        sa.CheckConstraint("qty > 0", name=op.f("ck_orders_qty_positive")),
        sa.PrimaryKeyConstraint("order_id", name=op.f("pk_orders")),
        sa.UniqueConstraint(
            "strategy_id", "client_order_id", name="uq_orders_strategy_client_order"
        ),
    )
    op.create_index(
        "ix_orders_open",
        "orders",
        ["status"],
        unique=False,
        postgresql_where=sa.text("status IN ('NEW','ACKED','PARTIALLY_FILLED')"),
    )
    op.create_index("ix_orders_strategy_symbol", "orders", ["strategy_id", "symbol"], unique=False)
    op.create_index("ix_orders_wall_created", "orders", ["wall_created_ts"], unique=False)
    op.create_table(
        "pnl_snapshots",
        sa.Column("id", sa.BigInteger(), autoincrement=True, nullable=False),
        sa.Column("sim_ts", sa.DateTime(timezone=True), nullable=False),
        sa.Column(
            "wall_ts", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False
        ),
        sa.Column("book", sa.Text(), nullable=False),
        sa.Column("realized", sa.Numeric(precision=28, scale=10), nullable=False),
        sa.Column("unrealized", sa.Numeric(precision=28, scale=10), nullable=False),
        sa.Column("fees", sa.Numeric(precision=28, scale=10), nullable=False),
        sa.Column("funding", sa.Numeric(precision=28, scale=10), nullable=False),
        sa.Column("total", sa.Numeric(precision=28, scale=10), nullable=False),
        sa.Column("equity", sa.Numeric(precision=28, scale=10), nullable=True),
        sa.Column("peak_equity", sa.Numeric(precision=28, scale=10), nullable=True),
        sa.Column("drawdown", sa.Numeric(precision=28, scale=10), nullable=True),
        sa.Column("gross_notional", sa.Numeric(precision=28, scale=10), nullable=False),
        sa.Column("net_notional", sa.Numeric(precision=28, scale=10), nullable=False),
        sa.Column("var_99", sa.Numeric(precision=28, scale=10), nullable=False),
        sa.Column("gross_util", sa.Float(), nullable=False),
        sa.Column("net_util", sa.Float(), nullable=False),
        sa.Column("var_util", sa.Float(), nullable=False),
        sa.Column("kill_switch", sa.Text(), nullable=True),
        sa.Column("ledger_seq", sa.BigInteger(), nullable=False),
        sa.Column("cov_source", sa.Text(), nullable=True),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_pnl_snapshots")),
    )
    op.create_index("ix_pnl_snapshots_book_sim", "pnl_snapshots", ["book", "sim_ts"], unique=False)
    op.create_index(
        "ix_pnl_snapshots_book_wall", "pnl_snapshots", ["book", "wall_ts"], unique=False
    )
    op.create_table(
        "position_snapshots",
        sa.Column("id", sa.BigInteger(), autoincrement=True, nullable=False),
        sa.Column("sim_ts", sa.DateTime(timezone=True), nullable=False),
        sa.Column(
            "wall_ts", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False
        ),
        sa.Column("strategy_id", sa.Text(), nullable=False),
        sa.Column("symbol", sa.Text(), nullable=False),
        sa.Column("qty", sa.Integer(), nullable=False),
        sa.Column("mark", sa.Numeric(precision=24, scale=10), nullable=True),
        sa.Column("notional", sa.Numeric(precision=28, scale=10), nullable=False),
        sa.Column("limit_util", sa.Float(), nullable=False),
        sa.Column("ledger_seq", sa.BigInteger(), nullable=False),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_position_snapshots")),
    )
    op.create_index("ix_position_snapshots_sim", "position_snapshots", ["sim_ts"], unique=False)
    op.create_index("ix_position_snapshots_wall", "position_snapshots", ["wall_ts"], unique=False)
    op.create_table(
        "positions",
        sa.Column("strategy_id", sa.Text(), nullable=False),
        sa.Column("symbol", sa.Text(), nullable=False),
        sa.Column("qty", sa.Integer(), nullable=False),
        sa.Column("avg_price", sa.Numeric(precision=24, scale=10), nullable=False),
        sa.Column("realized_pnl", sa.Numeric(precision=28, scale=10), nullable=False),
        sa.Column("fees", sa.Numeric(precision=28, scale=10), nullable=False),
        sa.Column("funding", sa.Numeric(precision=28, scale=10), nullable=False),
        sa.Column("cash_flow", sa.Numeric(precision=28, scale=10), nullable=False),
        sa.Column("last_ledger_seq", sa.BigInteger(), nullable=False),
        sa.Column("sim_updated_ts", sa.DateTime(timezone=True), nullable=False),
        sa.Column(
            "wall_updated_ts",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.PrimaryKeyConstraint("strategy_id", "symbol", name=op.f("pk_positions")),
    )
    op.create_table(
        "risk_events",
        sa.Column("id", sa.BigInteger(), autoincrement=True, nullable=False),
        sa.Column("sim_ts", sa.DateTime(timezone=True), nullable=False),
        sa.Column(
            "wall_ts", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False
        ),
        sa.Column("event", sa.Text(), nullable=False),
        sa.Column("order_id", sa.UUID(), nullable=True),
        sa.Column("client_order_id", sa.Text(), nullable=True),
        sa.Column("strategy_id", sa.Text(), nullable=True),
        sa.Column("symbol", sa.Text(), nullable=True),
        sa.Column("decision", sa.Text(), nullable=False),
        sa.Column("reason", sa.Text(), nullable=True),
        sa.Column("failed_check", sa.Text(), nullable=True),
        sa.Column("detail", sa.Text(), nullable=True),
        sa.Column("latency_us", sa.Integer(), nullable=True),
        sa.Column("metrics", postgresql.JSONB(astext_type=sa.Text()), nullable=True),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_risk_events")),
    )
    op.create_index(
        "ix_risk_events_decision_reason", "risk_events", ["decision", "reason"], unique=False
    )
    op.create_index("ix_risk_events_wall", "risk_events", ["wall_ts"], unique=False)
    op.create_table(
        "ticks",
        sa.Column("id", sa.BigInteger(), autoincrement=True, nullable=False),
        sa.Column("sim_ts", sa.DateTime(timezone=True), nullable=False),
        sa.Column("symbol", sa.Text(), nullable=False),
        sa.Column("bid", sa.Numeric(precision=24, scale=10), nullable=False),
        sa.Column("ask", sa.Numeric(precision=24, scale=10), nullable=False),
        sa.Column("bid_size", sa.Integer(), nullable=False),
        sa.Column("ask_size", sa.Integer(), nullable=False),
        sa.Column("buy_volume", sa.Integer(), nullable=False),
        sa.Column("sell_volume", sa.Integer(), nullable=False),
        sa.Column("regime", sa.Text(), nullable=False),
        sa.Column("stress_event", sa.Boolean(), nullable=False),
        sa.Column("funding_rate", sa.Numeric(precision=18, scale=10), nullable=True),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_ticks")),
        sa.UniqueConstraint("symbol", "sim_ts", name="uq_ticks_symbol_sim_ts"),
    )
    op.create_table(
        "fills",
        sa.Column("ledger_seq", sa.BigInteger(), autoincrement=False, nullable=False),
        sa.Column("exec_id", sa.Text(), nullable=False),
        sa.Column("order_id", sa.UUID(), nullable=False),
        sa.Column("strategy_id", sa.Text(), nullable=False),
        sa.Column("symbol", sa.Text(), nullable=False),
        sa.Column("side", sa.Text(), nullable=False),
        sa.Column("qty", sa.Integer(), nullable=False),
        sa.Column("price", sa.Numeric(precision=24, scale=10), nullable=False),
        sa.Column("fee", sa.Numeric(precision=28, scale=10), nullable=False),
        sa.Column("liquidity", sa.Text(), nullable=False),
        sa.Column("sim_ts", sa.DateTime(timezone=True), nullable=False),
        sa.Column(
            "wall_ts", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False
        ),
        sa.CheckConstraint("qty > 0", name=op.f("ck_fills_qty_positive")),
        sa.ForeignKeyConstraint(
            ["order_id"], ["orders.order_id"], name=op.f("fk_fills_order_id_orders")
        ),
        sa.PrimaryKeyConstraint("ledger_seq", name=op.f("pk_fills")),
        sa.UniqueConstraint("exec_id", name=op.f("uq_fills_exec_id")),
    )
    op.create_index("ix_fills_order", "fills", ["order_id"], unique=False)
    op.create_index("ix_fills_strategy_symbol", "fills", ["strategy_id", "symbol"], unique=False)
    op.create_table(
        "order_events",
        sa.Column("id", sa.BigInteger(), autoincrement=True, nullable=False),
        sa.Column("order_id", sa.UUID(), nullable=False),
        sa.Column("event_type", sa.Text(), nullable=False),
        sa.Column("from_status", sa.Text(), nullable=True),
        sa.Column("to_status", sa.Text(), nullable=False),
        sa.Column("qty", sa.Integer(), server_default=sa.text("0"), nullable=False),
        sa.Column("price", sa.Numeric(precision=24, scale=10), nullable=True),
        sa.Column("version", sa.Integer(), nullable=False),
        sa.Column("sim_ts", sa.DateTime(timezone=True), nullable=False),
        sa.Column(
            "wall_ts", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False
        ),
        sa.Column("detail", sa.Text(), nullable=True),
        sa.ForeignKeyConstraint(
            ["order_id"], ["orders.order_id"], name=op.f("fk_order_events_order_id_orders")
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_order_events")),
    )
    op.create_index("ix_order_events_order", "order_events", ["order_id", "id"], unique=False)


def downgrade() -> None:
    op.drop_index("ix_order_events_order", table_name="order_events")
    op.drop_table("order_events")
    op.drop_index("ix_fills_strategy_symbol", table_name="fills")
    op.drop_index("ix_fills_order", table_name="fills")
    op.drop_table("fills")
    op.drop_table("ticks")
    op.drop_index("ix_risk_events_wall", table_name="risk_events")
    op.drop_index("ix_risk_events_decision_reason", table_name="risk_events")
    op.drop_table("risk_events")
    op.drop_table("positions")
    op.drop_index("ix_position_snapshots_wall", table_name="position_snapshots")
    op.drop_index("ix_position_snapshots_sim", table_name="position_snapshots")
    op.drop_table("position_snapshots")
    op.drop_index("ix_pnl_snapshots_book_wall", table_name="pnl_snapshots")
    op.drop_index("ix_pnl_snapshots_book_sim", table_name="pnl_snapshots")
    op.drop_table("pnl_snapshots")
    op.drop_index("ix_orders_wall_created", table_name="orders")
    op.drop_index("ix_orders_strategy_symbol", table_name="orders")
    op.drop_index(
        "ix_orders_open",
        table_name="orders",
        postgresql_where=sa.text("status IN ('NEW','ACKED','PARTIALLY_FILLED')"),
    )
    op.drop_table("orders")
    op.drop_table("kill_switch_events")
    op.drop_table("funding_payments")
