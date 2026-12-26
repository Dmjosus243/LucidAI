import datetime
import logging
import time
import uuid
from pathlib import Path

from sqlalchemy import (
    JSON, Boolean, CheckConstraint, Column, Date, DateTime, Float, ForeignKey, Index, Integer, Numeric,
    String, Text, UniqueConstraint, Uuid, create_engine, text,
)
from sqlalchemy.orm import backref, declarative_base, relationship, sessionmaker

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


# ---------- MODULE COMPTABLE ----------
# Le schéma est géré par Alembic (migrations/versions) : toute modification d'un
# modèle ci-dessous exige une migration.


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
    """Écriture comptable. Ses lignes sont dans journal_entry_lines (montants en CDF)."""
    __tablename__ = "journal_entries"

    id = Column(Uuid, primary_key=True, default=uuid.uuid4)
    organization_id = Column(Uuid, ForeignKey("organizations.id"), nullable=True, index=True)
    user_id = Column(Uuid, ForeignKey("profiles.id"), nullable=False)
    entry_ref = Column(String, nullable=False)
    date = Column(Date, nullable=True, index=True)
    label = Column(String, nullable=True)
    journal_code = Column(String(4), default="OD")  # CA | BQ | AC | VE | OD
    # Devise de saisie et taux vers le CDF (1 pour le CDF). Les lignes sont en CDF.
    currency = Column(String(3), default="CDF")
    exchange_rate = Column(Numeric(18, 6), nullable=False, default=1)
    source = Column(String, default="manuel")  # ocr | recon | predicted | manuel
    confidence = Column(Float, default=0.0)
    # pending | validated | rejected | a_corriger (écriture ancienne inconvertible)
    status = Column(String, default="pending")
    validated_by = Column(Uuid, ForeignKey("profiles.id"), nullable=True)
    validated_at = Column(DateTime, nullable=True)
    # Les deux écritures d'un virement de fonds (compte 585) partagent cette référence
    transfer_ref = Column(String, nullable=True, index=True)
    # Numéro définitif, attribué à la validation : CA-2026-000123 (continu, sans trou)
    numero = Column(String(20), nullable=True)
    # Contre-passation : pointe vers l'écriture validée qu'elle annule
    reverses_id = Column(Uuid, ForeignKey("journal_entries.id"), nullable=True)
    created_at = Column(DateTime, default=utcnow)

    reverses = relationship("JournalEntry", remote_side=[id], foreign_keys=[reverses_id],
                            backref=backref("reversed_by", uselist=False))
    lines = relationship("JournalEntryLine", back_populates="entry", order_by="JournalEntryLine.line_no",
                         cascade="all, delete-orphan", lazy="selectin")


class JournalEntryLine(Base):
    """Ligne d'écriture : débit OU crédit, en CDF (Numeric, jamais float)."""
    __tablename__ = "journal_entry_lines"

    id = Column(Uuid, primary_key=True, default=uuid.uuid4)
    entry_id = Column(Uuid, ForeignKey("journal_entries.id", ondelete="CASCADE"), nullable=False, index=True)
    line_no = Column(Integer, nullable=False)
    account_id = Column(Uuid, ForeignKey("chart_of_accounts.id"), nullable=False, index=True)
    label = Column(String(200), nullable=False, default="")
    debit = Column(Numeric(18, 2), nullable=False, default=0)
    credit = Column(Numeric(18, 2), nullable=False, default=0)
    # Montants dans la devise de l'écriture (NULL si l'écriture est en CDF)
    debit_devise = Column(Numeric(18, 2), nullable=True)
    credit_devise = Column(Numeric(18, 2), nullable=True)

    entry = relationship("JournalEntry", back_populates="lines")
    account = relationship("ChartOfAccount", lazy="joined")

    __table_args__ = (
        CheckConstraint(
            "debit >= 0 AND credit >= 0 AND ((debit > 0 AND credit = 0) OR (credit > 0 AND debit = 0))",
            name="ck_ligne_debit_ou_credit"),
        UniqueConstraint("entry_id", "line_no", name="uq_ligne_numero"),
    )


class Journal(Base):
    """Journal comptable de l'organisation : CA, BQ, AC, VE, OD."""
    __tablename__ = "journals"

    id = Column(Uuid, primary_key=True, default=uuid.uuid4)
    organization_id = Column(Uuid, ForeignKey("organizations.id"), nullable=False)
    code = Column(String(4), nullable=False)
    name = Column(String(80), nullable=False)
    created_at = Column(DateTime, default=utcnow)

    __table_args__ = (UniqueConstraint("organization_id", "code", name="uq_journal_org_code"),)


class JournalSequence(Base):
    """Dernier numéro attribué, par organisation, journal et exercice."""
    __tablename__ = "journal_sequences"

    id = Column(Uuid, primary_key=True, default=uuid.uuid4)
    organization_id = Column(Uuid, ForeignKey("organizations.id"), nullable=False)
    journal_code = Column(String(4), nullable=False)
    year = Column(Integer, nullable=False)
    last_number = Column(Integer, nullable=False, default=0)

    __table_args__ = (
        UniqueConstraint("organization_id", "journal_code", "year", name="uq_sequence_org_journal_annee"),
    )


class FiscalYear(Base):
    """Exercice comptable (année civile)."""
    __tablename__ = "fiscal_years"

    id = Column(Uuid, primary_key=True, default=uuid.uuid4)
    organization_id = Column(Uuid, ForeignKey("organizations.id"), nullable=False)
    year = Column(Integer, nullable=False)
    start_date = Column(Date, nullable=False)
    end_date = Column(Date, nullable=False)
    status = Column(String(10), nullable=False, default="open")
    created_at = Column(DateTime, default=utcnow)

    __table_args__ = (UniqueConstraint("organization_id", "year", name="uq_exercice_org_annee"),)


