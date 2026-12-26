"""Journaux, exercices, périodes et numérotation des écritures (Lot 2b).

- Exercice = année civile (1er janvier - 31 décembre), découpé en douze périodes
  mensuelles. Créé à la première écriture datée de cette année.
- Période fermée : aucune écriture ne peut y être créée, validée, rejetée ou supprimée
  (HTTP 409). Un gestionnaire ferme ; seul un administrateur rouvre, avec un motif
  inscrit au journal d'audit.
- Numéro attribué à la validation, dans la même transaction : JOURNAL-ANNÉE-NNNNNN,
  continu par journal et par exercice. Le compteur est incrémenté par un UPDATE
  atomique (verrou de ligne en PostgreSQL) : deux validations simultanées ne peuvent
  pas obtenir le même numéro, et une validation annulée ne laisse pas de trou.
"""
import calendar
import uuid
from datetime import date

from fastapi import HTTPException
from sqlalchemy import update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from database import AccountingPeriod, FiscalYear, Journal, JournalEntry, JournalSequence, Profile, utcnow

JOURNAUX_PAR_DEFAUT = [("CA", "Caisse"), ("BQ", "Banque"), ("AC", "Achats"), ("VE", "Ventes"),
                       ("OD", "Opérations diverses")]
ANNEE_MIN = 2000


# ---------------------------------------------------------------- journaux

def creer_journaux(db: Session, organization_id) -> int:
    """Crée les journaux par défaut manquants. Idempotent, sans commit."""
    existants = {c for (c,) in db.query(Journal.code).filter(Journal.organization_id == organization_id)}
    n = 0
    for code, nom in JOURNAUX_PAR_DEFAUT:
        if code not in existants:
            db.add(Journal(id=uuid.uuid4(), organization_id=organization_id, code=code, name=nom))
            n += 1
    db.flush()
    return n


def journaux(db: Session, organization_id) -> list[Journal]:
    return db.query(Journal).filter(Journal.organization_id == organization_id).order_by(Journal.code).all()


def verifier_journal(db: Session, organization_id, code: str) -> None:
    if not db.query(Journal.id).filter(Journal.organization_id == organization_id, Journal.code == code).first():
        codes = ", ".join(j.code for j in journaux(db, organization_id)) or "aucun"
        raise HTTPException(422, f"Journal inconnu : {code} (journaux de l'organisation : {codes})")


# ---------------------------------------------------------------- exercices et périodes

def _creer_exercice(db: Session, organization_id, annee: int) -> FiscalYear:
    fy = FiscalYear(id=uuid.uuid4(), organization_id=organization_id, year=annee,
                    start_date=date(annee, 1, 1), end_date=date(annee, 12, 31), status="open")
    db.add(fy)
    for mois in range(1, 13):
        db.add(AccountingPeriod(
            id=uuid.uuid4(), organization_id=organization_id, fiscal_year_id=fy.id,
            start_date=date(annee, mois, 1), end_date=date(annee, mois, calendar.monthrange(annee, mois)[1]),
            status="open"))
    return fy


def periode_de(db: Session, organization_id, jour: date) -> AccountingPeriod:
    """Période contenant ce jour ; l'exercice et ses périodes sont créés au besoin."""
    if not ANNEE_MIN <= jour.year <= date.today().year + 1:
        raise HTTPException(422, f"Date hors des exercices acceptés : {jour.isoformat()}")

    def chercher():
        return (db.query(AccountingPeriod)
                .filter(AccountingPeriod.organization_id == organization_id,
                        AccountingPeriod.start_date <= jour, AccountingPeriod.end_date >= jour)
                .first())

    p = chercher()
    if p is None:
        try:
            with db.begin_nested():
                _creer_exercice(db, organization_id, jour.year)
        except IntegrityError:  # créé au même moment par une autre requête
            pass
        p = chercher()
    return p


def verifier_periode_ouverte(db: Session, organization_id, jour: date | None, action: str) -> None:
    """HTTP 409 si la période de ce jour est fermée."""
    if jour is None:
        return
    p = periode_de(db, organization_id, jour)
    if p.status == "closed":
        raise HTTPException(409, f"Période {p.start_date:%m/%Y} fermée : {action} impossible. "
                                 "Un administrateur peut la rouvrir.")


def periode_de_l_organisation(db: Session, period_id, organization_id) -> AccountingPeriod:
    p = db.get(AccountingPeriod, uuid.UUID(str(period_id)))
    if p is None or p.organization_id != organization_id:
        raise HTTPException(404, "Période introuvable")
    return p


def lister_periodes(db: Session, organization_id, annee: int) -> list[AccountingPeriod]:
    periode_de(db, organization_id, date(annee, 1, 1))
    return (db.query(AccountingPeriod)
            .filter(AccountingPeriod.organization_id == organization_id,
                    AccountingPeriod.start_date >= date(annee, 1, 1),
                    AccountingPeriod.end_date <= date(annee, 12, 31))
            .order_by(AccountingPeriod.start_date).all())


def cloturer_periode(db: Session, p: AccountingPeriod, user: Profile) -> AccountingPeriod:
    """Ferme la période. Refusé (409) s'il y reste des écritures en attente : elles
    seraient figées sans avoir été contrôlées."""
    if p.status == "closed":
        raise HTTPException(409, "Période déjà fermée")
    en_attente = (db.query(JournalEntry.entry_ref)
                  .filter(JournalEntry.organization_id == p.organization_id, JournalEntry.status == "pending",
                          JournalEntry.date >= p.start_date, JournalEntry.date <= p.end_date)
                  .limit(20).all())
    if en_attente:
        raise HTTPException(409, "Écritures en attente dans la période, à valider ou rejeter avant la "
                                 "fermeture : " + ", ".join(r for (r,) in en_attente))
    p.status = "closed"
    p.closed_by = user.id
    p.closed_at = utcnow()
    return p


def rouvrir_periode(p: AccountingPeriod) -> AccountingPeriod:
    if p.status == "open":
        raise HTTPException(409, "Période déjà ouverte")
    p.status = "open"
    p.closed_by = None
    p.closed_at = None
    return p


def serialiser_periode(p: AccountingPeriod) -> dict:
    return {"id": str(p.id), "start_date": p.start_date.isoformat(), "end_date": p.end_date.isoformat(),
            "status": p.status, "closed_at": p.closed_at.isoformat() if p.closed_at else None,
            "closed_by": str(p.closed_by) if p.closed_by else None}


# ---------------------------------------------------------------- numérotation

def prochain_numero(db: Session, organization_id, journal_code: str, annee: int) -> str:
    """Numéro suivant du journal pour l'exercice, dans la transaction en cours."""
    filtre = (JournalSequence.organization_id == organization_id, JournalSequence.journal_code == journal_code,
              JournalSequence.year == annee)
    for _ in range(2):
        n = db.execute(update(JournalSequence).where(*filtre)
                       .values(last_number=JournalSequence.last_number + 1)
                       .returning(JournalSequence.last_number)).scalar()
        if n is not None:
            return f"{journal_code}-{annee}-{n:06d}"
        try:
            with db.begin_nested():
                db.add(JournalSequence(id=uuid.uuid4(), organization_id=organization_id,
                                       journal_code=journal_code, year=annee, last_number=0))
        except IntegrityError:  # créé au même moment par une autre validation
            pass
    raise RuntimeError("Compteur de numérotation introuvable")
