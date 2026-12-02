"""order manager tables

Revision ID: 0002
Revises: 0001
Create Date: 2026-12-02 18:30:00

"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

import hedge_fund.database.types

# revision identifiers, used by Alembic.
revision: str = "0002"
down_revision: str | Sequence[str] | None = "0001"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_DEC = hedge_fund.database.types.DecimalString(length=64)
_TS = hedge_fund.database.types.UTCDateTime(timezone=True)


def upgrade() -> None:
    """Upgrade schema."""
    for name in ("filled_quantity", "avg_price", "fee_total"):
        op.add_column("orders", sa.Column(name, _DEC, nullable=False, server_default="0"))
    op.add_column(
        "orders", sa.Column("reduce_only", sa.Boolean(), nullable=False, server_default="0")
    )
    op.add_column(
        "orders", sa.Column("recon_attempts", sa.Integer(), nullable=False, server_default="0")
    )
    op.create_table(
        "order_requests",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("client_order_id", sa.String(length=64), nullable=False),
        sa.Column("strategy_id", sa.String(length=64), nullable=False),
        sa.Column("signed_quantity", _DEC, nullable=False),
        sa.Column("kind", sa.String(length=8), nullable=False),
        sa.Column("stop_price", _DEC, nullable=True),
        sa.Column("risk_budget", _DEC, nullable=True),
        sa.Column("external_capacity", _DEC, nullable=False),
        sa.ForeignKeyConstraint(["client_order_id"], ["orders.client_order_id"]),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_table(
        "order_allocations",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("client_order_id", sa.String(length=64), nullable=False),
        sa.Column("strategy_id", sa.String(length=64), nullable=False),
        sa.Column("symbol", sa.String(length=32), nullable=False),
        sa.Column("signed_quantity", _DEC, nullable=False),
        sa.Column("price", _DEC, nullable=False),
        sa.Column("fee", _DEC, nullable=False),
        sa.Column("internal", sa.Boolean(), nullable=False),
        sa.Column("stop_price", _DEC, nullable=True),
        sa.Column("risk_budget", _DEC, nullable=True),
        sa.Column("reason", sa.String(length=24), nullable=False),
        sa.Column("created_at", _TS, nullable=False),
        sa.ForeignKeyConstraint(["client_order_id"], ["orders.client_order_id"]),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_table(
        "order_events",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("client_order_id", sa.String(length=64), nullable=False),
        sa.Column("from_state", sa.String(length=24), nullable=True),
        sa.Column("to_state", sa.String(length=24), nullable=False),
        sa.Column("detail", sa.JSON(), nullable=False),
        sa.Column("created_at", _TS, nullable=False),
        sa.ForeignKeyConstraint(["client_order_id"], ["orders.client_order_id"]),
        sa.PrimaryKeyConstraint("id"),
    )


def downgrade() -> None:
    """Downgrade schema."""
    op.drop_table("order_events")
    op.drop_table("order_allocations")
    op.drop_table("order_requests")
    with op.batch_alter_table("orders") as batch:
        for name in ("recon_attempts", "reduce_only", "fee_total", "avg_price", "filled_quantity"):
            batch.drop_column(name)
