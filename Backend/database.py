import datetime
import logging
import time
import uuid

from sqlalchemy import (
    JSON, Boolean, Column, DateTime, Float, ForeignKey, Index, Integer, String,
    Text, UniqueConstraint, Uuid, create_engine, text,
)
from sqlalchemy.orm import declarative_base, relationship, sessionmaker

from config import config

logger = logging.getLogger(__name__)

SQLALCHEMY_DATABASE_URL = config.DATABASE_URL
IS_SQLITE = SQLALCHEMY_DATABASE_URL.startswith("sqlite")


def utcnow() -> datetime.datetime:
    """Date UTC naïve (compatible avec les colonnes TIMESTAMP existantes)."""
    return datetime.datetime.now(datetime.timezone.utc).replace(tzinfo=None)


if IS_SQLITE:
    engine = create_engine(SQLALCHEMY_DATABASE_URL, connect_args={"check_same_thread": False})
else:
    # pool_pre_ping : les connexions inactives sont souvent coupées par le pooler Supabase
    engine = create_engine(
        SQLALCHEMY_DATABASE_URL,
        connect_args=(
            {"sslmode": "require", "options": "-c statement_timeout=15000"}
            if "supabase" in SQLALCHEMY_DATABASE_URL
            else {}
        ),
        pool_pre_ping=True,
        pool_recycle=300,
        pool_timeout=10,
        max_overflow=5,
    )

SessionLocal = sessionmaker(autocommit=False, autoflush=False, bind=engine)
Base = declarative_base()

# ---------- MODÈLES ----------


class Organization(Base):
    __tablename__ = "organizations"

    id = Column(Uuid, primary_key=True, default=uuid.uuid4)
    name = Column(String, nullable=False)
    subscription_tier = Column(String, default="free")
    subscription_status = Column(String, default="inactive")
    subscription_expires_at = Column(DateTime, nullable=True)
    # Colonnes historiques (Stripe n'est plus utilisé) conservées pour compatibilité
    stripe_customer_id = Column(String, nullable=True)
    stripe_subscription_id = Column(String, nullable=True)
    created_at = Column(DateTime, default=utcnow)

    users = relationship("Profile", back_populates="organization")
    analyses = relationship("Analysis", back_populates="organization")

    def effective_tier(self) -> str:
        """Niveau réellement actif : un abonnement expiré redevient 'free'."""
        if self.subscription_tier in (None, "", "free"):
            return "free"
        if self.subscription_expires_at and self.subscription_expires_at < utcnow():
            return "free"
        return self.subscription_tier


class Profile(Base):
    __tablename__ = "profiles"

    id = Column(Uuid, primary_key=True, default=uuid.uuid4)
    organization_id = Column(Uuid, ForeignKey("organizations.id"), nullable=True, index=True)
    email = Column(String, unique=True, nullable=False)
    hashed_password = Column(String, nullable=False)
    full_name = Column(String)
    role = Column(String, default="auditor")
    is_active = Column(Boolean, default=True)
    # Incrémenté à chaque changement de mot de passe / rôle / désactivation :
    # tous les jetons émis auparavant deviennent invalides.
    token_version = Column(Integer, default=0, nullable=False)
    invited_by = Column(Uuid, ForeignKey("profiles.id"), nullable=True)
    created_at = Column(DateTime, default=utcnow)

    organization = relationship("Organization", back_populates="users")
    analyses = relationship("Analysis", back_populates="user")


class Upload(Base):
    """Fichier importé, stocké sur disque (hors dépôt) en attendant son analyse."""
    __tablename__ = "uploads"

    id = Column(Uuid, primary_key=True, default=uuid.uuid4)
    user_id = Column(Uuid, ForeignKey("profiles.id"), nullable=False, index=True)
    organization_id = Column(Uuid, ForeignKey("organizations.id"), nullable=True)
    filename = Column(String, nullable=False)
    storage_path = Column(String, nullable=False)
    size_bytes = Column(Integer, default=0)
    sha256 = Column(String)
    rows = Column(Integer, default=0)
    created_at = Column(DateTime, default=utcnow)
    consumed = Column(Boolean, default=False)


