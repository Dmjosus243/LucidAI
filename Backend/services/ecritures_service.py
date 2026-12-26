"""Création et validation des écritures : un seul chemin, mêmes contrôles partout."""
import uuid
from datetime import date, datetime

from fastapi import HTTPException
from sqlalchemy.orm import Session

from database import ExchangeRate, JournalEntry, JournalEntryLine, Profile, utcnow
from engine.ecritures import (
    DEVISE_COMPTABLE, DEVISES, JOURNAUX, STATUT_A_CORRIGER, EcritureInvalide, controler_ecriture,
    convertir_en_cdf, lignes_de, lignes_json, verifier_comptes,
)
from services.plan_comptable import comptes_actifs

FORMATS_DATE = ("%Y-%m-%d", "%d/%m/%Y", "%Y/%m/%d", "%d-%m-%Y", "%Y%m%d")


def to_date(value) -> date | None:
    """Date d'écriture. None si absente ; HTTP 422 si illisible (jamais devinée)."""
    if value in (None, ""):
        return None
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    for fmt in FORMATS_DATE:
        try:
            return datetime.strptime(str(value).strip(), fmt).date()
        except ValueError:
            continue
    raise HTTPException(422, f"Date illisible : {value!r} (format attendu AAAA-MM-JJ)")


def taux_du_jour(db: Session, organization_id, devise: str, jour: date):
    """Taux saisi par l'organisation pour cette devise et cette date, sinon HTTP 422."""
    taux = (db.query(ExchangeRate)
            .filter(ExchangeRate.organization_id == organization_id, ExchangeRate.currency == devise,
                    ExchangeRate.rate_date == jour)
            .first())
    if taux is None:
        raise HTTPException(422, f"Aucun taux {devise}/CDF saisi pour le {jour.isoformat()} : "
                                 "enregistrez le taux du jour (source BCC) avant cette écriture.")
    return taux.rate


def creer_ecriture(
    db: Session, organization_id, user: Profile, *, lines, date, label: str = "",
    journal_code: str = "OD", currency: str = "CDF", source: str = "manuel", confidence: float = 0.0,
    entry_ref: str | None = None, transfer_ref: str | None = None,
) -> JournalEntry:
    """Crée une écriture « pending » après contrôle complet. Lève HTTP 422 si invalide.
    En devise, les montants saisis sont convertis en CDF au taux du jour de l'organisation.
    Ne fait pas de commit."""
    journal_code = (journal_code or "OD").upper()
    currency = (currency or DEVISE_COMPTABLE).upper()
    if journal_code not in JOURNAUX:
        raise HTTPException(422, f"Journal inconnu : {journal_code} (attendus : {', '.join(sorted(JOURNAUX))})")
    if currency not in DEVISES:
        raise HTTPException(422, f"Devise non prise en charge : {currency}")
    jour = to_date(date)
    comptes = comptes_actifs(db, organization_id)
    try:
        lignes = controler_ecriture(lines, comptes)
    except EcritureInvalide as e:
        raise HTTPException(422, str(e))
    taux = 1
    if currency != DEVISE_COMPTABLE:
        if jour is None:
            raise HTTPException(422, "Une écriture en devise doit être datée (le taux dépend de la date)")
        taux = taux_du_jour(db, organization_id, currency, jour)
        lignes = convertir_en_cdf(lignes, taux)
    entry = JournalEntry(
        id=uuid.uuid4(), organization_id=organization_id, user_id=user.id,
        entry_ref=entry_ref or f"OD-{uuid.uuid4().hex[:10].upper()}", date=jour, label=(label or "")[:200],
        journal_code=journal_code, currency=currency, exchange_rate=taux, source=source,
        confidence=confidence, status="pending", transfer_ref=transfer_ref,
    )
    entry.lines = [
        JournalEntryLine(id=uuid.uuid4(), line_no=i, account=comptes[ln["account_number"]],
                         label=ln["label"], debit=ln["debit"], credit=ln["credit"],
                         debit_devise=ln.get("debit_devise"), credit_devise=ln.get("credit_devise"))
        for i, ln in enumerate(lignes, start=1)
    ]
    db.add(entry)
    return entry


def valider_ecriture(db: Session, entry: JournalEntry, user: Profile) -> JournalEntry:
    """Valide une écriture en attente. Les comptes sont revérifiés : un compte désactivé
    depuis la saisie bloque la validation. Ne fait pas de commit."""
    if entry.status == "validated":
        raise HTTPException(400, "Écriture déjà validée")
    if entry.status == "rejected":
        raise HTTPException(400, "Une écriture rejetée ne peut pas être validée")
    if entry.status == STATUT_A_CORRIGER:
        raise HTTPException(422, "Écriture ancienne inconvertible : à ressaisir avant validation")
    lignes = lignes_de(entry)
    if lignes is None:
        raise HTTPException(422, "Écriture sans lignes équilibrées : validation impossible")
    try:
        verifier_comptes(lignes, comptes_actifs(db, entry.organization_id))
    except EcritureInvalide as e:
        raise HTTPException(422, str(e))
    entry.status = "validated"
    entry.validated_by = user.id
    entry.validated_at = utcnow()
    return entry


def rejeter_ecriture(entry: JournalEntry) -> JournalEntry:
    if entry.status == "validated":
        raise HTTPException(400, "Une écriture validée ne peut pas être rejetée : la contre-passer")
    entry.status = "rejected"
    return entry


def ecriture_de_l_organisation(db: Session, entry_id, organization_id) -> JournalEntry:
    """L'écriture si elle appartient à l'organisation, sinon 404."""
    entry = db.get(JournalEntry, uuid.UUID(str(entry_id)))
    if not entry or entry.organization_id != organization_id:
        raise HTTPException(404, "Écriture introuvable")
    return entry


def serialiser(entry: JournalEntry) -> dict:
    lignes = lignes_de(entry)
    return {
        "id": str(entry.id), "entry_ref": entry.entry_ref,
        "date": entry.date.isoformat() if entry.date else None, "label": entry.label,
        "journal_code": entry.journal_code, "currency": entry.currency,
        "exchange_rate": float(entry.exchange_rate or 1), "source": entry.source,
        "status": entry.status, "confidence": entry.confidence, "transfer_ref": entry.transfer_ref,
        "lines": lignes_json(lignes) if lignes else [],
        "created_at": entry.created_at.isoformat() if entry.created_at else None,
        "validated_at": entry.validated_at.isoformat() if entry.validated_at else None,
    }
