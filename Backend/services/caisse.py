"""Caisse (Lot 2c) : solde théorique, interdiction du solde créditeur, billetage.

- La caisse est suivie par devise : 5711 en CDF, 5712 en USD. Une ligne sur 5711 doit
  appartenir à une écriture en CDF, une ligne sur 5712 à une écriture en USD : le solde
  de 5712 se lit alors en dollars (montants devise), sans effet de change.
- Une caisse ne peut pas être créditrice : une sortie qui rendrait un compte 571x
  créditeur à sa date OU à une date ultérieure (sorties déjà saisies après elle) est
  refusée (HTTP 422). Le solde compte les écritures validées ET en attente : l'argent
  d'une sortie en attente est déjà sorti de la caisse.
- Billetage : comptage par coupure (referentiels/coupures.csv), comparé au solde
  théorique en fin de journée. Un écart crée une écriture EN ATTENTE, qu'un
  gestionnaire valide : manquant 658 / 571x, excédent 571x / 758.
"""
import csv
import uuid
from datetime import date
from decimal import Decimal, InvalidOperation
from functools import lru_cache
from pathlib import Path

from fastapi import HTTPException
from sqlalchemy.orm import Session

from database import CashCount, CashCountLine, ChartOfAccount, JournalEntry, JournalEntryLine, Profile

COUPURES = Path(__file__).resolve().parents[1] / "referentiels" / "coupures.csv"
CAISSES = {"5711": "CDF", "5712": "USD"}
CAISSE_PAR_DEVISE = {d: c for c, d in CAISSES.items()}
PREFIXE_CAISSE = "571"
STATUTS_CAISSE = ("validated", "pending")
COMPTE_MANQUANT = "658"   # Charges diverses (à confirmer par l'expert-comptable)
COMPTE_EXCEDENT = "758"   # Produits divers (à confirmer par l'expert-comptable)
ZERO = Decimal("0.00")


def est_caisse(numero: str) -> bool:
    return numero.startswith(PREFIXE_CAISSE)


def devise_de_caisse(numero: str) -> str:
    """Devise de lecture du solde : USD pour 5712, CDF sinon (571 collectif compris)."""
    return CAISSES.get(numero, "CDF")


@lru_cache(maxsize=1)
def coupures() -> dict[str, tuple[Decimal, ...]]:
    with COUPURES.open(encoding="utf-8", newline="") as f:
        lignes = [ln for ln in f if not ln.startswith("#")]
    par_devise: dict[str, list[Decimal]] = {}
    for row in csv.DictReader(lignes, delimiter=";"):
        par_devise.setdefault(row["devise"].strip(), []).append(Decimal(row["valeur"].strip()))
    return {d: tuple(sorted(v, reverse=True)) for d, v in par_devise.items()}


# ---------------------------------------------------------------- contrôles d'écriture

def verifier_devise_caisse(lignes: list[dict], devise: str) -> None:
    for ln in lignes:
        attendue = CAISSES.get(ln["account_number"])
        if attendue and attendue != devise:
            raise HTTPException(422, f"Le compte {ln['account_number']} est la caisse en {attendue} : "
                                     f"il ne peut pas figurer dans une écriture en {devise}")


def _montant(ln: dict, numero: str) -> Decimal:
    """Mouvement d'une ligne dans la devise de lecture de la caisse."""
    if devise_de_caisse(numero) != "CDF":
        return Decimal(ln.get("debit_devise") or 0) - Decimal(ln.get("credit_devise") or 0)
    return Decimal(ln["debit"]) - Decimal(ln["credit"])


def _mouvements_par_date(db: Session, organization_id, numero: str) -> dict[date, Decimal]:
    rows = (db.query(JournalEntry.date, JournalEntryLine.debit, JournalEntryLine.credit,
                     JournalEntryLine.debit_devise, JournalEntryLine.credit_devise)
            .join(JournalEntryLine, JournalEntryLine.entry_id == JournalEntry.id)
            .join(ChartOfAccount, ChartOfAccount.id == JournalEntryLine.account_id)
            .filter(JournalEntry.organization_id == organization_id, ChartOfAccount.account_number == numero,
                    JournalEntry.status.in_(STATUTS_CAISSE), JournalEntry.date.isnot(None))
            .all())
    par_date: dict[date, Decimal] = {}
    for d, debit, credit, dd, cd in rows:
        m = _montant({"debit": debit, "credit": credit, "debit_devise": dd, "credit_devise": cd}, numero)
        par_date[d] = par_date.get(d, ZERO) + m
    return par_date


def solde_caisse(db: Session, organization_id, numero: str, jour: date) -> Decimal:
    """Solde du compte de caisse en fin de journée (validées et en attente)."""
    return sum((m for d, m in _mouvements_par_date(db, organization_id, numero).items() if d <= jour), ZERO)