class Analysis(Base):
    __tablename__ = "analyses"

    id = Column(Uuid, primary_key=True, default=uuid.uuid4)
    user_id = Column(Uuid, ForeignKey("profiles.id"), nullable=False, index=True)
    organization_id = Column(Uuid, ForeignKey("organizations.id"), nullable=True, index=True)
    file_id = Column(String)
    filename = Column(String)
    file_sha256 = Column(String)
    status = Column(String, default="pending")  # pending | processing | done | error
    risk_score = Column(Float, default=0.0)
    anomalies = Column(JSON, default=list)
    data_quality = Column(JSON, default=list)
    llm_status = Column(String, default="")
    engine_version = Column(String, default="")
    error_message = Column(String, default="")
    report_path = Column(String, default="")
    created_at = Column(DateTime, default=utcnow, index=True)
    completed_at = Column(DateTime, nullable=True)

    user = relationship("Profile", back_populates="analyses")
    organization = relationship("Organization", back_populates="analyses")


class AuditLog(Base):
    __tablename__ = "audit_logs"

    id = Column(Uuid, primary_key=True, default=uuid.uuid4)
    user_id = Column(Uuid, ForeignKey("profiles.id"), nullable=True, index=True)
    organization_id = Column(Uuid, nullable=True, index=True)
    action = Column(String, nullable=False)
    details = Column(JSON, default=dict)
    ip_address = Column(String)
    created_at = Column(DateTime, default=utcnow, index=True)

    user = relationship("Profile")


class PasswordReset(Base):
    __tablename__ = "password_resets"

    id = Column(Uuid, primary_key=True, default=uuid.uuid4)
    user_id = Column(Uuid, ForeignKey("profiles.id"), nullable=False)
    # Le code n'est JAMAIS stocké en clair : HMAC-SHA256(SECRET_KEY, code)
    otp = Column(String, nullable=False)
    attempts = Column(Integer, default=0, nullable=False)
    expires_at = Column(DateTime, nullable=False)
    used = Column(Boolean, default=False)
    created_at = Column(DateTime, default=utcnow)


class Payment(Base):
    """Chaque tentative de paiement est enregistrée AVANT la redirection vers MaishaPay."""
    __tablename__ = "payments"

    id = Column(Uuid, primary_key=True, default=uuid.uuid4)
    reference = Column(String, unique=True, nullable=False)
    organization_id = Column(Uuid, ForeignKey("organizations.id"), nullable=False, index=True)
    user_id = Column(Uuid, ForeignKey("profiles.id"), nullable=False)
    plan = Column(String, nullable=False)
    amount = Column(Integer, nullable=False)
    currency = Column(String, nullable=False)
    # pending -> paid | failed | to_verify ; paid est le seul statut qui active un plan
    status = Column(String, default="pending", nullable=False)
    provider_ref = Column(String, nullable=True)
    provider_payload = Column(JSON, default=dict)
    created_at = Column(DateTime, default=utcnow)
    updated_at = Column(DateTime, default=utcnow, onupdate=utcnow)


Index("ix_payments_status", Payment.status)


# ---------- MODULE COMPTABLE (repris de feature/audit-ai-2026) ----------
# Montants en Float et lignes d'écriture en JSON : provisoire, remplacés au Lot 2
# (Numeric(18,2), table journal_entry_lines, migrations Alembic).


class OCRDocument(Base):
    """Document soumis à l'OCR puis validé par un humain."""
    __tablename__ = "ocr_documents"

    id = Column(Uuid, primary_key=True, default=uuid.uuid4)
    organization_id = Column(Uuid, ForeignKey("organizations.id"), nullable=True, index=True)
    user_id = Column(Uuid, ForeignKey("profiles.id"), nullable=False)
    filename = Column(String, nullable=False)
    status = Column(String, default="pending")  # pending | validated | rejected
    engine = Column(String, default="transparent")
    extracted_json = Column(JSON, default=list)
    validated_json = Column(JSON, nullable=True)
    confidence = Column(Float, default=0.0)
    created_at = Column(DateTime, default=utcnow)
    validated_at = Column(DateTime, nullable=True)
    validated_by = Column(Uuid, ForeignKey("profiles.id"), nullable=True)


