"""Add manual_trades — trades people type into their own journal.

Kept apart from `trades`, which is what the desk holds at the broker. Creates one empty table and touches no existing one.

Revision ID: 0050
Revises: 0049
"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0050"
down_revision: Union[str, None] = "0049"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table(
        "manual_trades",
        sa.Column("journal_entry_id", postgresql.UUID(as_uuid=True), sa.ForeignKey("journal_entries.id", ondelete="CASCADE"), primary_key=True),
        sa.Column("organization_id", postgresql.UUID(as_uuid=True), sa.ForeignKey("organizations.id", ondelete="CASCADE"), nullable=True),
        sa.Column("symbol", sa.String(20), nullable=False),
        sa.Column("kind", sa.String(6), nullable=False),
        sa.Column("contract", sa.String(60), nullable=True, comment="which option, in the owner's words"),
        sa.Column("side", sa.String(5), nullable=False),
        sa.Column("quantity", sa.Numeric(18, 6), nullable=False),
        sa.Column("entry_price", sa.Numeric(18, 6), nullable=False),
        sa.Column("exit_price", sa.Numeric(18, 6), nullable=True),
        sa.Column("fees", sa.Numeric(14, 4), nullable=False),
        sa.Column("opened_on", sa.Date(), nullable=False),
        sa.Column("closed_on", sa.Date(), nullable=True),
        sa.CheckConstraint("side IN ('long','short') AND kind IN ('stock','option')", name="ck_manual_trades_choice"),
        sa.CheckConstraint("quantity > 0 AND entry_price > 0 AND fees >= 0 AND (exit_price IS NULL OR exit_price >= 0)", name="ck_manual_trades_amounts"),
        sa.CheckConstraint("(closed_on IS NULL) = (exit_price IS NULL) AND (closed_on IS NULL OR closed_on >= opened_on)", name="ck_manual_trades_closing"),
    )
    op.create_index("ix_manual_trades_organization_id", "manual_trades", ["organization_id"])


def downgrade() -> None:
    # What people typed exists nowhere else.
    op.execute("LOCK TABLE manual_trades IN ACCESS EXCLUSIVE MODE")
    op.execute("DO $$ BEGIN IF EXISTS (SELECT 1 FROM manual_trades) THEN RAISE EXCEPTION 'refuse to drop manual_trades while it holds entries'; END IF; END $$")
    op.drop_table("manual_trades")
