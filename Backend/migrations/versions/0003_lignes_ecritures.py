"""Lot 2 : lignes d'écriture en table, montants Numeric(18,2), dates DATE, taux de change.

- Les lignes JSON de journal_entries deviennent des lignes de journal_entry_lines
  (clé étrangère vers l'écriture et vers le compte, contrainte débit/crédit).
- journal_entries.date passe de VARCHAR à DATE. Une date illisible BLOQUE la
  migration (liste des écritures en erreur) : on ne devine pas une date comptable.
- Une écriture inconvertible (sans compte, déséquilibrée, compte absent du plan de
  l'organisation) passe au statut « a_corriger » : elle reste hors des états.
- Avant toute modification, chaque écriture est copiée telle quelle dans
  journal_entries_archive_lot1 ; le retour arrière (downgrade) la restaure à l'identique.
- PostgreSQL : déclencheurs « écriture validée immuable » et « débit = crédit à la
  validation » (contrôle différé en fin de transaction). SQLite : immuabilité seule.

Revision ID: 0003
Revises: 0002
Create Date: 2026-12-26
"""
import uuid
from datetime import date, datetime
from decimal import ROUND_HALF_UP, Decimal, InvalidOperation

import sqlalchemy as sa
from alembic import op

from migrations.outils import dialecte

revision = "0003"
down_revision = "0002"
branch_labels = None
depends_on = None

CENT = Decimal("0.01")
ARCHIVE = "journal_entries_archive_lot1"

_je = sa.table(
    "journal_entries",
    sa.column("id", sa.Uuid), sa.column("organization_id", sa.Uuid), sa.column("entry_ref", sa.String),
    sa.column("date", sa.String), sa.column("lines", sa.JSON), sa.column("status", sa.String),
    sa.column("date_ecriture", sa.Date),
)
_archive = sa.table(ARCHIVE, sa.column("id", sa.Uuid), sa.column("date_texte", sa.String),
                    sa.column("lines", sa.JSON), sa.column("status", sa.String))
_chart = sa.table("chart_of_accounts", sa.column("id", sa.Uuid), sa.column("organization_id", sa.Uuid),
                  sa.column("account_number", sa.String))
_lignes = sa.table(
    "journal_entry_lines",
    sa.column("id", sa.Uuid), sa.column("entry_id", sa.Uuid), sa.column("line_no", sa.Integer),
    sa.column("account_id", sa.Uuid), sa.column("label", sa.String),
    sa.column("debit", sa.Numeric(18, 2)), sa.column("credit", sa.Numeric(18, 2)),
)


# ---------------------------------------------------------------- conversion

def _date(valeur):
    """(date, erreur). Formats acceptés : AAAA-MM-JJ, JJ/MM/AAAA, AAAA/MM/JJ, JJ-MM-AAAA, AAAAMMJJ."""
    if valeur in (None, ""):
        return None, None
    for fmt in ("%Y-%m-%d", "%d/%m/%Y", "%Y/%m/%d", "%d-%m-%Y", "%Y%m%d"):
        try:
            return datetime.strptime(str(valeur).strip()[:10], fmt).date(), None
        except ValueError:
            continue
    return None, f"date illisible « {valeur} »"


def _montant(v) -> Decimal:
    if v in (None, ""):
        return Decimal("0.00")
    return Decimal(repr(v) if isinstance(v, float) else str(v)).quantize(CENT, rounding=ROUND_HALF_UP)


def _convertir_lignes(lines, comptes: dict) -> list[dict] | None:
    """Lignes prêtes pour journal_entry_lines, ou None si l'écriture est inconvertible."""
    if not isinstance(lines, list) or len(lines) < 2:
        return None
    sortie, total_d, total_c = [], Decimal("0"), Decimal("0")
    for i, ln in enumerate(lines, start=1):
        if not isinstance(ln, dict):
            return None
        numero = str(ln.get("account_number") or ln.get("account") or ln.get("compte") or "").strip()
        if numero not in comptes:
            return None
        try:
            d, c = _montant(ln.get("debit")), _montant(ln.get("credit"))
        except (InvalidOperation, ValueError):
            return None
        if d < 0 or c < 0 or (d > 0 and c > 0) or (d == 0 and c == 0):
            return None
        total_d += d
        total_c += c
        sortie.append({"line_no": i, "account_id": comptes[numero], "debit": d, "credit": c,
                       "label": str(ln.get("label") or ln.get("libelle") or "")[:200]})
    return sortie if total_d == total_c else None


