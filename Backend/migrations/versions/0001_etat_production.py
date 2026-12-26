"""État de la production (develop) : tables de l'application avant le module comptable.

Idempotente : reprend une base créée par l'ancien init_db (SQL brut) sans rien perdre.
Une table absente est créée ; une table présente reçoit ses colonnes manquantes.

Revision ID: 0001
Revises:
Create Date: 2026-12-26
"""
import sqlalchemy as sa
from alembic import op

from migrations.outils import assurer_index, assurer_table, dialecte

revision = "0001"
down_revision = None
branch_labels = None
depends_on = None

NOW = sa.func.now()


def upgrade() -> None:
    assurer_table(
        "organizations",
        sa.Column("id", sa.Uuid, primary_key=True),
        sa.Column("name", sa.String, nullable=False),
        sa.Column("subscription_tier", sa.String, server_default="free"),
        sa.Column("subscription_status", sa.String, server_default="inactive"),
        sa.Column("subscription_expires_at", sa.DateTime),
        sa.Column("stripe_customer_id", sa.String),
        sa.Column("stripe_subscription_id", sa.String),
        sa.Column("created_at", sa.DateTime, server_default=NOW),
    )
    if dialecte() == "postgresql":
        # Ancienne contrainte héritée de Supabase Auth (profiles.id -> auth.users)
        op.execute("ALTER TABLE profiles DROP CONSTRAINT IF EXISTS profiles_id_fkey")
    assurer_table(
        "profiles",
        sa.Column("id", sa.Uuid, primary_key=True),
        sa.Column("organization_id", sa.Uuid, sa.ForeignKey("organizations.id")),
        sa.Column("email", sa.String, unique=True, nullable=False),
        sa.Column("hashed_password", sa.String, nullable=False),
        sa.Column("full_name", sa.String),
        sa.Column("role", sa.String, server_default="auditor"),
        sa.Column("is_active", sa.Boolean, server_default=sa.true()),
        sa.Column("token_version", sa.Integer, nullable=False, server_default="0"),
        sa.Column("invited_by", sa.Uuid, sa.ForeignKey("profiles.id")),
        sa.Column("created_at", sa.DateTime, server_default=NOW),
    )
    assurer_table(
        "uploads",
        sa.Column("id", sa.Uuid, primary_key=True),
        sa.Column("user_id", sa.Uuid, sa.ForeignKey("profiles.id"), nullable=False),
        sa.Column("organization_id", sa.Uuid, sa.ForeignKey("organizations.id")),
        sa.Column("filename", sa.String, nullable=False),
        sa.Column("storage_path", sa.String, nullable=False),
        sa.Column("size_bytes", sa.Integer, server_default="0"),
        sa.Column("sha256", sa.String),
        sa.Column("rows", sa.Integer, server_default="0"),
        sa.Column("created_at", sa.DateTime, server_default=NOW),
        sa.Column("consumed", sa.Boolean, server_default=sa.false()),
    )
    assurer_table(
        "analyses",
        sa.Column("id", sa.Uuid, primary_key=True),
        sa.Column("user_id", sa.Uuid, sa.ForeignKey("profiles.id"), nullable=False),
        sa.Column("organization_id", sa.Uuid, sa.ForeignKey("organizations.id")),
        sa.Column("file_id", sa.String),
        sa.Column("filename", sa.String),
        sa.Column("file_sha256", sa.String),
        sa.Column("status", sa.String, server_default="pending"),
        sa.Column("risk_score", sa.Float, server_default="0"),
        sa.Column("anomalies", sa.JSON, server_default=sa.text("'[]'")),
        sa.Column("data_quality", sa.JSON, server_default=sa.text("'[]'")),
        sa.Column("llm_status", sa.String, server_default=""),
        sa.Column("engine_version", sa.String, server_default=""),
        sa.Column("error_message", sa.String, server_default=""),
        sa.Column("report_path", sa.String, server_default=""),
        sa.Column("created_at", sa.DateTime, server_default=NOW),
        sa.Column("completed_at", sa.DateTime),
    )
    assurer_table(
        "audit_logs",
        sa.Column("id", sa.Uuid, primary_key=True),
        sa.Column("user_id", sa.Uuid, sa.ForeignKey("profiles.id")),
        sa.Column("organization_id", sa.Uuid),
        sa.Column("action", sa.String, nullable=False),
        sa.Column("details", sa.JSON, server_default=sa.text("'{}'")),
        sa.Column("ip_address", sa.String),
        sa.Column("created_at", sa.DateTime, server_default=NOW),
    )
    assurer_table(
        "password_resets",
        sa.Column("id", sa.Uuid, primary_key=True),
        sa.Column("user_id", sa.Uuid, sa.ForeignKey("profiles.id"), nullable=False),
        sa.Column("otp", sa.String, nullable=False),
        sa.Column("attempts", sa.Integer, nullable=False, server_default="0"),
        sa.Column("expires_at", sa.DateTime, nullable=False),
        sa.Column("used", sa.Boolean, server_default=sa.false()),
        sa.Column("created_at", sa.DateTime, server_default=NOW),
    )
    # Les anciens codes de réinitialisation étaient stockés en clair : on les invalide.
    op.execute(sa.text("UPDATE password_resets SET used = :vrai WHERE used = :faux AND length(otp) < 64")
               .bindparams(vrai=True, faux=False))
    assurer_table(
        "payments",
        sa.Column("id", sa.Uuid, primary_key=True),
        sa.Column("reference", sa.String, unique=True, nullable=False),
        sa.Column("organization_id", sa.Uuid, sa.ForeignKey("organizations.id"), nullable=False),
        sa.Column("user_id", sa.Uuid, sa.ForeignKey("profiles.id"), nullable=False),
        sa.Column("plan", sa.String, nullable=False),
        sa.Column("amount", sa.Integer, nullable=False),
        sa.Column("currency", sa.String, nullable=False),
        sa.Column("status", sa.String, nullable=False, server_default="pending"),
        sa.Column("provider_ref", sa.String),
        sa.Column("provider_payload", sa.JSON, server_default=sa.text("'{}'")),
        sa.Column("created_at", sa.DateTime, server_default=NOW),
        sa.Column("updated_at", sa.DateTime, server_default=NOW),
    )
    for nom, table, cols in [
        ("ix_profiles_organization_id", "profiles", ["organization_id"]),
        ("ix_analyses_user_id", "analyses", ["user_id"]),
        ("ix_analyses_organization_id", "analyses", ["organization_id"]),
        ("ix_analyses_created_at", "analyses", ["created_at"]),
        ("ix_audit_logs_user_id", "audit_logs", ["user_id"]),
        ("ix_audit_logs_organization_id", "audit_logs", ["organization_id"]),
        ("ix_audit_logs_created_at", "audit_logs", ["created_at"]),
        ("ix_uploads_user_id", "uploads", ["user_id"]),
        ("ix_payments_organization_id", "payments", ["organization_id"]),
        ("ix_payments_status", "payments", ["status"]),
    ]:
        assurer_index(nom, table, cols)


def downgrade() -> None:
    # Revenir avant 0001 supprimerait toutes les données de production (utilisateurs,
    # paiements, journal d'audit). Refus délibéré : restaurer une sauvegarde à la place.
    raise RuntimeError("Retour avant la migration 0001 interdit : restaurer une sauvegarde de la base.")
