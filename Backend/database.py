import datetime
import logging
import time
import uuid

from sqlalchemy import (
    JSON, Boolean, Column, DateTime, Float, ForeignKey, Index, Integer, String,
    Uuid, create_engine, text,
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