# ---------------------------------------------------------------- déclencheurs

_PG_TRIGGERS = [
    """CREATE OR REPLACE FUNCTION lucidai_ecriture_immuable() RETURNS trigger AS $$
    BEGIN
      IF OLD.status = 'validated' THEN
        RAISE EXCEPTION 'Écriture validée % : modification ou suppression interdite (contre-passation)',
          OLD.entry_ref USING ERRCODE = 'integrity_constraint_violation';
      END IF;
      IF TG_OP = 'DELETE' THEN RETURN OLD; END IF;
      RETURN NEW;
    END $$ LANGUAGE plpgsql""",
    """CREATE TRIGGER trg_ecriture_immuable BEFORE UPDATE OR DELETE ON journal_entries
       FOR EACH ROW EXECUTE FUNCTION lucidai_ecriture_immuable()""",
    """CREATE OR REPLACE FUNCTION lucidai_ligne_immuable() RETURNS trigger AS $$
    DECLARE statut text;
    BEGIN
      IF TG_OP <> 'INSERT' THEN
        SELECT status INTO statut FROM journal_entries WHERE id = OLD.entry_id;
        IF statut = 'validated' THEN
          RAISE EXCEPTION 'Ligne d''une écriture validée : modification interdite'
            USING ERRCODE = 'integrity_constraint_violation';
        END IF;
      END IF;
      IF TG_OP <> 'DELETE' THEN
        SELECT status INTO statut FROM journal_entries WHERE id = NEW.entry_id;
        IF statut = 'validated' THEN
          RAISE EXCEPTION 'Ligne d''une écriture validée : ajout interdit'
            USING ERRCODE = 'integrity_constraint_violation';
        END IF;
        RETURN NEW;
      END IF;
      RETURN OLD;
    END $$ LANGUAGE plpgsql""",
    """CREATE TRIGGER trg_ligne_immuable BEFORE INSERT OR UPDATE OR DELETE ON journal_entry_lines
       FOR EACH ROW EXECUTE FUNCTION lucidai_ligne_immuable()""",
    """CREATE OR REPLACE FUNCTION lucidai_ecriture_equilibree() RETURNS trigger AS $$
    DECLARE d numeric; c numeric; n integer;
    BEGIN
      IF NEW.status = 'validated' THEN
        SELECT COALESCE(SUM(debit), 0), COALESCE(SUM(credit), 0), COUNT(*) INTO d, c, n
          FROM journal_entry_lines WHERE entry_id = NEW.id;
        IF n < 2 OR d <> c THEN
          RAISE EXCEPTION 'Écriture % déséquilibrée : débit % / crédit % (% lignes)', NEW.entry_ref, d, c, n
            USING ERRCODE = 'check_violation';
        END IF;
      END IF;
      RETURN NEW;
    END $$ LANGUAGE plpgsql""",
    """CREATE CONSTRAINT TRIGGER trg_ecriture_equilibree AFTER INSERT OR UPDATE ON journal_entries
       DEFERRABLE INITIALLY DEFERRED FOR EACH ROW EXECUTE FUNCTION lucidai_ecriture_equilibree()""",
]
_PG_DROP = [
    "DROP TRIGGER IF EXISTS trg_ecriture_equilibree ON journal_entries",
    "DROP TRIGGER IF EXISTS trg_ligne_immuable ON journal_entry_lines",
    "DROP TRIGGER IF EXISTS trg_ecriture_immuable ON journal_entries",
    "DROP FUNCTION IF EXISTS lucidai_ecriture_equilibree()",
    "DROP FUNCTION IF EXISTS lucidai_ligne_immuable()",
    "DROP FUNCTION IF EXISTS lucidai_ecriture_immuable()",
]
_SQLITE_TRIGGERS = [
    """CREATE TRIGGER trg_ecriture_immuable_maj BEFORE UPDATE ON journal_entries WHEN OLD.status = 'validated'
       BEGIN SELECT RAISE(ABORT, 'Écriture validée : modification interdite (contre-passation)'); END""",
    """CREATE TRIGGER trg_ecriture_immuable_sup BEFORE DELETE ON journal_entries WHEN OLD.status = 'validated'
       BEGIN SELECT RAISE(ABORT, 'Écriture validée : suppression interdite (contre-passation)'); END""",
    """CREATE TRIGGER trg_ligne_immuable_ajout BEFORE INSERT ON journal_entry_lines
       WHEN (SELECT status FROM journal_entries WHERE id = NEW.entry_id) = 'validated'
       BEGIN SELECT RAISE(ABORT, 'Ligne d''une écriture validée : ajout interdit'); END""",
    """CREATE TRIGGER trg_ligne_immuable_maj BEFORE UPDATE ON journal_entry_lines
       WHEN (SELECT status FROM journal_entries WHERE id = OLD.entry_id) = 'validated'
       BEGIN SELECT RAISE(ABORT, 'Ligne d''une écriture validée : modification interdite'); END""",
    """CREATE TRIGGER trg_ligne_immuable_sup BEFORE DELETE ON journal_entry_lines
       WHEN (SELECT status FROM journal_entries WHERE id = OLD.entry_id) = 'validated'
       BEGIN SELECT RAISE(ABORT, 'Ligne d''une écriture validée : suppression interdite'); END""",
]
_SQLITE_DROP = [f"DROP TRIGGER IF EXISTS {n}" for n in (
    "trg_ecriture_immuable_maj", "trg_ecriture_immuable_sup", "trg_ligne_immuable_ajout",
    "trg_ligne_immuable_maj", "trg_ligne_immuable_sup")]


