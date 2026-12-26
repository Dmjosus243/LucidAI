"""Moteur comptable LucidAI (SYSCOHADA révisé).

Grand livre, balance, journal, compte de résultat, bilan et contrôle des virements
internes (compte 585), calculés en Decimal à partir des écritures de l'organisation.

Règles :
  - seules les écritures « validated » entrent dans les états ; une balance
    « provisoire » (paramètre explicite) ajoute les écritures « pending » ;
    les écritures « rejected » n'entrent jamais ;
  - une écriture que la migration 0003 n'a pas pu convertir (statut « a_corriger »)
    est exclue et listée dans « ecritures_ignorees » (à ressaisir) ;
  - les montants sont ceux des lignes en CDF (journal_entry_lines, Numeric(18,2)) ;
  - résultat = classes 6 et 7 + classes 81 à 89 (HAO, participation, impôts) ;
    il est reporté au passif (compte 13) dans le bilan ;
  - un compte de trésorerie (classe 5) créditeur figure en trésorerie-passif.
"""
from datetime import date, datetime
from decimal import Decimal

from sqlalchemy.orm import Session

from database import JournalEntry
from engine.ecritures import STATUT_A_CORRIGER, STATUTS_DEFINITIFS, STATUTS_PROVISOIRES, ZERO, lignes_de
from services.plan_comptable import intitules

COMPTE_VIREMENTS = "585"
CHARGES_HAO = ("81", "83", "85", "87", "89")
PRODUITS_HAO = ("82", "84", "86", "88")


def _f(d: Decimal) -> float:
    return float(d)


def parse_date(value) -> date | None:
    if not value:
        return None
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    for fmt in ("%Y-%m-%d", "%d/%m/%Y", "%Y/%m/%d", "%d-%m-%Y", "%Y%m%d"):
        try:
            return datetime.strptime(str(value).strip(), fmt).date()
        except ValueError:
            continue
    return None


def _ecritures(db: Session, organization_id, statuts, date_from=None, date_to=None):
    """(écritures retenues avec leurs lignes, écritures ignorées)."""
    d_from, d_to = parse_date(date_from), parse_date(date_to)
    base = db.query(JournalEntry).filter(JournalEntry.organization_id == organization_id)
    q = base.filter(JournalEntry.status.in_(statuts))
    if d_from:
        q = q.filter(JournalEntry.date >= d_from)
    if d_to:
        q = q.filter(JournalEntry.date <= d_to)
    retenues, ignorees = [], []
    if d_from or d_to:
        for e in base.filter(JournalEntry.status.in_(statuts), JournalEntry.date.is_(None)):
            ignorees.append({"entry_ref": e.entry_ref, "raison": "écriture sans date"})
    for e in base.filter(JournalEntry.status == STATUT_A_CORRIGER):
        ignorees.append({"entry_ref": e.entry_ref, "raison": "écriture ancienne inconvertible, à ressaisir"})
    for e in q.all():
        lignes = lignes_de(e)
        if lignes is None:
            ignorees.append({"entry_ref": e.entry_ref, "raison": "lignes absentes ou déséquilibrées"})
            continue
        retenues.append((e, e.date, lignes))
    retenues.sort(key=lambda t: (t[1] or date.min, t[0].numero or "~", t[0].entry_ref or ""))
    return retenues, ignorees


def _soldes(retenues) -> dict[str, dict]:
    comptes: dict[str, dict] = {}
    for _, _, lignes in retenues:
        for ln in lignes:
            c = comptes.setdefault(ln["account_number"], {"debit": ZERO, "credit": ZERO})
            c["debit"] += ln["debit"]
            c["credit"] += ln["credit"]
    return comptes


# ============================================================
# GRAND LIVRE
# ============================================================