class AccountingPeriod(Base):
    """Période mensuelle. Fermée : aucune création, modification ni suppression d'écriture."""
    __tablename__ = "accounting_periods"

    id = Column(Uuid, primary_key=True, default=uuid.uuid4)
    organization_id = Column(Uuid, ForeignKey("organizations.id"), nullable=False)
    fiscal_year_id = Column(Uuid, ForeignKey("fiscal_years.id"), nullable=False)
    start_date = Column(Date, nullable=False)
    end_date = Column(Date, nullable=False)
    status = Column(String(10), nullable=False, default="open")  # open | closed
    closed_by = Column(Uuid, ForeignKey("profiles.id"), nullable=True)
    closed_at = Column(DateTime, nullable=True)

    __table_args__ = (UniqueConstraint("organization_id", "start_date", name="uq_periode_org_debut"),)


class CashCount(Base):
    """Billetage : comptage physique de la caisse d'une devise, comparé au solde théorique."""
    __tablename__ = "cash_counts"

    id = Column(Uuid, primary_key=True, default=uuid.uuid4)
    organization_id = Column(Uuid, ForeignKey("organizations.id"), nullable=False, index=True)
    count_date = Column(Date, nullable=False)
    currency = Column(String(3), nullable=False)
    account_number = Column(String(20), nullable=False)
    counted_total = Column(Numeric(18, 2), nullable=False)
    theoretical_total = Column(Numeric(18, 2), nullable=False)
    difference = Column(Numeric(18, 2), nullable=False)  # compté - théorique
    # Écriture d'écart (en attente jusqu'à validation par un gestionnaire)
    entry_id = Column(Uuid, ForeignKey("journal_entries.id", ondelete="SET NULL"), nullable=True)
    created_by = Column(Uuid, ForeignKey("profiles.id"), nullable=False)
    created_at = Column(DateTime, default=utcnow)

    lines = relationship("CashCountLine", order_by="CashCountLine.denomination.desc()",
                         cascade="all, delete-orphan", lazy="selectin")
    entry = relationship("JournalEntry")


class CashCountLine(Base):
    __tablename__ = "cash_count_lines"

    id = Column(Uuid, primary_key=True, default=uuid.uuid4)
    count_id = Column(Uuid, ForeignKey("cash_counts.id", ondelete="CASCADE"), nullable=False)
    denomination = Column(Numeric(18, 2), nullable=False)
    quantity = Column(Integer, nullable=False)

    __table_args__ = (
        CheckConstraint("quantity >= 0", name="ck_billetage_quantite"),
        CheckConstraint("denomination > 0", name="ck_billetage_coupure"),
        UniqueConstraint("count_id", "denomination", name="uq_billetage_coupure"),
    )


class ExchangeRate(Base):
    """Taux de change saisi par l'organisation : 1 unité de devise = `rate` CDF."""
    __tablename__ = "exchange_rates"

    id = Column(Uuid, primary_key=True, default=uuid.uuid4)
    organization_id = Column(Uuid, ForeignKey("organizations.id"), nullable=False)
    rate_date = Column(Date, nullable=False)
    currency = Column(String(3), nullable=False)
    rate = Column(Numeric(18, 6), nullable=False)
    source = Column(String(120), nullable=False)
    created_by = Column(Uuid, ForeignKey("profiles.id"), nullable=True)
    created_at = Column(DateTime, default=utcnow)

    __table_args__ = (
        UniqueConstraint("organization_id", "rate_date", "currency", name="uq_taux_org_date_devise"),
        CheckConstraint("rate > 0", name="ck_taux_positif"),
    )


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

ALEMBIC_INI = Path(__file__).resolve().parent / "alembic.ini"


def _alembic_config():
    from alembic.config import Config as AlembicConfig

    cfg = AlembicConfig(str(ALEMBIC_INI))
    cfg.attributes["url"] = config.DATABASE_MIGRATIONS_URL or SQLALCHEMY_DATABASE_URL
    return cfg


def migrer_base() -> None:
    """Applique toutes les migrations Alembic (alembic upgrade head)."""
    from alembic import command

    command.upgrade(_alembic_config(), "head")


def version_base() -> tuple[str | None, str]:
    """(version actuelle de la base, dernière version connue du code)."""
    from alembic.runtime.migration import MigrationContext
    from alembic.script import ScriptDirectory

    head = ScriptDirectory.from_config(_alembic_config()).get_current_head()
    with engine.connect() as conn:
        actuelle = MigrationContext.configure(conn).get_current_revision()
    return actuelle, head


def init_db() -> None:
    """Prépare les dossiers et vérifie le schéma de la base.

    - Développement et tests : les migrations sont appliquées automatiquement.
    - Production : elles ne le sont JAMAIS au démarrage (pas de modification des
      données de production sans intervention humaine). Si la base n'est pas à jour,
      le serveur refuse de démarrer : lancer `alembic upgrade head` d'abord.
    """
    config.UPLOADS_DIR.mkdir(parents=True, exist_ok=True)
    config.REPORTS_DIR.mkdir(parents=True, exist_ok=True)
    if config.IS_DEV:
        migrer_base()
        logger.info("Base à jour (migrations appliquées)")
        return
    actuelle, head = version_base()
    if actuelle != head:
        raise RuntimeError(
            f"Schéma de base en version {actuelle!r}, attendu {head!r} : lancer "
            "`cd Backend && alembic upgrade head` (voir docs/MISE_EN_PRODUCTION_COMPTABILITE.md)."
        )
    logger.info("Base à jour (version %s)", actuelle)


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