# ---------------------------------------------------------------- upgrade

def upgrade() -> None:
    bind = op.get_bind()
    # Contrôle AVANT toute modification : une date illisible arrête tout, base intacte.
    erreurs = [f"{ref} : {err}" for ref, d_txt in bind.execute(sa.select(_je.c.entry_ref, _je.c.date))
               if (err := _date(d_txt)[1])]
    if erreurs:
        raise RuntimeError("Migration 0003 interrompue, dates à corriger avant de recommencer :\n  "
                           + "\n  ".join(erreurs))

    op.create_table(
        "exchange_rates",
        sa.Column("id", sa.Uuid, primary_key=True),
        sa.Column("organization_id", sa.Uuid, sa.ForeignKey("organizations.id"), nullable=False),
        sa.Column("rate_date", sa.Date, nullable=False),
        sa.Column("currency", sa.String(3), nullable=False),
        sa.Column("rate", sa.Numeric(18, 6), nullable=False),
        sa.Column("source", sa.String(120), nullable=False),
        sa.Column("created_by", sa.Uuid, sa.ForeignKey("profiles.id")),
        sa.Column("created_at", sa.DateTime, server_default=sa.func.now()),
        sa.UniqueConstraint("organization_id", "rate_date", "currency", name="uq_taux_org_date_devise"),
        sa.CheckConstraint("rate > 0", name="ck_taux_positif"),
    )
    op.create_table(
        "journal_entry_lines",
        sa.Column("id", sa.Uuid, primary_key=True),
        sa.Column("entry_id", sa.Uuid, sa.ForeignKey("journal_entries.id", ondelete="CASCADE"), nullable=False),
        sa.Column("line_no", sa.Integer, nullable=False),
        sa.Column("account_id", sa.Uuid, sa.ForeignKey("chart_of_accounts.id"), nullable=False),
        sa.Column("label", sa.String(200), nullable=False, server_default=""),
        sa.Column("debit", sa.Numeric(18, 2), nullable=False, server_default="0"),
        sa.Column("credit", sa.Numeric(18, 2), nullable=False, server_default="0"),
        sa.Column("debit_devise", sa.Numeric(18, 2)),
        sa.Column("credit_devise", sa.Numeric(18, 2)),
        sa.CheckConstraint(
            "debit >= 0 AND credit >= 0 AND ((debit > 0 AND credit = 0) OR (credit > 0 AND debit = 0))",
            name="ck_ligne_debit_ou_credit"),
        sa.UniqueConstraint("entry_id", "line_no", name="uq_ligne_numero"),
    )
    op.create_index("ix_journal_entry_lines_entry_id", "journal_entry_lines", ["entry_id"])
    op.create_index("ix_journal_entry_lines_account_id", "journal_entry_lines", ["account_id"])
    op.create_table(
        ARCHIVE,
        sa.Column("id", sa.Uuid, primary_key=True),
        sa.Column("date_texte", sa.String),
        sa.Column("lines", sa.JSON),
        sa.Column("status", sa.String),
    )
    with op.batch_alter_table("journal_entries") as b:
        b.add_column(sa.Column("date_ecriture", sa.Date))
        b.add_column(sa.Column("exchange_rate", sa.Numeric(18, 6), nullable=False, server_default="1"))

    comptes_par_org: dict = {}
    for cid, org, numero in bind.execute(sa.select(_chart.c.id, _chart.c.organization_id, _chart.c.account_number)):
        comptes_par_org.setdefault(org, {})[numero] = cid

    rows = bind.execute(sa.select(_je.c.id, _je.c.organization_id, _je.c.date,
                                  _je.c.lines, _je.c.status)).all()
    for eid, org, d_txt, lines, status in rows:
        bind.execute(_archive.insert().values(id=eid, date_texte=d_txt, lines=lines, status=status))
        d, _ = _date(d_txt)
        converties = _convertir_lignes(lines, comptes_par_org.get(org, {}))
        if converties is None:
            bind.execute(_je.update().where(_je.c.id == eid).values(date_ecriture=d, status="a_corriger"))
            continue
        for ln in converties:
            bind.execute(_lignes.insert().values(id=uuid.uuid4(), entry_id=eid, **ln))
        bind.execute(_je.update().where(_je.c.id == eid).values(date_ecriture=d))

    with op.batch_alter_table("journal_entries") as b:
        b.drop_column("lines")
        b.drop_column("date")
        b.alter_column("date_ecriture", new_column_name="date")
    op.create_index("ix_journal_entries_date", "journal_entries", ["date"])

    for stmt in (_PG_TRIGGERS if dialecte() == "postgresql" else _SQLITE_TRIGGERS):
        op.execute(stmt)