class JournalEntry(Base):
    """Écriture comptable (OCR, rapprochement, prédiction ou saisie manuelle)."""
    __tablename__ = "journal_entries"

    id = Column(Uuid, primary_key=True, default=uuid.uuid4)
    organization_id = Column(Uuid, ForeignKey("organizations.id"), nullable=True, index=True)
    user_id = Column(Uuid, ForeignKey("profiles.id"), nullable=False)
    entry_ref = Column(String, nullable=False)
    date = Column(String, nullable=True)
    source = Column(String, default="manuel")  # ocr | recon | predicted | manuel
    confidence = Column(Float, default=0.0)
    # Lignes : [{"account_number", "debit", "credit", "label"}] (format unique, voir engine/ecritures.py)
    lines = Column(JSON, default=list)
    status = Column(String, default="pending")  # pending | validated | rejected
    validated_by = Column(Uuid, ForeignKey("profiles.id"), nullable=True)
    label = Column(String, nullable=True)
    journal_code = Column(String(4), default="OD")  # CA | BQ | AC | VE | OD
    currency = Column(String(3), default="CDF")
    # Les deux écritures d'un virement de fonds (compte 585) partagent cette référence
    transfer_ref = Column(String, nullable=True, index=True)
    validated_at = Column(DateTime, nullable=True)
    created_at = Column(DateTime, default=utcnow)


class BankAccount(Base):
    __tablename__ = "bank_accounts"

    id = Column(Uuid, primary_key=True, default=uuid.uuid4)
    organization_id = Column(Uuid, ForeignKey("organizations.id"), nullable=True, index=True)
    bank_code = Column(String, nullable=True)
    label = Column(String, nullable=True)
    currency = Column(String, default="CDF")
    provider = Column(String, default="generic")
    last_sync_at = Column(DateTime, nullable=True)
    config = Column(JSON, default=dict)
    created_at = Column(DateTime, default=utcnow)


class BankStatement(Base):
    __tablename__ = "bank_statements"

    id = Column(Uuid, primary_key=True, default=uuid.uuid4)
    organization_id = Column(Uuid, ForeignKey("organizations.id"), nullable=True, index=True)
    account_id = Column(Uuid, ForeignKey("bank_accounts.id"), nullable=True)
    date_range = Column(String, nullable=True)
    source = Column(String, default="upload")
    raw = Column(JSON, default=list)
    imported_by = Column(Uuid, ForeignKey("profiles.id"), nullable=True)
    created_at = Column(DateTime, default=utcnow)


class ReconciliationItem(Base):
    __tablename__ = "reconciliation_items"

    id = Column(Uuid, primary_key=True, default=uuid.uuid4)
    organization_id = Column(Uuid, ForeignKey("organizations.id"), nullable=True, index=True)
    statement_id = Column(Uuid, ForeignKey("bank_statements.id"), nullable=True)
    statement_line = Column(JSON, default=dict)
    entry_id = Column(Uuid, ForeignKey("journal_entries.id"), nullable=True)
    status = Column(String, default="unmatched")  # matched | unmatched | auto
    confidence = Column(Float, default=0.0)
    matched_at = Column(DateTime, nullable=True)
    matched_by = Column(Uuid, ForeignKey("profiles.id"), nullable=True)
    created_at = Column(DateTime, default=utcnow)


class ChatSession(Base):
    __tablename__ = "chat_sessions"

    id = Column(Uuid, primary_key=True, default=uuid.uuid4)
    organization_id = Column(Uuid, ForeignKey("organizations.id"), nullable=True, index=True)
    user_id = Column(Uuid, ForeignKey("profiles.id"), nullable=False)
    title = Column(String, default="Nouvelle conversation")
    created_at = Column(DateTime, default=utcnow)