def get_ledger(db: Session, organization_id, account_number=None, date_from=None, date_to=None) -> dict:
    retenues, ignorees = _ecritures(db, organization_id, STATUTS_DEFINITIFS, date_from, date_to)
    noms = intitules(db, organization_id)
    comptes: dict[str, dict] = {}
    for e, d, lignes in retenues:
        for ln in lignes:
            num = ln["account_number"]
            if account_number and num != account_number:
                continue
            c = comptes.setdefault(num, {"account_number": num, "account_name": noms.get(num, ""),
                                         "entries": [], "td": ZERO, "tc": ZERO})
            c["td"] += ln["debit"]
            c["tc"] += ln["credit"]
            c["entries"].append({
                "date": d.isoformat() if d else None, "entry_ref": e.entry_ref, "numero": e.numero,
                "journal_code": e.journal_code, "label": ln["label"] or (e.label or ""),
                "debit": _f(ln["debit"]), "credit": _f(ln["credit"]),
                "solde_cumule": _f(c["td"] - c["tc"]),
            })
    out = []
    for num in sorted(comptes):
        c = comptes[num]
        out.append({"account_number": num, "account_name": c["account_name"], "entries": c["entries"],
                    "total_debit": _f(c["td"]), "total_credit": _f(c["tc"]),
                    "balance": _f(c["td"] - c["tc"])})
    return {"organization_id": str(organization_id), "period": {"from": date_from, "to": date_to},
            "accounts": out, "total_accounts": len(out), "ecritures_ignorees": ignorees}


# ============================================================
# BALANCE GÉNÉRALE
# ============================================================

def get_trial_balance(db: Session, organization_id, date_from=None, date_to=None, provisoire: bool = False) -> dict:
    statuts = STATUTS_PROVISOIRES if provisoire else STATUTS_DEFINITIFS
    retenues, ignorees = _ecritures(db, organization_id, statuts, date_from, date_to)
    noms = intitules(db, organization_id)
    soldes = _soldes(retenues)
    lignes = []
    td = tc = tsd = tsc = ZERO
    for num in sorted(soldes):
        s = soldes[num]
        solde = s["debit"] - s["credit"]
        lignes.append({
            "account_number": num, "account_name": noms.get(num, ""),
            "total_debit": _f(s["debit"]), "total_credit": _f(s["credit"]),
            "solde_debiteur": _f(solde) if solde > 0 else 0.0,
            "solde_crediteur": _f(-solde) if solde < 0 else 0.0,
        })
        td += s["debit"]
        tc += s["credit"]
        if solde > 0:
            tsd += solde
        else:
            tsc -= solde
    return {
        "organization_id": str(organization_id), "period": {"from": date_from, "to": date_to},
        "provisoire": provisoire,
        "statuts_inclus": sorted(statuts),
        "accounts": lignes,
        "totals": {"total_debit": _f(td), "total_credit": _f(tc),
                   "total_solde_debiteur": _f(tsd), "total_solde_crediteur": _f(tsc)},
        "is_balanced": td == tc,
        "difference": _f(td - tc),
        "ecritures_ignorees": ignorees,
        "controle_virements": _controle_585(retenues),
    }


# ============================================================
# JOURNAL
# ============================================================

def get_journal(db: Session, organization_id, date_from=None, date_to=None, journal_code=None) -> dict:
    """Journal de toutes les écritures (tous statuts), du plus récent au plus ancien."""
    retenues, ignorees = _ecritures(db, organization_id, {"validated", "pending", "rejected"}, date_from, date_to)
    out = []
    for e, d, lignes in reversed(retenues):
        if journal_code and e.journal_code != journal_code:
            continue
        out.append({
            "id": str(e.id), "entry_ref": e.entry_ref, "numero": e.numero,
            "reverses_id": str(e.reverses_id) if e.reverses_id else None,
            "date": d.isoformat() if d else None,
            "journal_code": e.journal_code, "label": e.label, "currency": e.currency,
            "source": e.source, "status": e.status, "confidence": e.confidence,
            "transfer_ref": e.transfer_ref,
            "lines": [{"account_number": ln["account_number"], "debit": _f(ln["debit"]),
                       "credit": _f(ln["credit"]), "label": ln["label"]} for ln in lignes],
        })
    return {"organization_id": str(organization_id), "entries": out, "total_entries": len(out),
            "ecritures_ignorees": ignorees}