# ---------------------------------------------------------------- downgrade

def downgrade() -> None:
    for stmt in (_PG_DROP if dialecte() == "postgresql" else _SQLITE_DROP):
        op.execute(stmt)
    op.drop_index("ix_journal_entries_date", "journal_entries")
    with op.batch_alter_table("journal_entries") as b:
        b.add_column(sa.Column("lines", sa.JSON))
        b.add_column(sa.Column("date_texte", sa.String))

    bind = op.get_bind()
    je = sa.table("journal_entries", sa.column("id", sa.Uuid), sa.column("date", sa.Date),
                  sa.column("lines", sa.JSON), sa.column("date_texte", sa.String), sa.column("status", sa.String))
    archive = {r.id: r for r in bind.execute(sa.select(_archive))}
    numeros = dict(bind.execute(sa.select(_chart.c.id, _chart.c.account_number)).all())
    lignes_par_ecriture: dict = {}
    for ln in bind.execute(sa.select(_lignes).order_by(_lignes.c.entry_id, _lignes.c.line_no)):
        lignes_par_ecriture.setdefault(ln.entry_id, []).append({
            "account_number": numeros.get(ln.account_id, ""), "debit": float(ln.debit),
            "credit": float(ln.credit), "label": ln.label})
    for eid, d, status in bind.execute(sa.select(je.c.id, je.c.date, je.c.status)).all():
        if eid in archive:
            a = archive[eid]
            valeurs = {"lines": a.lines, "date_texte": a.date_texte, "status": a.status}
        else:  # écriture créée après la migration : reconstruite depuis ses lignes
            valeurs = {"lines": lignes_par_ecriture.get(eid, []),
                       "date_texte": d.isoformat() if isinstance(d, date) else d,
                       "status": "pending" if status == "a_corriger" else status}
        bind.execute(je.update().where(je.c.id == eid).values(**valeurs))

    with op.batch_alter_table("journal_entries") as b:
        b.drop_column("date")
        b.drop_column("exchange_rate")
        b.alter_column("date_texte", new_column_name="date")
    op.drop_table(ARCHIVE)
    op.drop_index("ix_journal_entry_lines_account_id", "journal_entry_lines")
    op.drop_index("ix_journal_entry_lines_entry_id", "journal_entry_lines")
    op.drop_table("journal_entry_lines")
    op.drop_table("exchange_rates")
