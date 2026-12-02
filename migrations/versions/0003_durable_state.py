"""durable state: ledger events (stop moves, funding) and app state

Revision ID: 0003
Revises: 0002
Create Date: 2026-12-02 22:30:00

"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

import hedge_fund.database.types

# revision identifiers, used by Alembic.
revision: str = "0003"
down_revision: str | Sequence[str] | None = "0002"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_DEC = hedge_fund.database.types.DecimalString(length=64)
_TS = hedge_fund.database.types.UTCDateTime(timezone=True)


def upgrade() -> None:
    """Upgrade schema."""
    op.create_table(
        "ledger_events",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("kind", sa.String(length=16), nullable=False),
        sa.Column("strategy_id", sa.String(length=64), nullable=True),
        sa.Column("symbol", sa.String(length=32), nullable=False),
        sa.Column("value", _DEC, nullable=False),
        sa.Column("mark_price", _DEC, nullable=True),
        sa.Column("after_allocation_id", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("created_at", _TS, nullable=False),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_table(
        "app_state",
        sa.Column("key", sa.String(length=64), nullable=False),
        sa.Column("value", sa.JSON(), nullable=False),
        sa.Column("updated_at", _TS, nullable=False),
        sa.PrimaryKeyConstraint("key"),
    )


def downgrade() -> None:
    """Downgrade schema."""
    op.drop_table("app_state")
    op.drop_table("ledger_events")
