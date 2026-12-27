"""Routes comptables : états financiers, plan de comptes, saisie et validation d'écritures.

Toutes exigent un jeton. L'organisation est TOUJOURS celle de l'utilisateur ; seul le
super_admin peut en préciser une autre (paramètre organization_id). Un autre
utilisateur qui en précise une différente de la sienne reçoit 404.
"""
import re
import uuid
from datetime import date as Date

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from fastapi.responses import Response
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from api.audit import log_action
from api.dependencies import (
    client_ip, get_current_user, is_super_admin, require_manager_or_above, require_org_admin,
)
from database import ChartOfAccount, ExchangeRate, JournalEntry, Organization, Profile, get_db
from engine.accounting import (
    check_transfers, get_balance_sheet, get_income_statement, get_journal, get_ledger, get_trial_balance,
)
from engine.ecritures import DEVISE_COMPTABLE, DEVISES, EcritureInvalide, to_taux
from services.ecritures_service import (
    contre_passer, creer_ecriture, ecriture_de_l_organisation, rejeter_ecriture, serialiser,
    supprimer_ecriture, to_date, valider_ecriture,
)
from services.exports import ETATS, en_excel, en_pdf, tableau_de
from services.periodes import (
    cloturer_periode, journaux, lister_periodes, periode_de_l_organisation, rouvrir_periode, serialiser_periode,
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
    entry = rejeter_ecriture(db, ecriture_de_l_organisation(db, entry_id, org_id))
    db.commit()
    log_action(db, user.id, "accounting.entry_reject", {"entry_ref": entry.entry_ref},
               client_ip(request), org_id)
    return serialiser(entry)


# ---------- Taux de change (saisis par l'organisation) ----------

class TauxIn(BaseModel):
    rate_date: Date
    currency: str = Field(min_length=3, max_length=3)
    rate: float | str = Field(description="CDF pour 1 unité de devise")
    source: str = Field(min_length=2, max_length=120, description="Ex. : taux indicatif BCC du jour")


def _taux_json(t: ExchangeRate) -> dict:
    return {"id": str(t.id), "rate_date": t.rate_date.isoformat(), "currency": t.currency,
            "rate": str(t.rate), "source": t.source,
            "created_at": t.created_at.isoformat() if t.created_at else None}


@router.get("/exchange-rates")
def list_rates(org_id: uuid.UUID = Depends(organisation_cible), db: Session = Depends(get_db),
               currency: str | None = Query(None, max_length=3), limit: int = Query(100, ge=1, le=1000)):
    q = db.query(ExchangeRate).filter(ExchangeRate.organization_id == org_id)
    if currency:
        q = q.filter(ExchangeRate.currency == currency.upper())
    return [_taux_json(t) for t in q.order_by(ExchangeRate.rate_date.desc()).limit(limit).all()]


@router.post("/exchange-rates", status_code=201)
def create_rate(req: TauxIn, request: Request, org_id: uuid.UUID = Depends(organisation_cible),
                db: Session = Depends(get_db), user: Profile = Depends(get_current_user)):
    """Enregistre le taux du jour. Un taux enregistré n'est pas modifiable (409) : les
    écritures déjà converties en dépendent."""
    require_manager_or_above(user)
    devise = req.currency.upper()
    if devise == DEVISE_COMPTABLE or devise not in DEVISES:
        raise HTTPException(422, f"Devise de taux non prise en charge : {devise}")
    try:
        taux = to_taux(req.rate)
    except EcritureInvalide as e:
        raise HTTPException(422, str(e))
    existe = db.query(ExchangeRate).filter(ExchangeRate.organization_id == org_id,
                                           ExchangeRate.currency == devise,
                                           ExchangeRate.rate_date == req.rate_date).first()
    if existe:
        raise HTTPException(409, f"Un taux {devise} existe déjà pour le {req.rate_date.isoformat()}")
    t = ExchangeRate(id=uuid.uuid4(), organization_id=org_id, rate_date=req.rate_date, currency=devise,
                     rate=taux, source=req.source.strip(), created_by=user.id)
    db.add(t)
    db.commit()
    log_action(db, user.id, "accounting.rate_create",
               {"currency": devise, "rate_date": req.rate_date.isoformat(), "rate": str(taux)},
               client_ip(request), org_id)
    return _taux_json(t)


# ---------- Liste, suppression et contre-passation des écritures ----------

STATUTS = {"pending", "validated", "rejected", "a_corriger"}


@router.get("/entries")
def list_entries(org_id: uuid.UUID = Depends(organisation_cible), db: Session = Depends(get_db),
                 status: str | None = Query(None, max_length=12), journal_code: str | None = Query(None, max_length=4),
                 date_from: str | None = None, date_to: str | None = None,
                 limit: int = Query(200, ge=1, le=1000), offset: int = Query(0, ge=0)):
    """Écritures de l'organisation, de la plus récente à la plus ancienne."""
    q = db.query(JournalEntry).filter(JournalEntry.organization_id == org_id)
    if status:
        if status not in STATUTS:
            raise HTTPException(422, f"Statut inconnu : {status}")
        q = q.filter(JournalEntry.status == status)
    if journal_code:
        q = q.filter(JournalEntry.journal_code == journal_code.upper())
    if date_from:
        q = q.filter(JournalEntry.date >= to_date(date_from))
    if date_to:
        q = q.filter(JournalEntry.date <= to_date(date_to))
    total = q.count()
    rows = (q.order_by(JournalEntry.date.desc(), JournalEntry.created_at.desc())
            .offset(offset).limit(limit).all())
    return {"total": total, "entries": [serialiser(e) for e in rows]}


@router.delete("/entries/{entry_id}")
def delete_entry(entry_id: uuid.UUID, request: Request, org_id: uuid.UUID = Depends(organisation_cible),
                 db: Session = Depends(get_db), user: Profile = Depends(get_current_user)):
    """Supprime une écriture non validée. 409 si elle est validée ou en période fermée."""
    require_manager_or_above(user)
    entry = ecriture_de_l_organisation(db, entry_id, org_id)
    ref = entry.entry_ref
    supprimer_ecriture(db, entry)
    db.commit()
    log_action(db, user.id, "accounting.entry_delete", {"entry_ref": ref}, client_ip(request), org_id)
    return {"ok": True, "entry_ref": ref}


class ContrePassationIn(BaseModel):
    motif: str = Field(min_length=3, max_length=150)
    date: str | None = Field(default=None, max_length=10, description="Par défaut : aujourd'hui")


@router.post("/entries/{entry_id}/reverse")
def reverse_entry(entry_id: uuid.UUID, req: ContrePassationIn, request: Request,
                  org_id: uuid.UUID = Depends(organisation_cible), db: Session = Depends(get_db),
                  user: Profile = Depends(get_current_user)):
    """Contre-passe une écriture validée : écriture inverse validée et numérotée."""
    require_manager_or_above(user)
    origine = ecriture_de_l_organisation(db, entry_id, org_id)
    inverse = contre_passer(db, origine, user, date=req.date, motif=req.motif.strip())
    db.commit()
    log_action(db, user.id, "accounting.entry_reverse",
               {"origine": origine.numero, "contre_passation": inverse.numero, "motif": req.motif.strip()},
               client_ip(request), org_id)
    return serialiser(inverse)


# ---------- Journaux et périodes ----------

@router.get("/journals")
def list_journals(org_id: uuid.UUID = Depends(organisation_cible), db: Session = Depends(get_db)):
    return [{"code": j.code, "name": j.name} for j in journaux(db, org_id)]


@router.get("/periods")
def list_periods(year: int = Query(..., ge=2000, le=2100), org_id: uuid.UUID = Depends(organisation_cible),
                 db: Session = Depends(get_db)):
    """Les douze périodes de l'exercice (créées au besoin, ouvertes)."""
    periodes = lister_periodes(db, org_id, year)
    db.commit()
    return [serialiser_periode(p) for p in periodes]


@router.post("/periods/{period_id}/close")
def close_period(period_id: uuid.UUID, request: Request, org_id: uuid.UUID = Depends(organisation_cible),
                 db: Session = Depends(get_db), user: Profile = Depends(get_current_user)):
    """Ferme la période (gestionnaire). 409 s'il reste des écritures en attente."""
    require_manager_or_above(user)
    p = cloturer_periode(db, periode_de_l_organisation(db, period_id, org_id), user)
    db.commit()
    log_action(db, user.id, "accounting.period_close", {"period": p.start_date.isoformat()},
               client_ip(request), org_id)
    return serialiser_periode(p)


class ReouvertureIn(BaseModel):
    motif: str = Field(min_length=3, max_length=300)


@router.post("/periods/{period_id}/reopen")
def reopen_period(period_id: uuid.UUID, req: ReouvertureIn, request: Request,
                  org_id: uuid.UUID = Depends(organisation_cible), db: Session = Depends(get_db),
                  user: Profile = Depends(get_current_user)):
    """Rouvre une période fermée : administrateur seulement, motif inscrit au journal d'audit."""
    require_org_admin(user)
    p = rouvrir_periode(periode_de_l_organisation(db, period_id, org_id))
    db.commit()
    log_action(db, user.id, "accounting.period_reopen",
               {"period": p.start_date.isoformat(), "motif": req.motif.strip()}, client_ip(request), org_id)
    return serialiser_periode(p)


# ---------- Exports PDF / Excel ----------

@router.get("/export/{etat}")
def export_statement(etat: str, request: Request, format: str = Query("pdf", pattern="^(pdf|xlsx)$"),
                     date_from: str | None = None, date_to: str | None = None,
                     provisoire: bool = False, account_number: str | None = Query(None, max_length=20),
                     org_id: uuid.UUID = Depends(organisation_cible), db: Session = Depends(get_db),
                     user: Profile = Depends(get_current_user)):
    """Grand livre, balance, compte de résultat ou bilan en PDF ou Excel (mêmes chiffres que l'API)."""
    if etat not in ETATS:
        raise HTTPException(404, "État inconnu")
    if etat == "ledger":
        data = get_ledger(db, org_id, account_number, date_from, date_to)
    elif etat == "balance":
        data = get_trial_balance(db, org_id, date_from, date_to, provisoire=provisoire)
    elif etat == "income-statement":
        data = get_income_statement(db, org_id, date_from, date_to)
    else:
        data = get_balance_sheet(db, org_id, date_to)
    org = db.get(Organization, org_id)
    tableau = tableau_de(etat, data, org.name if org else "")
    contenu = en_pdf(tableau) if format == "pdf" else en_excel(tableau)
    media = "application/pdf" if format == "pdf" else \
        "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
    # Nom de fichier : jamais de texte de la requête tel quel dans un en-tête HTTP
    suffixe = re.sub(r"[^0-9-]", "", date_to or "") or "a-ce-jour"
    nom = f"{etat}_{suffixe}.{format}"
    log_action(db, user.id, "accounting.export", {"etat": etat, "format": format}, client_ip(request), org_id)
    return Response(contenu, media_type=media, headers={"Content-Disposition": f'attachment; filename="{nom}"'})
