"""Lot 2b : journaux, numérotation continue, exercices et périodes, contre-passation.

- journals : CA, BQ, AC, VE, OD pour chaque organisation.
- journal_sequences : compteur par organisation, journal et exercice. Le numéro
  (CA-2026-000123) est attribué à la validation, dans la même transaction : pas de trou.
- fiscal_years / accounting_periods : exercice civil, douze périodes mensuelles.
- journal_entries.numero (unique par organisation), journal_entries.reverses_id
  (une contre-passation pointe vers l'écriture qu'elle annule ; une seule par écriture).
- Contrainte : une écriture validée a un numéro et une date.

Données existantes :
- les écritures validées sont numérotées par journal et par exercice, dans l'ordre
  chronologique (date, puis date de validation) ;
- une écriture validée SANS date ne peut pas être numérotée : elle passe au statut
  « a_corriger » (hors des états, à ressaisir), son statut d'origine est archivé et
  restauré par le retour arrière. Aucune date n'est devinée.

Revision ID: 0004
Revises: 0003
Create Date: 2026-12-27
"""
import calendar
import uuid
from datetime import date

import sqlalchemy as sa
from alembic import op

from migrations.outils import dialecte

revision = "0004"
down_revision = "0003"
branch_labels = None
depends_on = None

ARCHIVE = "journal_entries_archive_lot2b"
JOURNAUX = [("CA", "Caisse"), ("BQ", "Banque"), ("AC", "Achats"), ("VE", "Ventes"),
            ("OD", "Opérations diverses")]
CODES = {c for c, _ in JOURNAUX}

_orgs = sa.table("organizations", sa.column("id", sa.Uuid))
_je = sa.table("journal_entries", sa.column("id", sa.Uuid), sa.column("organization_id", sa.Uuid),
               sa.column("entry_ref", sa.String), sa.column("date", sa.Date), sa.column("status", sa.String),
               sa.column("journal_code", sa.String), sa.column("validated_at", sa.DateTime),
               sa.column("created_at", sa.DateTime), sa.column("numero", sa.String))
_journals = sa.table("journals", sa.column("id", sa.Uuid), sa.column("organization_id", sa.Uuid),
                     sa.column("code", sa.String), sa.column("name", sa.String))
_seq = sa.table("journal_sequences", sa.column("id", sa.Uuid), sa.column("organization_id", sa.Uuid),
                sa.column("journal_code", sa.String), sa.column("year", sa.Integer),
                sa.column("last_number", sa.Integer))
_fy = sa.table("fiscal_years", sa.column("id", sa.Uuid), sa.column("organization_id", sa.Uuid),
               sa.column("year", sa.Integer), sa.column("start_date", sa.Date), sa.column("end_date", sa.Date),
               sa.column("status", sa.String))
_per = sa.table("accounting_periods", sa.column("id", sa.Uuid), sa.column("organization_id", sa.Uuid),
                sa.column("fiscal_year_id", sa.Uuid), sa.column("start_date", sa.Date),
                sa.column("end_date", sa.Date), sa.column("status", sa.String))
_archive = sa.table(ARCHIVE, sa.column("id", sa.Uuid), sa.column("status", sa.String))

# Déclencheurs SQLite de 0003 : à retirer pendant la reconstruction de la table (mode
# batch) puis à reposer. Copiés ici : une migration ne dépend pas d'une autre.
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
_SQLITE_NOMS = ["trg_ecriture_immuable_maj", "trg_ecriture_immuable_sup", "trg_ligne_immuable_ajout",
                "trg_ligne_immuable_maj", "trg_ligne_immuable_sup"]


def _sans_immuabilite():
    """Suspend l'immuabilité le temps de la migration (numérotation de l'existant)."""
    if dialecte() == "postgresql":
        op.execute("ALTER TABLE journal_entries DISABLE TRIGGER trg_ecriture_immuable")
    else:
        for n in _SQLITE_NOMS:
            op.execute(f"DROP TRIGGER IF EXISTS {n}")


def _avec_immuabilite():
    if dialecte() == "postgresql":
        op.execute("ALTER TABLE journal_entries ENABLE TRIGGER trg_ecriture_immuable")
    else:
        for stmt in _SQLITE_TRIGGERS:
            op.execute(stmt)


def _creer_exercice(bind, org, annee: int) -> None:
    fy = uuid.uuid4()
    bind.execute(_fy.insert().values(id=fy, organization_id=org, year=annee, start_date=date(annee, 1, 1),
                                     end_date=date(annee, 12, 31), status="open"))
    for mois in range(1, 13):
        fin = calendar.monthrange(annee, mois)[1]
        bind.execute(_per.insert().values(id=uuid.uuid4(), organization_id=org, fiscal_year_id=fy,
                                          start_date=date(annee, mois, 1), end_date=date(annee, mois, fin),
                                          status="open"))


