"""Routes comptables : états financiers, plan de comptes, saisie et validation d'écritures.

Toutes exigent un jeton. L'organisation est TOUJOURS celle de l'utilisateur ; seul le
super_admin peut en préciser une autre (paramètre organization_id). Un autre
utilisateur qui en précise une différente de la sienne reçoit 404.
"""
import uuid

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from api.audit import log_action
from api.dependencies import client_ip, get_current_user, is_super_admin, require_manager_or_above
from database import ChartOfAccount, Organization, Profile, get_db
from engine.accounting import (
    check_transfers, get_balance_sheet, get_income_statement, get_journal, get_ledger, get_trial_balance,
)
from services.ecritures_service import (
    creer_ecriture, ecriture_de_l_organisation, rejeter_ecriture, serialiser, valider_ecriture,
)

router = APIRouter(prefix="/accounting", tags=["Comptabilité"])


def organisation_cible(
    organization_id: uuid.UUID | None = Query(None, description="Réservé au super_admin"),
    user: Profile = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> uuid.UUID:
    if organization_id is not None and organization_id != user.organization_id:
        if not is_super_admin(user) or db.get(Organization, organization_id) is None:
            raise HTTPException(404, "Organisation introuvable")
        return organization_id
    if user.organization_id is None:
        raise HTTPException(404, "Organisation introuvable")
    return user.organization_id


# ---------- États ----------

@router.get("/ledger")
def ledger(org_id: uuid.UUID = Depends(organisation_cible), db: Session = Depends(get_db),
           account_number: str | None = Query(None, max_length=20),
           date_from: str | None = None, date_to: str | None = None):
    """Grand livre (écritures validées uniquement)."""
    return get_ledger(db, org_id, account_number, date_from, date_to)


@router.get("/balance")
def trial_balance(org_id: uuid.UUID = Depends(organisation_cible), db: Session = Depends(get_db),
                  date_from: str | None = None, date_to: str | None = None,
                  provisoire: bool = Query(False, description="Inclure les écritures en attente")):
    """Balance générale. Par défaut : écritures validées seulement."""
    return get_trial_balance(db, org_id, date_from, date_to, provisoire=provisoire)


@router.get("/journal")
def journal(org_id: uuid.UUID = Depends(organisation_cible), db: Session = Depends(get_db),
            date_from: str | None = None, date_to: str | None = None,
            journal_code: str | None = Query(None, max_length=4)):
    return get_journal(db, org_id, date_from, date_to, journal_code)


@router.get("/income-statement")
def income_statement(org_id: uuid.UUID = Depends(organisation_cible), db: Session = Depends(get_db),
                     date_from: str | None = None, date_to: str | None = None):
    return get_income_statement(db, org_id, date_from, date_to)


@router.get("/balance-sheet")
def balance_sheet(org_id: uuid.UUID = Depends(organisation_cible), db: Session = Depends(get_db),
                  date_to: str | None = None):
    return get_balance_sheet(db, org_id, date_to)


@router.get("/transfers/check")
def transfers_check(org_id: uuid.UUID = Depends(organisation_cible), db: Session = Depends(get_db),
                    date_to: str | None = None):
    """Contrôle du compte 585 : doit être soldé à chaque arrêté."""
    return check_transfers(db, org_id, date_to)


# ---------- Plan de comptes ----------

@router.get("/accounts")
def accounts(org_id: uuid.UUID = Depends(organisation_cible), db: Session = Depends(get_db),
             actifs_seulement: bool = True):
    q = db.query(ChartOfAccount).filter(ChartOfAccount.organization_id == org_id)
    if actifs_seulement:
        q = q.filter(ChartOfAccount.is_active.is_(True))
    return [
        {"account_number": a.account_number, "account_name": a.account_name,
         "nature": a.account_type, "is_active": a.is_active}
        for a in q.order_by(ChartOfAccount.account_number).all()
    ]


# ---------- Écritures ----------

class LigneIn(BaseModel):
    account_number: str = Field(min_length=1, max_length=20)
    debit: float | str | None = None
    credit: float | str | None = None
    label: str = Field(default="", max_length=200)


class EcritureIn(BaseModel):
    date: str = Field(min_length=8, max_length=10)
    label: str = Field(default="", max_length=200)
    journal_code: str = "OD"
    currency: str = "CDF"
    lines: list[LigneIn] = Field(min_length=2, max_length=200)


@router.post("/entries")
def create_entry(req: EcritureIn, request: Request, org_id: uuid.UUID = Depends(organisation_cible),
                 db: Session = Depends(get_db), user: Profile = Depends(get_current_user)):
    """Crée une écriture en attente. 422 si un compte est inexistant ou inactif,
    ou si l'écriture est déséquilibrée."""
    entry = creer_ecriture(db, org_id, user, lines=[ln.model_dump() for ln in req.lines], date=req.date,
                           label=req.label, journal_code=req.journal_code, currency=req.currency)
    db.commit()
    log_action(db, user.id, "accounting.entry_create", {"entry_ref": entry.entry_ref},
               client_ip(request), org_id)
    return serialiser(entry)


@router.get("/entries/{entry_id}")
def get_entry(entry_id: uuid.UUID, org_id: uuid.UUID = Depends(organisation_cible),
              db: Session = Depends(get_db)):
    return serialiser(ecriture_de_l_organisation(db, entry_id, org_id))


@router.post("/entries/{entry_id}/validate")
def validate_entry(entry_id: uuid.UUID, request: Request, org_id: uuid.UUID = Depends(organisation_cible),
                   db: Session = Depends(get_db), user: Profile = Depends(get_current_user)):
    require_manager_or_above(user)
    entry = valider_ecriture(db, ecriture_de_l_organisation(db, entry_id, org_id), user)
    db.commit()
    log_action(db, user.id, "accounting.entry_validate", {"entry_ref": entry.entry_ref},
               client_ip(request), org_id)
    return serialiser(entry)


@router.post("/entries/{entry_id}/reject")
def reject_entry(entry_id: uuid.UUID, request: Request, org_id: uuid.UUID = Depends(organisation_cible),
                 db: Session = Depends(get_db), user: Profile = Depends(get_current_user)):
    require_manager_or_above(user)
    entry = rejeter_ecriture(ecriture_de_l_organisation(db, entry_id, org_id))
    db.commit()
    log_action(db, user.id, "accounting.entry_reject", {"entry_ref": entry.entry_ref},
               client_ip(request), org_id)
    return serialiser(entry)