# ============================================================
# COMPTE DE RÉSULTAT
# ============================================================

def _calcul_resultat(soldes: dict, noms: dict) -> dict:
    charges, produits = [], []
    tot = {"ao_charges": ZERO, "ao_produits": ZERO, "hao_charges": ZERO, "hao_produits": ZERO,
           "participation": ZERO, "impots": ZERO}
    for num in sorted(soldes):
        s = soldes[num]
        if num.startswith("6") or num.startswith(CHARGES_HAO):
            montant = s["debit"] - s["credit"]
            charges.append({"account_number": num, "account_name": noms.get(num, ""), "montant": _f(montant)})
            if num.startswith("6"):
                tot["ao_charges"] += montant
            elif num.startswith("87"):
                tot["participation"] += montant
            elif num.startswith("89"):
                tot["impots"] += montant
            else:
                tot["hao_charges"] += montant
        elif num.startswith("7") or num.startswith(PRODUITS_HAO):
            montant = s["credit"] - s["debit"]
            produits.append({"account_number": num, "account_name": noms.get(num, ""), "montant": _f(montant)})
            if num.startswith("7"):
                tot["ao_produits"] += montant
            else:
                tot["hao_produits"] += montant
    rao = tot["ao_produits"] - tot["ao_charges"]
    rhao = tot["hao_produits"] - tot["hao_charges"]
    net = rao + rhao - tot["participation"] - tot["impots"]
    total_charges = tot["ao_charges"] + tot["hao_charges"] + tot["participation"] + tot["impots"]
    total_produits = tot["ao_produits"] + tot["hao_produits"]
    return {
        "charges": charges, "produits": produits,
        "total_charges": _f(total_charges), "total_produits": _f(total_produits),
        "resultat_activites_ordinaires": _f(rao),
        "resultat_hors_activites_ordinaires": _f(rhao),
        "participation_des_travailleurs": _f(tot["participation"]),
        "impots_sur_le_resultat": _f(tot["impots"]),
        "resultat_net": _f(net),
        "_net": net,
        "type": "benefice" if net > 0 else "perte" if net < 0 else "equilibre",
    }


def get_income_statement(db: Session, organization_id, date_from=None, date_to=None) -> dict:
    retenues, ignorees = _ecritures(db, organization_id, STATUTS_DEFINITIFS, date_from, date_to)
    res = _calcul_resultat(_soldes(retenues), intitules(db, organization_id))
    res.pop("_net")
    return {"organization_id": str(organization_id), "period": {"from": date_from, "to": date_to},
            **res, "ecritures_ignorees": ignorees}


# ============================================================
# BILAN
# ============================================================

def _rubrique_bilan(num: str, solde: Decimal) -> tuple[str, str, Decimal] | None:
    """(côté, rubrique, montant) d'un compte de bilan ; None pour les classes 6 à 9."""
    classe = num[0]
    if classe == "1":
        rubrique = "capitaux_propres" if num[:2] in ("10", "11", "12", "13", "14", "15") else "dettes_financieres"
        return "passif", rubrique, -solde
    if classe == "2":
        return "actif", "actif_immobilise", solde  # 28x / 29x créditeurs : montants négatifs (en déduction)
    if classe == "3":
        return "actif", "actif_circulant", solde
    if classe == "4":
        if num.startswith("49") and not num.startswith("499"):
            return "actif", "actif_circulant", solde  # dépréciations, en déduction de l'actif
        if solde >= 0:
            return "actif", "actif_circulant", solde
        return "passif", "passif_circulant", -solde
    if classe == "5":
        if num.startswith("59") and not num.startswith("599"):
            return "actif", "tresorerie_actif", solde
        if solde >= 0:
            return "actif", "tresorerie_actif", solde
        return "passif", "tresorerie_passif", -solde  # découvert 521, crédits 56…
    return None