class ChatMessage(Base):
    __tablename__ = "chat_messages"

    id = Column(Uuid, primary_key=True, default=uuid.uuid4)
    session_id = Column(Uuid, ForeignKey("chat_sessions.id"), nullable=False, index=True)
    role = Column(String, nullable=False)  # user | assistant
    content = Column(Text, nullable=False)
    context = Column(JSON, default=dict)
    created_at = Column(DateTime, default=utcnow)


class WebhookEvent(Base):
    __tablename__ = "webhook_events"

    id = Column(Uuid, primary_key=True, default=uuid.uuid4)
    event_key = Column(String, unique=True, nullable=True)
    organization_id = Column(Uuid, ForeignKey("organizations.id"), nullable=True, index=True)
    provider = Column(String, default="generic")
    event_type = Column(String, nullable=True)
    payload = Column(JSON, default=dict)
    status = Column(String, default="received")  # received | processed | failed
    received_at = Column(DateTime, default=utcnow)
    processed_at = Column(DateTime, nullable=True)


class ChartOfAccount(Base):
    __tablename__ = "chart_of_accounts"

    id = Column(Uuid, primary_key=True, default=uuid.uuid4)
    organization_id = Column(Uuid, ForeignKey("organizations.id"), nullable=False, index=True)
    account_number = Column(String(20), nullable=False)
    account_name = Column(String, nullable=False)
    account_type = Column(String(20))  # nature : actif | passif | charge | produit | hors_bilan | analytique
    parent_id = Column(Uuid, ForeignKey("chart_of_accounts.id"), nullable=True)
    is_active = Column(Boolean, default=True, nullable=False)
    created_at = Column(DateTime, default=utcnow)

    __table_args__ = (UniqueConstraint("organization_id", "account_number", name="uq_chart_org_account"),)

# ---------- INITIALISATION ----------

