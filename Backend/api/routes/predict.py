# -*- coding: utf-8 -*-
"""Routes des écritures prédictives (Feature 3).

Génère des projets d'écritures à partir d'un journal de caisse. Les écritures
sont créées en statut "pending" et doivent être VALIDÉES par un gestionnaire
avant de devenir des écritures comptables (positionnement produit F3).
"""
import uuid
from datetime import datetime, timezone

from fastapi import APIRouter, HTTPException, Depends, Request
from pydantic import BaseModel
from sqlalchemy.orm import Session

from database import get_db, Profile, Organization, JournalEntry
from api.dependencies import get_current_user, require_manager_or_above, is_manager_or_above
from api.audit import log_action
from engine.prediction import QUESTIONS_EXPERT, predict_cash_book
from services.ecritures_service import creer_ecriture, rejeter_ecriture, serialiser, valider_ecriture

router = APIRouter(tags=["predict"])


class CashOperation(BaseModel):
    date: str | None = None
    description: str = ""
    amount: float
    direction: str = "in"  # in (encaissement) | out (décaissement)
    currency: str = "CDF"


class CashBookRequest(BaseModel):
    operations: list[CashOperation]


def _utcnow():
    return datetime.now(timezone.utc).replace(tzinfo=None)


def _require_org(user: Profile, db: Session) -> Organization:
    if not user.organization_id:
        raise HTTPException(400, "Vous n'avez pas d'organisation")
    org = db.query(Organization).filter(Organization.id == user.organization_id).first()
    if not org:
        raise HTTPException(404, "Organisation non trouvée")
    return org


@router.post("/predict/from-cash")
async def predict_from_cash(
    req: CashBookRequest,
    request: Request,
    db: Session = Depends(get_db),
    user: Profile = Depends(get_current_user),
):
    require_manager_or_above(user)
    if not req.operations:
        raise HTTPException(400, "Aucune opération de caisse fournie")
    org = _require_org(user, db)

    ops = [op.model_dump() for op in req.operations]
    proposals = predict_cash_book(ops)

    created, a_classer = [], []
    for p in proposals:
        if p["statut"] == "a_classer":
            a_classer.append({k: p[k] for k in ("date", "description", "amount", "direction", "currency")})
            continue
        for e in p["ecritures"]:
            entry = creer_ecriture(
                db, org.id, user, lines=e["lines"], date=p["date"], label=p["description"],
                journal_code=e["journal_code"], currency=p["currency"], source="predicted",
                confidence=p["confiance"], entry_ref=e["entry_ref"], transfer_ref=e["transfer_ref"],
            )
            created.append({**serialiser(entry), "category": p["categorie"], "description": p["description"]})
    db.commit()

    log_action(
        db, str(user.id), "predict.from_cash",
        {"count": len(created), "a_classer": len(a_classer), "source": "predicted"},
        request.client.host if request.client else None, org.id,
    )
    return {"created": created, "count": len(created), "a_classer": a_classer,
            "questions_expert": QUESTIONS_EXPERT}


@router.get("/predict/pending")
async def list_pending(
    db: Session = Depends(get_db),
    user: Profile = Depends(get_current_user),
):
    """Lister les projets d'écritures prédites (en attente + validées récentes)."""
    query = db.query(JournalEntry).filter(JournalEntry.source == "predicted")
    if user.role != "super_admin":
        if not user.organization_id:
            return []
        query = query.filter(JournalEntry.organization_id == user.organization_id)
    entries = (
        query.order_by(JournalEntry.created_at.desc())
        .limit(200)
        .all()
    )
    return [serialiser(e) for e in entries]


def _get_scoped_entry(db: Session, user: Profile, entry_id: uuid.UUID) -> JournalEntry:
    entry = db.query(JournalEntry).filter(JournalEntry.id == entry_id).first()
    if not entry:
        raise HTTPException(404, "Écriture introuvable")
    if user.role != "super_admin" and entry.organization_id != user.organization_id:
        raise HTTPException(404, "Écriture introuvable")
    if entry.source != "predicted":
        raise HTTPException(400, "Cette écriture n'est pas un projet prédictif")
    return entry


@router.post("/predict/{entry_id}/validate")
async def validate_prediction(
    entry_id: uuid.UUID,
    db: Session = Depends(get_db),
    user: Profile = Depends(get_current_user),
):
    """Valide/transforme un projet d'écriture prédictif en écriture comptable."""
    if not is_manager_or_above(user):
        raise HTTPException(403, "Réservé au manager ou au-dessus")
    entry = _get_scoped_entry(db, user, entry_id)
    valider_ecriture(db, entry, user)
    db.commit()

    log_action(db, str(user.id), "predict.validate", {"entry_ref": entry.entry_ref})
    return {"ok": True, "entry_ref": entry.entry_ref, "status": "validated"}


@router.post("/predict/{entry_id}/reject")
async def reject_prediction(
    entry_id: uuid.UUID,
    db: Session = Depends(get_db),
    user: Profile = Depends(get_current_user),
):
    if not is_manager_or_above(user):
        raise HTTPException(403, "Réservé au manager ou au-dessus")
    entry = _get_scoped_entry(db, user, entry_id)
    rejeter_ecriture(db, entry)
    db.commit()
    log_action(db, str(user.id), "predict.reject", {"entry_ref": entry.entry_ref})
    return {"ok": True, "entry_ref": entry.entry_ref, "status": "rejected"}
