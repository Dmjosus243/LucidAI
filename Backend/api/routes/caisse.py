"""Routes de caisse : coupures, solde théorique, billetage (Lot 2c)."""
import uuid
from datetime import date as Date

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from api.audit import log_action
from api.dependencies import client_ip, get_current_user
from api.routes.accounting import organisation_cible
from database import CashCount, Profile, get_db
from services.caisse import CAISSE_PAR_DEVISE, compter_caisse, coupures, serialiser_billetage, solde_caisse

router = APIRouter(prefix="/cash", tags=["Caisse"])


@router.get("/denominations")
def denominations(currency: str = Query(..., min_length=3, max_length=3),
                  _: Profile = Depends(get_current_user)):
    devise = currency.upper()
    if devise not in CAISSE_PAR_DEVISE:
        raise HTTPException(422, f"Devise de caisse non prise en charge : {devise}")
    return {"currency": devise, "denominations": [float(v) for v in coupures()[devise]],
            "a_verifier": True}


@router.get("/balance")
def cash_balance(date: Date | None = None, org_id: uuid.UUID = Depends(organisation_cible),
                 db: Session = Depends(get_db)):
    """Solde théorique de chaque caisse en fin de journée, dans sa devise
    (écritures validées et en attente)."""
    jour = date or Date.today()
    return {"date": jour.isoformat(), "caisses": [
        {"account_number": numero, "currency": devise, "solde": float(solde_caisse(db, org_id, numero, jour))}
        for devise, numero in CAISSE_PAR_DEVISE.items()]}


class LigneBilletage(BaseModel):
    denomination: float | str
    quantity: int = Field(ge=0, le=10_000_000)


class BilletageIn(BaseModel):
    date: Date
    currency: str = Field(min_length=3, max_length=3)
    lines: list[LigneBilletage] = Field(max_length=50)


@router.post("/counts", status_code=201)
def create_count(req: BilletageIn, request: Request, org_id: uuid.UUID = Depends(organisation_cible),
                 db: Session = Depends(get_db), user: Profile = Depends(get_current_user)):
    """Enregistre un billetage. Un écart crée une écriture en attente, à valider par
    un gestionnaire (POST /accounting/entries/{id}/validate)."""
    count = compter_caisse(db, org_id, user, jour=req.date, devise=req.currency,
                           lignes=[ln.model_dump() for ln in req.lines])
    db.commit()
    log_action(db, user.id, "cash.count",
               {"currency": count.currency, "date": count.count_date.isoformat(),
                "difference": str(count.difference)}, client_ip(request), org_id)
    return serialiser_billetage(count)


@router.get("/counts")
def list_counts(org_id: uuid.UUID = Depends(organisation_cible), db: Session = Depends(get_db),
                currency: str | None = Query(None, max_length=3), limit: int = Query(100, ge=1, le=500)):
    q = db.query(CashCount).filter(CashCount.organization_id == org_id)
    if currency:
        q = q.filter(CashCount.currency == currency.upper())
    return [serialiser_billetage(c)
            for c in q.order_by(CashCount.count_date.desc(), CashCount.created_at.desc()).limit(limit).all()]