# Pour PostgreSQL/Supabase on garde du SQL brut idempotent : create_all() fait de
# l'introspection très lente sur le pooler Supabase. La cible à terme est Alembic.
_PG_DDL = [
    """CREATE TABLE IF NOT EXISTS organizations (
        id UUID PRIMARY KEY, name VARCHAR NOT NULL,
        subscription_tier VARCHAR DEFAULT 'free', subscription_status VARCHAR DEFAULT 'inactive',
        subscription_expires_at TIMESTAMP,
        stripe_customer_id VARCHAR, stripe_subscription_id VARCHAR,
        created_at TIMESTAMP DEFAULT now())""",
    """CREATE TABLE IF NOT EXISTS profiles (
        id UUID PRIMARY KEY, organization_id UUID REFERENCES organizations(id),
        email VARCHAR UNIQUE NOT NULL, hashed_password VARCHAR NOT NULL, full_name VARCHAR,
        role VARCHAR DEFAULT 'auditor', is_active BOOLEAN DEFAULT TRUE,
        token_version INTEGER NOT NULL DEFAULT 0,
        invited_by UUID REFERENCES profiles(id), created_at TIMESTAMP DEFAULT now())""",
    """CREATE TABLE IF NOT EXISTS uploads (
        id UUID PRIMARY KEY, user_id UUID NOT NULL REFERENCES profiles(id),
        organization_id UUID REFERENCES organizations(id), filename VARCHAR NOT NULL,
        storage_path VARCHAR NOT NULL, size_bytes INTEGER DEFAULT 0, sha256 VARCHAR,
        rows INTEGER DEFAULT 0, created_at TIMESTAMP DEFAULT now(), consumed BOOLEAN DEFAULT FALSE)""",
    """CREATE TABLE IF NOT EXISTS analyses (
        id UUID PRIMARY KEY, user_id UUID NOT NULL REFERENCES profiles(id),
        organization_id UUID REFERENCES organizations(id), file_id VARCHAR, filename VARCHAR,
        file_sha256 VARCHAR, status VARCHAR DEFAULT 'pending', risk_score FLOAT DEFAULT 0,
        anomalies JSON DEFAULT '[]', data_quality JSON DEFAULT '[]', llm_status VARCHAR DEFAULT '',
        engine_version VARCHAR DEFAULT '', error_message VARCHAR DEFAULT '',
        report_path VARCHAR DEFAULT '', created_at TIMESTAMP DEFAULT now(), completed_at TIMESTAMP)""",
    """CREATE TABLE IF NOT EXISTS audit_logs (
        id UUID PRIMARY KEY, user_id UUID REFERENCES profiles(id), organization_id UUID,
        action VARCHAR NOT NULL, details JSON DEFAULT '{}', ip_address VARCHAR,
        created_at TIMESTAMP DEFAULT now())""",
    """CREATE TABLE IF NOT EXISTS password_resets (
        id UUID PRIMARY KEY, user_id UUID NOT NULL REFERENCES profiles(id),
        otp VARCHAR NOT NULL, attempts INTEGER NOT NULL DEFAULT 0,
        expires_at TIMESTAMP NOT NULL, used BOOLEAN DEFAULT FALSE, created_at TIMESTAMP DEFAULT now())""",
    """CREATE TABLE IF NOT EXISTS payments (
        id UUID PRIMARY KEY, reference VARCHAR UNIQUE NOT NULL,
        organization_id UUID NOT NULL REFERENCES organizations(id),
        user_id UUID NOT NULL REFERENCES profiles(id), plan VARCHAR NOT NULL,
        amount INTEGER NOT NULL, currency VARCHAR NOT NULL, status VARCHAR NOT NULL DEFAULT 'pending',
        provider_ref VARCHAR, provider_payload JSON DEFAULT '{}',
        created_at TIMESTAMP DEFAULT now(), updated_at TIMESTAMP DEFAULT now())""",
    # --- Module comptable : nouvelles tables uniquement (aucune table existante modifiée)
    """CREATE TABLE IF NOT EXISTS ocr_documents (
        id UUID PRIMARY KEY, organization_id UUID REFERENCES organizations(id),
        user_id UUID NOT NULL REFERENCES profiles(id), filename VARCHAR NOT NULL,
        status VARCHAR DEFAULT 'pending', engine VARCHAR DEFAULT 'transparent',
        extracted_json JSON DEFAULT '[]', validated_json JSON, confidence FLOAT DEFAULT 0,
        created_at TIMESTAMP DEFAULT now(), validated_at TIMESTAMP,
        validated_by UUID REFERENCES profiles(id))""",
    """CREATE TABLE IF NOT EXISTS journal_entries (
        id UUID PRIMARY KEY, organization_id UUID REFERENCES organizations(id),
        user_id UUID NOT NULL REFERENCES profiles(id), entry_ref VARCHAR NOT NULL, date VARCHAR,
        source VARCHAR DEFAULT 'manuel', confidence FLOAT DEFAULT 0, lines JSON DEFAULT '[]',
        status VARCHAR DEFAULT 'pending', validated_by UUID REFERENCES profiles(id),
        label VARCHAR, journal_code VARCHAR(4) DEFAULT 'OD', currency VARCHAR(3) DEFAULT 'CDF',
        transfer_ref VARCHAR, validated_at TIMESTAMP,
        created_at TIMESTAMP DEFAULT now())""",
    """CREATE TABLE IF NOT EXISTS bank_accounts (
        id UUID PRIMARY KEY, organization_id UUID REFERENCES organizations(id),
        bank_code VARCHAR, label VARCHAR, currency VARCHAR DEFAULT 'CDF',
        provider VARCHAR DEFAULT 'generic', last_sync_at TIMESTAMP, config JSON DEFAULT '{}',
        created_at TIMESTAMP DEFAULT now())""",
    """CREATE TABLE IF NOT EXISTS bank_statements (
        id UUID PRIMARY KEY, organization_id UUID REFERENCES organizations(id),
        account_id UUID REFERENCES bank_accounts(id), date_range VARCHAR,
        source VARCHAR DEFAULT 'upload', raw JSON DEFAULT '[]',
        imported_by UUID REFERENCES profiles(id), created_at TIMESTAMP DEFAULT now())""",
    """CREATE TABLE IF NOT EXISTS reconciliation_items (
        id UUID PRIMARY KEY, organization_id UUID REFERENCES organizations(id),
        statement_id UUID REFERENCES bank_statements(id), statement_line JSON DEFAULT '{}',
        entry_id UUID REFERENCES journal_entries(id), status VARCHAR DEFAULT 'unmatched',
        confidence FLOAT DEFAULT 0, matched_at TIMESTAMP, matched_by UUID REFERENCES profiles(id),
        created_at TIMESTAMP DEFAULT now())""",
    """CREATE TABLE IF NOT EXISTS chat_sessions (
        id UUID PRIMARY KEY, organization_id UUID REFERENCES organizations(id),
        user_id UUID NOT NULL REFERENCES profiles(id),
        title VARCHAR DEFAULT 'Nouvelle conversation', created_at TIMESTAMP DEFAULT now())""",
    """CREATE TABLE IF NOT EXISTS chat_messages (
        id UUID PRIMARY KEY, session_id UUID NOT NULL REFERENCES chat_sessions(id),
        role VARCHAR NOT NULL, content TEXT NOT NULL, context JSON DEFAULT '{}',
        created_at TIMESTAMP DEFAULT now())""",
    """CREATE TABLE IF NOT EXISTS webhook_events (
        id UUID PRIMARY KEY, event_key VARCHAR UNIQUE, organization_id UUID REFERENCES organizations(id),
        provider VARCHAR DEFAULT 'generic', event_type VARCHAR, payload JSON DEFAULT '{}',
        status VARCHAR DEFAULT 'received', received_at TIMESTAMP DEFAULT now(), processed_at TIMESTAMP)""",
    """CREATE TABLE IF NOT EXISTS chart_of_accounts (
        id UUID PRIMARY KEY, organization_id UUID NOT NULL REFERENCES organizations(id),
        account_number VARCHAR(20) NOT NULL, account_name VARCHAR NOT NULL, account_type VARCHAR(20),
        parent_id UUID REFERENCES chart_of_accounts(id), is_active BOOLEAN NOT NULL DEFAULT TRUE,
        created_at TIMESTAMP DEFAULT now(),
        CONSTRAINT uq_chart_org_account UNIQUE (organization_id, account_number))""",
]