def verifier_caisse_non_creditrice(db: Session, organization_id, lignes: list[dict], jour: date) -> None:
    """HTTP 422 si l'écriture rendrait un compte 571x créditeur à sa date ou après."""
    deltas: dict[str, Decimal] = {}
    for ln in lignes:
        if est_caisse(ln["account_number"]):
            deltas[ln["account_number"]] = deltas.get(ln["account_number"], ZERO) + _montant(ln, ln["account_number"])
    for numero, delta in deltas.items():
        if delta >= 0:
            continue
        # Verrou sur le compte : deux sorties simultanées ne passent pas toutes deux le contrôle
        (db.query(ChartOfAccount)
         .filter(ChartOfAccount.organization_id == organization_id, ChartOfAccount.account_number == numero)
         .with_for_update().first())
        mouvements = _mouvements_par_date(db, organization_id, numero)
        solde = sum((m for d, m in mouvements.items() if d <= jour), ZERO) + delta
        devise = devise_de_caisse(numero)
        if solde < 0:
            raise HTTPException(422, f"Sortie refusée : la caisse {numero} serait créditrice de "
                                     f"{-solde} {devise} au {jour.isoformat()}")
        for d in sorted(x for x in mouvements if x > jour):
            solde += mouvements[d]
            if solde < 0:
                raise HTTPException(422, f"Sortie refusée : la caisse {numero} deviendrait créditrice de "
                                         f"{-solde} {devise} au {d.isoformat()} (sorties déjà saisies)")


# ---------------------------------------------------------------- billetage

def compter_caisse(db: Session, organization_id, user: Profile, *, jour: date, devise: str,
                   lignes: list[dict]) -> CashCount:
    """Enregistre un billetage ; un écart crée une écriture en attente. Sans commit."""
    from services.ecritures_service import creer_ecriture  # import circulaire évité

    devise = devise.upper()
    if devise not in CAISSE_PAR_DEVISE:
        raise HTTPException(422, f"Devise de caisse non prise en charge : {devise}")
    acceptees = set(coupures().get(devise, ()))
    quantites: dict[Decimal, int] = {}
    for ln in lignes:
        try:
            valeur = Decimal(str(ln["denomination"]))
        except (InvalidOperation, ValueError, KeyError):
            raise HTTPException(422, f"Coupure invalide : {ln.get('denomination')!r}")
        if valeur not in acceptees:
            raise HTTPException(422, f"Coupure {valeur} {devise} absente du référentiel des coupures")
        if valeur in quantites:
            raise HTTPException(422, f"Coupure {valeur} {devise} en double")
        q = ln.get("quantity")
        if not isinstance(q, int) or isinstance(q, bool) or q < 0:
            raise HTTPException(422, f"Quantité invalide pour la coupure {valeur} : {q!r}")
        quantites[valeur] = q

    numero = CAISSE_PAR_DEVISE[devise]
    compte = sum((v * q for v, q in quantites.items()), ZERO).quantize(Decimal("0.01"))
    theorique = solde_caisse(db, organization_id, numero, jour).quantize(Decimal("0.01"))
    ecart = compte - theorique
    count = CashCount(id=uuid.uuid4(), organization_id=organization_id, count_date=jour, currency=devise,
                      account_number=numero, counted_total=compte, theoretical_total=theorique,
                      difference=ecart, created_by=user.id,
                      lines=[CashCountLine(id=uuid.uuid4(), denomination=v, quantity=q)
                             for v, q in sorted(quantites.items(), reverse=True)])
    if ecart != 0:
        montant = abs(ecart)
        if ecart < 0:
            lignes_ecart = [{"account_number": COMPTE_MANQUANT, "debit": montant, "label": "Manquant de caisse"},
                            {"account_number": numero, "credit": montant, "label": "Manquant de caisse"}]
        else:
            lignes_ecart = [{"account_number": numero, "debit": montant, "label": "Excédent de caisse"},
                            {"account_number": COMPTE_EXCEDENT, "credit": montant, "label": "Excédent de caisse"}]
        count.entry = creer_ecriture(
            db, organization_id, user, lines=lignes_ecart, date=jour, journal_code="CA", currency=devise,
            label=f"Écart de caisse {devise} du {jour:%d/%m/%Y} (billetage)", source="billetage", confidence=1.0)
    db.add(count)
    return count


def serialiser_billetage(c: CashCount) -> dict:
    return {
        "id": str(c.id), "date": c.count_date.isoformat(), "currency": c.currency,
        "account_number": c.account_number, "counted_total": float(c.counted_total),
        "theoretical_total": float(c.theoretical_total), "difference": float(c.difference),
        "lines": [{"denomination": float(ln.denomination), "quantity": ln.quantity,
                   "total": float(ln.denomination * ln.quantity)} for ln in c.lines],
        "entry": ({"id": str(c.entry.id), "entry_ref": c.entry.entry_ref, "status": c.entry.status,
                   "numero": c.entry.numero} if c.entry is not None else None),
        "created_at": c.created_at.isoformat() if c.created_at else None,
    }