def get_balance_sheet(db: Session, organization_id, date_to=None) -> dict:
    """Bilan à une date : cumul de toutes les écritures validées jusqu'à cette date.
    (Les exercices et les reports à nouveau arrivent au Lot 2.)"""
    retenues, ignorees = _ecritures(db, organization_id, STATUTS_DEFINITIFS, None, date_to)
    noms = intitules(db, organization_id)
    soldes = _soldes(retenues)
    actif = {"actif_immobilise": [], "actif_circulant": [], "tresorerie_actif": []}
    passif = {"capitaux_propres": [], "dettes_financieres": [], "passif_circulant": [], "tresorerie_passif": []}
    total_actif = total_passif = ZERO
    for num in sorted(soldes):
        s = soldes[num]
        solde = s["debit"] - s["credit"]
        if solde == 0:
            continue
        r = _rubrique_bilan(num, solde)
        if r is None:
            continue
        cote, rubrique, montant = r
        item = {"account_number": num, "account_name": noms.get(num, ""), "montant": _f(montant)}
        if cote == "actif":
            actif[rubrique].append(item)
            total_actif += montant
        else:
            passif[rubrique].append(item)
            total_passif += montant

    resultat = _calcul_resultat(soldes, noms)["_net"]
    if resultat != 0:
        passif["capitaux_propres"].append({
            "account_number": "13", "account_name": "Résultat net de l'exercice (en instance d'affectation)",
            "montant": _f(resultat),
        })
        total_passif += resultat

    return {
        "organization_id": str(organization_id), "date_to": date_to,
        "actif": actif, "passif": passif,
        "resultat_net": _f(resultat),
        "total_actif": _f(total_actif), "total_passif": _f(total_passif),
        "is_balanced": total_actif == total_passif,
        "ecart": _f(total_actif - total_passif),
        "ecritures_ignorees": ignorees,
        "controle_virements": _controle_585(retenues),
    }


# ============================================================
# CONTRÔLE DES VIREMENTS INTERNES (585)
# ============================================================

def _controle_585(retenues) -> dict:
    """Le compte 585 doit être soldé : chaque sortie de caisse vers la banque (ou
    l'inverse) doit avoir sa contrepartie. Liste les virements non appariés."""
    par_ref: dict[str, dict] = {}
    solde = ZERO
    for e, d, lignes in retenues:
        mouvement = sum((ln["debit"] - ln["credit"] for ln in lignes
                         if ln["account_number"].startswith(COMPTE_VIREMENTS)), ZERO)
        if mouvement == 0 and not any(ln["account_number"].startswith(COMPTE_VIREMENTS) for ln in lignes):
            continue
        solde += mouvement
        ref = e.transfer_ref or f"sans-reference:{e.entry_ref}"
        g = par_ref.setdefault(ref, {"transfer_ref": e.transfer_ref, "solde": ZERO, "ecritures": []})
        g["solde"] += mouvement
        g["ecritures"].append({"entry_ref": e.entry_ref, "journal_code": e.journal_code,
                               "date": d.isoformat() if d else None, "montant_585": _f(mouvement)})
    non_apparies = [
        {"transfer_ref": g["transfer_ref"], "solde": _f(g["solde"]), "ecritures": g["ecritures"]}
        for g in par_ref.values() if g["solde"] != 0
    ]
    return {
        "compte": COMPTE_VIREMENTS, "solde": _f(solde), "est_solde": solde == 0,
        "alerte": None if solde == 0 and not non_apparies else
        f"Le compte {COMPTE_VIREMENTS} (virements de fonds) n'est pas soldé : "
        f"{len(non_apparies)} virement(s) sans contrepartie.",
        "virements_non_apparies": non_apparies,
    }


def check_transfers(db: Session, organization_id, date_to=None) -> dict:
    retenues, _ = _ecritures(db, organization_id, STATUTS_DEFINITIFS, None, date_to)
    return {"organization_id": str(organization_id), "date_to": date_to, **_controle_585(retenues)}