_PG_MIGRATIONS = [
    "ALTER TABLE organizations ADD COLUMN IF NOT EXISTS subscription_status VARCHAR DEFAULT 'inactive'",
    "ALTER TABLE organizations ADD COLUMN IF NOT EXISTS subscription_expires_at TIMESTAMP",
    "ALTER TABLE organizations ADD COLUMN IF NOT EXISTS stripe_customer_id VARCHAR",
    "ALTER TABLE organizations ADD COLUMN IF NOT EXISTS stripe_subscription_id VARCHAR",
    "ALTER TABLE profiles DROP CONSTRAINT IF EXISTS profiles_id_fkey",
    "ALTER TABLE profiles ADD COLUMN IF NOT EXISTS email VARCHAR",
    "ALTER TABLE profiles ADD COLUMN IF NOT EXISTS hashed_password VARCHAR",
    "ALTER TABLE profiles ADD COLUMN IF NOT EXISTS is_active BOOLEAN DEFAULT TRUE",
    "ALTER TABLE profiles ADD COLUMN IF NOT EXISTS invited_by UUID",
    "ALTER TABLE profiles ADD COLUMN IF NOT EXISTS token_version INTEGER NOT NULL DEFAULT 0",
    "ALTER TABLE analyses ADD COLUMN IF NOT EXISTS completed_at TIMESTAMP",
    "ALTER TABLE analyses ADD COLUMN IF NOT EXISTS file_sha256 VARCHAR",
    "ALTER TABLE analyses ADD COLUMN IF NOT EXISTS data_quality JSON DEFAULT '[]'",
    "ALTER TABLE analyses ADD COLUMN IF NOT EXISTS llm_status VARCHAR DEFAULT ''",
    "ALTER TABLE analyses ADD COLUMN IF NOT EXISTS engine_version VARCHAR DEFAULT ''",
    "ALTER TABLE analyses ADD COLUMN IF NOT EXISTS error_message VARCHAR DEFAULT ''",
    "ALTER TABLE audit_logs ADD COLUMN IF NOT EXISTS organization_id UUID",
    "ALTER TABLE password_resets ADD COLUMN IF NOT EXISTS attempts INTEGER NOT NULL DEFAULT 0",
    # Les anciens OTP étaient stockés en clair : on les invalide tous.
    "UPDATE password_resets SET used = TRUE WHERE used = FALSE AND length(otp) < 64",
    "CREATE INDEX IF NOT EXISTS ix_profiles_organization_id ON profiles (organization_id)",
    "CREATE INDEX IF NOT EXISTS ix_analyses_user_id ON analyses (user_id)",
    "CREATE INDEX IF NOT EXISTS ix_analyses_organization_id ON analyses (organization_id)",
    "CREATE INDEX IF NOT EXISTS ix_analyses_created_at ON analyses (created_at)",
    "CREATE INDEX IF NOT EXISTS ix_audit_logs_user_id ON audit_logs (user_id)",
    "CREATE INDEX IF NOT EXISTS ix_audit_logs_organization_id ON audit_logs (organization_id)",
    "CREATE INDEX IF NOT EXISTS ix_audit_logs_created_at ON audit_logs (created_at)",
    "CREATE INDEX IF NOT EXISTS ix_uploads_user_id ON uploads (user_id)",
    "CREATE INDEX IF NOT EXISTS ix_payments_organization_id ON payments (organization_id)",
    "CREATE INDEX IF NOT EXISTS ix_payments_status ON payments (status)",
    # Lot 1 : colonnes ajoutées à journal_entries (table créée au Lot 0)
    "ALTER TABLE journal_entries ADD COLUMN IF NOT EXISTS label VARCHAR",
    "ALTER TABLE journal_entries ADD COLUMN IF NOT EXISTS journal_code VARCHAR(4) DEFAULT 'OD'",
    "ALTER TABLE journal_entries ADD COLUMN IF NOT EXISTS currency VARCHAR(3) DEFAULT 'CDF'",
    "ALTER TABLE journal_entries ADD COLUMN IF NOT EXISTS transfer_ref VARCHAR",
    "ALTER TABLE journal_entries ADD COLUMN IF NOT EXISTS validated_at TIMESTAMP",
    "CREATE INDEX IF NOT EXISTS ix_journal_entries_transfer_ref ON journal_entries (transfer_ref)",
    "CREATE UNIQUE INDEX IF NOT EXISTS uq_chart_org_account_idx ON chart_of_accounts (organization_id, account_number)",
]