def upgrade() -> None:
    op.create_table(
        "journals",
        sa.Column("id", sa.Uuid, primary_key=True),
        sa.Column("organization_id", sa.Uuid, sa.ForeignKey("organizations.id"), nullable=False),
        sa.Column("code", sa.String(4), nullable=False),
        sa.Column("name", sa.String(80), nullable=False),
        sa.Column("created_at", sa.DateTime, server_default=sa.func.now()),
        sa.UniqueConstraint("organization_id", "code", name="uq_journal_org_code"),
    )
    op.create_table(
        "journal_sequences",
        sa.Column("id", sa.Uuid, primary_key=True),
        sa.Column("organization_id", sa.Uuid, sa.ForeignKey("organizations.id"), nullable=False),
        sa.Column("journal_code", sa.String(4), nullable=False),
        sa.Column("year", sa.Integer, nullable=False),
        sa.Column("last_number", sa.Integer, nullable=False, server_default="0"),
        sa.UniqueConstraint("organization_id", "journal_code", "year", name="uq_sequence_org_journal_annee"),
    )
    op.create_table(
        "fiscal_years",
        sa.Column("id", sa.Uuid, primary_key=True),
        sa.Column("organization_id", sa.Uuid, sa.ForeignKey("organizations.id"), nullable=False),
        sa.Column("year", sa.Integer, nullable=False),
        sa.Column("start_date", sa.Date, nullable=False),
        sa.Column("end_date", sa.Date, nullable=False),
        sa.Column("status", sa.String(10), nullable=False, server_default="open"),
        sa.Column("created_at", sa.DateTime, server_default=sa.func.now()),
        sa.UniqueConstraint("organization_id", "year", name="uq_exercice_org_annee"),
    )
    op.create_table(
        "accounting_periods",
        sa.Column("id", sa.Uuid, primary_key=True),
        sa.Column("organization_id", sa.Uuid, sa.ForeignKey("organizations.id"), nullable=False),
        sa.Column("fiscal_year_id", sa.Uuid, sa.ForeignKey("fiscal_years.id"), nullable=False),
        sa.Column("start_date", sa.Date, nullable=False),
        sa.Column("end_date", sa.Date, nullable=False),
        sa.Column("status", sa.String(10), nullable=False, server_default="open"),
        sa.Column("closed_by", sa.Uuid, sa.ForeignKey("profiles.id")),
        sa.Column("closed_at", sa.DateTime),
        sa.UniqueConstraint("organization_id", "start_date", name="uq_periode_org_debut"),
        sa.CheckConstraint("status IN ('open', 'closed')", name="ck_periode_statut"),
    )
    op.create_table(ARCHIVE, sa.Column("id", sa.Uuid, primary_key=True), sa.Column("status", sa.String))

    _sans_immuabilite()
    with op.batch_alter_table("journal_entries") as b:
        b.add_column(sa.Column("numero", sa.String(20)))
        b.add_column(sa.Column("reverses_id", sa.Uuid))

    bind = op.get_bind()
    for (org,) in bind.execute(sa.select(_orgs.c.id)).all():
        for code, nom in JOURNAUX:
            bind.execute(_journals.insert().values(id=uuid.uuid4(), organization_id=org, code=code, name=nom))

    ecritures = bind.execute(sa.select(_je).order_by(
        _je.c.organization_id, _je.c.date, _je.c.validated_at, _je.c.created_at, _je.c.entry_ref)).all()
    exercices, compteurs = set(), {}
    for e in ecritures:
        if e.date is not None:
            exercices.add((e.organization_id, e.date.year))
        if e.status != "validated":
            continue
        code = e.journal_code or "OD"
        if e.date is None or code not in CODES:
            bind.execute(_archive.insert().values(id=e.id, status=e.status))
            bind.execute(_je.update().where(_je.c.id == e.id).values(status="a_corriger"))
            continue
        cle = (e.organization_id, code, e.date.year)
        compteurs[cle] = compteurs.get(cle, 0) + 1
        bind.execute(_je.update().where(_je.c.id == e.id).values(
            journal_code=code, numero=f"{code}-{e.date.year}-{compteurs[cle]:06d}"))
    for org, annee in sorted(exercices, key=lambda t: (str(t[0]), t[1])):
        _creer_exercice(bind, org, annee)
    for (org, code, annee), n in compteurs.items():
        bind.execute(_seq.insert().values(id=uuid.uuid4(), organization_id=org, journal_code=code, year=annee,
                                          last_number=n))

    with op.batch_alter_table("journal_entries") as b:
        b.create_foreign_key("fk_ecriture_contre_passee", "journal_entries", ["reverses_id"], ["id"])
        b.create_check_constraint(
            "ck_ecriture_validee_numerotee",
            "status <> 'validated' OR (numero IS NOT NULL AND date IS NOT NULL)")
    op.create_index("uq_ecriture_org_numero", "journal_entries", ["organization_id", "numero"], unique=True)
    op.create_index("uq_ecriture_contre_passee", "journal_entries", ["reverses_id"], unique=True)
    _avec_immuabilite()


def downgrade() -> None:
    _sans_immuabilite()
    op.drop_index("uq_ecriture_contre_passee", "journal_entries")
    op.drop_index("uq_ecriture_org_numero", "journal_entries")
    with op.batch_alter_table("journal_entries") as b:
        b.drop_constraint("ck_ecriture_validee_numerotee", type_="check")
        b.drop_constraint("fk_ecriture_contre_passee", type_="foreignkey")
        b.drop_column("reverses_id")
        b.drop_column("numero")
    bind = op.get_bind()
    for eid, status in bind.execute(sa.select(_archive.c.id, _archive.c.status)).all():
        bind.execute(_je.update().where(_je.c.id == eid).values(status=status))
    _avec_immuabilite()
    op.drop_table(ARCHIVE)
    op.drop_table("accounting_periods")
    op.drop_table("fiscal_years")
    op.drop_table("journal_sequences")
    op.drop_table("journals")
