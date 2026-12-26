"""Module comptable tel qu'aux Lots 0 et 1 (lignes d'écriture en JSON).

Idempotente : reprend les tables déjà créées par l'ancien init_db des Lots 0/1
(ou par la branche feature/audit-ai-2026) et leur ajoute les colonnes manquantes.
La conversion vers le modèle du Lot 2 est faite par 0003.

Revision ID: 0002
Revises: 0001
Create Date: 2026-12-26
"""
import sqlalchemy as sa
from alembic import op

from migrations.outils import assurer_index, assurer_table, table_existe

revision = "0002"
down_revision = "0001"
branch_labels = None
depends_on = None

NOW = sa.func.now()
TABLES = ["reconciliation_items", "bank_statements", "bank_accounts", "chat_messages", "chat_sessions",
          "webhook_events", "journal_entries", "ocr_documents", "chart_of_accounts"]


def upgrade() -> None:
    assurer_table(
        "chart_of_accounts",
        sa.Column("id", sa.Uuid, primary_key=True),
        sa.Column("organization_id", sa.Uuid, sa.ForeignKey("organizations.id"), nullable=False),
        sa.Column("account_number", sa.String(20), nullable=False),
        sa.Column("account_name", sa.String, nullable=False),
        sa.Column("account_type", sa.String(20)),
        sa.Column("parent_id", sa.Uuid, sa.ForeignKey("chart_of_accounts.id")),
        sa.Column("is_active", sa.Boolean, nullable=False, server_default=sa.true()),
        sa.Column("created_at", sa.DateTime, server_default=NOW),
        sa.UniqueConstraint("organization_id", "account_number", name="uq_chart_org_account"),
    )
    assurer_index("ix_chart_of_accounts_organization_id", "chart_of_accounts", ["organization_id"])
    assurer_index("uq_chart_org_account_idx", "chart_of_accounts", ["organization_id", "account_number"],
                  unique=True)
    assurer_table(
        "ocr_documents",
        sa.Column("id", sa.Uuid, primary_key=True),
        sa.Column("organization_id", sa.Uuid, sa.ForeignKey("organizations.id")),
        sa.Column("user_id", sa.Uuid, sa.ForeignKey("profiles.id"), nullable=False),
        sa.Column("filename", sa.String, nullable=False),
        sa.Column("status", sa.String, server_default="pending"),
        sa.Column("engine", sa.String, server_default="transparent"),
        sa.Column("extracted_json", sa.JSON, server_default=sa.text("'[]'")),
        sa.Column("validated_json", sa.JSON),
        sa.Column("confidence", sa.Float, server_default="0"),
        sa.Column("created_at", sa.DateTime, server_default=NOW),
        sa.Column("validated_at", sa.DateTime),
        sa.Column("validated_by", sa.Uuid, sa.ForeignKey("profiles.id")),
    )
    assurer_table(
        "journal_entries",
        sa.Column("id", sa.Uuid, primary_key=True),
        sa.Column("organization_id", sa.Uuid, sa.ForeignKey("organizations.id")),
        sa.Column("user_id", sa.Uuid, sa.ForeignKey("profiles.id"), nullable=False),
        sa.Column("entry_ref", sa.String, nullable=False),
        sa.Column("date", sa.String),
        sa.Column("source", sa.String, server_default="manuel"),
        sa.Column("confidence", sa.Float, server_default="0"),
        sa.Column("lines", sa.JSON, server_default=sa.text("'[]'")),
        sa.Column("status", sa.String, server_default="pending"),
        sa.Column("validated_by", sa.Uuid, sa.ForeignKey("profiles.id")),
        sa.Column("label", sa.String),
        sa.Column("journal_code", sa.String(4), server_default="OD"),
        sa.Column("currency", sa.String(3), server_default="CDF"),
        sa.Column("transfer_ref", sa.String),
        sa.Column("validated_at", sa.DateTime),
        sa.Column("created_at", sa.DateTime, server_default=NOW),
    )
    assurer_index("ix_journal_entries_organization_id", "journal_entries", ["organization_id"])
    assurer_index("ix_journal_entries_transfer_ref", "journal_entries", ["transfer_ref"])
    assurer_table(
        "bank_accounts",
        sa.Column("id", sa.Uuid, primary_key=True),
        sa.Column("organization_id", sa.Uuid, sa.ForeignKey("organizations.id")),
        sa.Column("bank_code", sa.String),
        sa.Column("label", sa.String),
        sa.Column("currency", sa.String, server_default="CDF"),
        sa.Column("provider", sa.String, server_default="generic"),
        sa.Column("last_sync_at", sa.DateTime),
        sa.Column("config", sa.JSON, server_default=sa.text("'{}'")),
        sa.Column("created_at", sa.DateTime, server_default=NOW),
    )
    assurer_table(
        "bank_statements",
        sa.Column("id", sa.Uuid, primary_key=True),
        sa.Column("organization_id", sa.Uuid, sa.ForeignKey("organizations.id")),
        sa.Column("account_id", sa.Uuid, sa.ForeignKey("bank_accounts.id")),
        sa.Column("date_range", sa.String),
        sa.Column("source", sa.String, server_default="upload"),
        sa.Column("raw", sa.JSON, server_default=sa.text("'[]'")),
        sa.Column("imported_by", sa.Uuid, sa.ForeignKey("profiles.id")),
        sa.Column("created_at", sa.DateTime, server_default=NOW),
    )
    assurer_table(
        "reconciliation_items",
        sa.Column("id", sa.Uuid, primary_key=True),
        sa.Column("organization_id", sa.Uuid, sa.ForeignKey("organizations.id")),
        sa.Column("statement_id", sa.Uuid, sa.ForeignKey("bank_statements.id")),
        sa.Column("statement_line", sa.JSON, server_default=sa.text("'{}'")),
        sa.Column("entry_id", sa.Uuid, sa.ForeignKey("journal_entries.id")),
        sa.Column("status", sa.String, server_default="unmatched"),
        sa.Column("confidence", sa.Float, server_default="0"),
        sa.Column("matched_at", sa.DateTime),
        sa.Column("matched_by", sa.Uuid, sa.ForeignKey("profiles.id")),
        sa.Column("created_at", sa.DateTime, server_default=NOW),
    )
    assurer_table(
        "chat_sessions",
        sa.Column("id", sa.Uuid, primary_key=True),
        sa.Column("organization_id", sa.Uuid, sa.ForeignKey("organizations.id")),
        sa.Column("user_id", sa.Uuid, sa.ForeignKey("profiles.id"), nullable=False),
        sa.Column("title", sa.String, server_default="Nouvelle conversation"),
        sa.Column("created_at", sa.DateTime, server_default=NOW),
    )
    assurer_table(
        "chat_messages",
        sa.Column("id", sa.Uuid, primary_key=True),
        sa.Column("session_id", sa.Uuid, sa.ForeignKey("chat_sessions.id"), nullable=False),
        sa.Column("role", sa.String, nullable=False),
        sa.Column("content", sa.Text, nullable=False),
        sa.Column("context", sa.JSON, server_default=sa.text("'{}'")),
        sa.Column("created_at", sa.DateTime, server_default=NOW),
    )
    assurer_table(
        "webhook_events",
        sa.Column("id", sa.Uuid, primary_key=True),
        sa.Column("event_key", sa.String, unique=True),
        sa.Column("organization_id", sa.Uuid, sa.ForeignKey("organizations.id")),
        sa.Column("provider", sa.String, server_default="generic"),
        sa.Column("event_type", sa.String),
        sa.Column("payload", sa.JSON, server_default=sa.text("'{}'")),
        sa.Column("status", sa.String, server_default="received"),
        sa.Column("received_at", sa.DateTime, server_default=NOW),
        sa.Column("processed_at", sa.DateTime),
    )


def downgrade() -> None:
    bind = op.get_bind()
    non_vides = [t for t in TABLES if table_existe(t)
                 and bind.execute(sa.text(f"SELECT COUNT(*) FROM {t}")).scalar()]  # noqa: S608 - noms fixes
    if non_vides:
        raise RuntimeError("Retour avant 0002 refusé : ces tables contiennent des données comptables : "
                           + ", ".join(non_vides) + ". Restaurer une sauvegarde à la place.")
    for t in TABLES:
        if table_existe(t):
            op.drop_table(t)
