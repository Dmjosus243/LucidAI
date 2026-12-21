"""Création et validation des écritures : un seul chemin, mêmes contrôles partout."""
import uuid

from fastapi import HTTPException
from sqlalchemy.orm import Session

from database import JournalEntry, Profile, utcnow
from engine.ecritures import DEVISES, JOURNAUX, EcritureInvalide, controler_ecriture, lignes_pour_stockage
from services.plan_comptable import comptes_actifs


def _http_422(e: EcritureInvalide) -> HTTPException:
    return HTTPException(422, str(e))


def creer_ecriture(
    db: Session, organization_id, user: Profile, *, lines, date: str | None, label: str = "",
    journal_code: str = "OD", currency: str = "CDF", source: str = "manuel", confidence: float = 0.0,
    entry_ref: str | None = None, transfer_ref: str | None = None,
) -> JournalEntry:
    """Crée une écriture « pending » après contrôle complet. Lève HTTP 422 si invalide.
    Ne fait pas de commit."""
    journal_code = (journal_code or "OD").upper()
    currency = (currency or "CDF").upper()
    if journal_code not in JOURNAUX:
        raise HTTPException(422, f"Journal inconnu : {journal_code} (attendus : {', '.join(sorted(JOURNAUX))})")
    if currency not in DEVISES:
        raise HTTPException(422, f"Devise non prise en charge : {currency}")
    try:
        lignes = controler_ecriture(lines, comptes_actifs(db, organization_id))
    except EcritureInvalide as e:
        raise _http_422(e)
    entry = JournalEntry(
        id=uuid.uuid4(), organization_id=organization_id, user_id=user.id,
        entry_ref=entry_ref or f"OD-{uuid.uuid4().hex[:10].upper()}", date=date, label=label[:200],
        journal_code=journal_code, currency=currency, source=source, confidence=confidence,
        lines=lignes_pour_stockage(lignes), status="pending", transfer_ref=transfer_ref,
    )
    db.add(entry)
    return entry


def valider_ecriture(db: Session, entry: JournalEntry, user: Profile) -> JournalEntry:
    """Valide une écriture en attente. Les comptes sont revérifiés : un compte désactivé
    depuis la saisie bloque la validation. Ne fait pas de commit."""
    if entry.status == "validated":
        raise HTTPException(400, "Écriture déjà validée")
    if entry.status == "rejected":
        raise HTTPException(400, "Une écriture rejetée ne peut pas être validée")
    try:
        lignes = controler_ecriture(entry.lines, comptes_actifs(db, entry.organization_id))
    except EcritureInvalide as e:
        raise _http_422(e)
    entry.lines = lignes_pour_stockage(lignes)
    entry.status = "validated"
    entry.validated_by = user.id
    entry.validated_at = utcnow()
    return entry


def rejeter_ecriture(entry: JournalEntry) -> JournalEntry:
    if entry.status == "validated":
        raise HTTPException(400, "Une écriture validée ne peut pas être rejetée (contre-passation au Lot 2)")
    entry.status = "rejected"
    return entry


def ecriture_de_l_organisation(db: Session, entry_id, organization_id) -> JournalEntry:
    """L'écriture si elle appartient à l'organisation, sinon 404."""
    entry = db.get(JournalEntry, uuid.UUID(str(entry_id)))
    if not entry or entry.organization_id != organization_id:
        raise HTTPException(404, "Écriture introuvable")
    return entry


def serialiser(entry: JournalEntry) -> dict:
    return {
        "id": str(entry.id), "entry_ref": entry.entry_ref, "date": entry.date, "label": entry.label,
        "journal_code": entry.journal_code, "currency": entry.currency, "source": entry.source,
        "status": entry.status, "confidence": entry.confidence, "transfer_ref": entry.transfer_ref,
        "lines": entry.lines or [],
        "created_at": entry.created_at.isoformat() if entry.created_at else None,
        "validated_at": entry.validated_at.isoformat() if entry.validated_at else None,
    }
