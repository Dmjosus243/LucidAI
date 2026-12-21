"""Écritures comptables : format unique des lignes et contrôles.

Format UNIQUE d'une ligne (stockée en JSON dans journal_entries.lines) :
    {"account_number": "571", "debit": 100000.0, "credit": 0.0, "label": "Vente comptoir"}

Règles vérifiées avant toute création ou validation :
  - au moins deux lignes ;
  - débit >= 0, crédit >= 0, jamais les deux sur la même ligne, jamais une ligne à zéro ;
  - total débit = total crédit (au centime) ;
  - chaque compte existe dans le plan de l'organisation ET est actif.

Les calculs se font en Decimal (jamais en float). Le stockage JSON garde des nombres
à 2 décimales en attendant la table journal_entry_lines en Numeric(18,2) (Lot 2).
"""
from decimal import ROUND_HALF_UP, Decimal, InvalidOperation

CENT = Decimal("0.01")
ZERO = Decimal("0.00")
JOURNAUX = {"CA", "BQ", "AC", "VE", "OD"}
DEVISES = {"CDF", "USD"}
STATUTS_DEFINITIFS = {"validated"}
# Une balance « provisoire » inclut les écritures en attente ; les rejetées ne comptent jamais.
STATUTS_PROVISOIRES = {"validated", "pending"}


class EcritureInvalide(ValueError):
    """Écriture refusée. Le message est destiné à l'utilisateur (HTTP 422)."""


def to_decimal(value, champ: str = "montant") -> Decimal:
    if value is None or value == "":
        return ZERO
    if isinstance(value, float):
        value = repr(value)
    try:
        d = Decimal(str(value).replace(" ", "").replace("\u00a0", ""))
    except (InvalidOperation, ValueError):
        raise EcritureInvalide(f"{champ} invalide : {value!r}")
    if not d.is_finite():
        raise EcritureInvalide(f"{champ} invalide : {value!r}")
    return d.quantize(CENT, rounding=ROUND_HALF_UP)


def normaliser_ligne(raw: dict, position: int) -> dict:
    """Convertit une ligne au format unique, ou lève EcritureInvalide."""
    if not isinstance(raw, dict):
        raise EcritureInvalide(f"Ligne {position} : format invalide")
    numero = str(raw.get("account_number") or "").strip()
    if not numero.isdigit():
        raise EcritureInvalide(f"Ligne {position} : numéro de compte manquant ou invalide")
    debit = to_decimal(raw.get("debit"), f"Ligne {position} : débit")
    credit = to_decimal(raw.get("credit"), f"Ligne {position} : crédit")
    if debit < 0 or credit < 0:
        raise EcritureInvalide(f"Ligne {position} : les montants doivent être positifs")
    if debit > 0 and credit > 0:
        raise EcritureInvalide(f"Ligne {position} : une ligne est soit au débit, soit au crédit")
    if debit == 0 and credit == 0:
        raise EcritureInvalide(f"Ligne {position} : montant nul")
    return {"account_number": numero, "debit": debit, "credit": credit,
            "label": str(raw.get("label") or "")[:200]}


def normaliser_lignes(raw_lines) -> list[dict]:
    if not isinstance(raw_lines, list) or len(raw_lines) < 2:
        raise EcritureInvalide("Une écriture comporte au moins deux lignes")
    lignes = [normaliser_ligne(r, i + 1) for i, r in enumerate(raw_lines)]
    total_d = sum((ln["debit"] for ln in lignes), ZERO)
    total_c = sum((ln["credit"] for ln in lignes), ZERO)
    if total_d != total_c:
        raise EcritureInvalide(f"Écriture déséquilibrée : débit {total_d} ≠ crédit {total_c}")
    return lignes


def verifier_comptes(lignes: list[dict], comptes_actifs: dict) -> None:
    """Refuse les comptes absents du plan de l'organisation ou désactivés."""
    inconnus = sorted({ln["account_number"] for ln in lignes} - set(comptes_actifs))
    if inconnus:
        raise EcritureInvalide(
            "Compte(s) inexistant(s) ou inactif(s) dans le plan de comptes : " + ", ".join(inconnus)
        )


def lignes_pour_stockage(lignes: list[dict]) -> list[dict]:
    """Lignes normalisées -> JSON (nombres à 2 décimales)."""
    return [{"account_number": ln["account_number"], "debit": float(ln["debit"]),
             "credit": float(ln["credit"]), "label": ln["label"]} for ln in lignes]


def lignes_stockees(entry_lines) -> list[dict] | None:
    """Relit les lignes d'une écriture stockée. None si elles ne respectent pas le
    format unique (écriture ancienne non migrée) : l'écriture est alors ignorée par
    les états financiers et signalée."""
    try:
        return normaliser_lignes(entry_lines)
    except EcritureInvalide:
        return None


def controler_ecriture(raw_lines, comptes_actifs: dict) -> list[dict]:
    """Normalise, équilibre et vérifie les comptes. Renvoie les lignes normalisées."""
    lignes = normaliser_lignes(raw_lines)
    verifier_comptes(lignes, comptes_actifs)
    return lignes
