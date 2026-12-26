"""Lot 2c : billetage de caisse (comptage par coupure) et écart de caisse.

Revision ID: 0005
Revises: 0004
Create Date: 2026-12-27
"""
import sqlalchemy as sa
from alembic import op

revision = "0005"
down_revision = "0004"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "cash_counts",
        sa.Column("id", sa.Uuid, primary_key=True),
        sa.Column("organization_id", sa.Uuid, sa.ForeignKey("organizations.id"), nullable=False),
        sa.Column("count_date", sa.Date, nullable=False),
        sa.Column("currency", sa.String(3), nullable=False),
        sa.Column("account_number", sa.String(20), nullable=False),
        sa.Column("counted_total", sa.Numeric(18, 2), nullable=False),
        sa.Column("theoretical_total", sa.Numeric(18, 2), nullable=False),
        sa.Column("difference", sa.Numeric(18, 2), nullable=False),
        sa.Column("entry_id", sa.Uuid, sa.ForeignKey("journal_entries.id", ondelete="SET NULL")),
        sa.Column("created_by", sa.Uuid, sa.ForeignKey("profiles.id"), nullable=False),
        sa.Column("created_at", sa.DateTime, server_default=sa.func.now()),
    )
    op.create_index("ix_cash_counts_organization_id", "cash_counts", ["organization_id"])
    op.create_table(
        "cash_count_lines",
        sa.Column("id", sa.Uuid, primary_key=True),
        sa.Column("count_id", sa.Uuid, sa.ForeignKey("cash_counts.id", ondelete="CASCADE"), nullable=False),
        sa.Column("denomination", sa.Numeric(18, 2), nullable=False),
        sa.Column("quantity", sa.Integer, nullable=False),
        sa.CheckConstraint("quantity >= 0", name="ck_billetage_quantite"),
        sa.CheckConstraint("denomination > 0", name="ck_billetage_coupure"),
        sa.UniqueConstraint("count_id", "denomination", name="uq_billetage_coupure"),
    )


def downgrade() -> None:
    op.drop_table("cash_count_lines")
    op.drop_index("ix_cash_counts_organization_id", "cash_counts")
    op.drop_table("cash_counts")