def init_db() -> None:
    """Crée les tables et applique les migrations. Lève une erreur en cas d'échec
    (l'application ne doit pas démarrer avec une base incohérente)."""
    config.UPLOADS_DIR.mkdir(parents=True, exist_ok=True)
    config.REPORTS_DIR.mkdir(parents=True, exist_ok=True)

    if IS_SQLITE:
        Base.metadata.create_all(bind=engine)
        logger.info("Base SQLite initialisée")
        return

    with engine.connect() as conn:
        for stmt in _PG_DDL:
            conn.execute(text(stmt))
        conn.commit()
    with engine.connect() as conn:
        for stmt in _PG_MIGRATIONS:
            conn.execute(text(stmt))
        conn.commit()
    logger.info("Base PostgreSQL initialisée")


# ---------- SESSION ----------

def _create_session(retries: int = 3, delay: float = 1.0):
    last_error = None
    for attempt in range(retries):
        db = SessionLocal()
        try:
            db.execute(text("SELECT 1"))
            return db
        except Exception as e:  # connexion coupée par le pooler, etc.
            db.close()
            last_error = e
            logger.warning("Connexion BD, tentative %d échouée : %s", attempt + 1, e)
            time.sleep(delay)
    raise RuntimeError("Base de données indisponible") from last_error


def get_db():
    db = _create_session()
    try:
        yield db
    finally:
        db.close()
