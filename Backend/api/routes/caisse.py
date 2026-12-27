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
from engine.prediction import BANQUE, VIREMENT, predict_op
from services.caisse import (
    CAISSE_PAR_DEVISE, compter_caisse, coupures, est_caisse, serialiser_billetage, solde_caisse,
)
from services.ecritures_service import creer_ecriture, serialiser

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


# ---------- Brouillard de caisse : proposition puis saisie ----------

class OperationIn(BaseModel):
    date: Date
    label: str = Field(min_length=1, max_length=200)
    piece: str | None = Field(default=None, max_length=40)
    direction: str = Field(pattern="^(in|out)$")  # in = encaissement, out = décaissement
    amount: float = Field(gt=0)
    currency: str = Field(default="CDF", min_length=3, max_length=3)


class BrouillardIn(BaseModel):
    operations: list[OperationIn] = Field(min_length=1, max_length=500)


def _proposition(op: OperationIn) -> dict:
    p = predict_op({"date": op.date.isoformat(), "description": op.label, "amount": op.amount,
                    "direction": op.direction, "currency": op.currency})
    compte = None
    if p and p["statut"] == "propose":
        caisse = CAISSE_PAR_DEVISE.get(op.currency.upper(), "")
        compte = next(ln["account_number"] for ln in p["ecritures"][0]["lines"] if ln["account_number"] != caisse)
    return {"statut": p["statut"] if p else "a_classer", "categorie": p["categorie"] if p else "a_classer",
            "compte_propose": compte, "confiance": p["confiance"] if p else 0.0}


@router.post("/book/preview")
def preview_book(req: BrouillardIn, _: Profile = Depends(get_current_user)):
    """Compte proposé pour chaque opération. N'enregistre rien."""
    return [{**op.model_dump(mode="json"), **_proposition(op)} for op in req.operations]


class OperationSaisie(OperationIn):
    account_number: str | None = Field(default=None, max_length=20)
    compte_propose: str | None = Field(default=None, max_length=20)


class BrouillardSaisi(BaseModel):
    operations: list[OperationSaisie] = Field(min_length=1, max_length=500)


@router.post("/book", status_code=201)
def save_book(req: BrouillardSaisi, request: Request, org_id: uuid.UUID = Depends(organisation_cible),
              db: Session = Depends(get_db), user: Profile = Depends(get_current_user)):
    """Enregistre le brouillard : une écriture CA en attente par opération, sur la caisse
    de la devise et le compte choisi. Tout ou rien : une ligne invalide (compte
    manquant, caisse insuffisante…) refuse l'ensemble et indique son numéro.
    Un virement (585) crée aussi l'écriture BQ correspondante (521 / 585)."""
    creees, acceptees = [], 0
    for i, op in enumerate(req.operations, start=1):
        try:
            compte = (op.account_number or "").strip()
            if not compte:
                raise HTTPException(422, "opération à classer : choisir un compte avant d'enregistrer")
            if est_caisse(compte):
                raise HTTPException(422, "la contrepartie d'une opération de caisse ne peut pas être une caisse")
            devise = op.currency.upper()
            caisse = CAISSE_PAR_DEVISE.get(devise)
            if caisse is None:
                raise HTTPException(422, f"devise de caisse non prise en charge : {devise}")
            m = op.amount
            lignes = ([{"account_number": caisse, "debit": m, "label": op.label},
                       {"account_number": compte, "credit": m, "label": op.label}] if op.direction == "in" else
                      [{"account_number": compte, "debit": m, "label": op.label},
                       {"account_number": caisse, "credit": m, "label": op.label}])
            transfert = f"VIR-{uuid.uuid4().hex[:10].upper()}" if compte.startswith(VIREMENT) else None
            ecritures = [creer_ecriture(db, org_id, user, lines=lignes, date=op.date, label=op.label,
                                        journal_code="CA", currency=devise, source="brouillard",
                                        entry_ref=op.piece or None, transfer_ref=transfert)]
            if transfert:
                banque = ([{"account_number": BANQUE, "debit": m, "label": op.label},
                           {"account_number": compte, "credit": m, "label": op.label}] if op.direction == "out" else
                          [{"account_number": compte, "debit": m, "label": op.label},
                           {"account_number": BANQUE, "credit": m, "label": op.label}])
                ecritures.append(creer_ecriture(db, org_id, user, lines=banque, date=op.date, label=op.label,
                                                journal_code="BQ", currency=devise, source="brouillard",
                                                entry_ref=op.piece or None, transfer_ref=transfert))
            db.flush()
        except HTTPException as e:
            db.rollback()
            raise HTTPException(e.status_code, f"Ligne {i} : {e.detail}")
        acceptees += int(bool(op.compte_propose) and op.compte_propose == compte)
        creees.extend(ecritures)
    db.commit()
    # Mesure de la qualité des propositions (Lot 3) : acceptées telles quelles ou corrigées
    log_action(db, user.id, "cash.book", {"operations": len(req.operations), "propositions_acceptees": acceptees,
                                          "ecritures": len(creees)}, client_ip(request), org_id)
    return {"created": [serialiser(e) for e in creees], "count": len(creees)}
