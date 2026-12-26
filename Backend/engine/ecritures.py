"""Écritures comptables : format unique des lignes et contrôles.

Format UNIQUE d'une ligne (entrée et sortie de l'API) :
    {"account_number": "5711", "debit": 100000.0, "credit": 0.0, "label": "Vente comptoir"}
Stockage : table journal_entry_lines, montants Numeric(18,2) en CDF.

Règles vérifiées avant toute création ou validation :
  - au moins deux lignes ;
  - débit >= 0, crédit >= 0, jamais les deux sur la même ligne, jamais une ligne à zéro ;
  - total débit = total crédit (au centime) ;
  - chaque compte existe dans le plan de l'organisation ET est actif.

Les calculs se font en Decimal (jamais en float).

Devises : une écriture saisie en USD garde ses montants USD (debit_devise /
credit_devise) ; ses montants en CDF (débit / crédit, ceux des états) valent
montant × taux, arrondis au centime. L'écart d'arrondi éventuel est porté sur la
plus grande ligne du côté le plus faible, pour que l'écriture reste équilibrée en CDF.
"""
from decimal import ROUND_HALF_UP, Decimal, InvalidOperation

CENT = Decimal("0.01")
ZERO = Decimal("0.00")
JOURNAUX = {"CA", "BQ", "AC", "VE", "OD"}
DEVISES = {"CDF", "USD"}
STATUTS_DEFINITIFS = {"validated"}
# Une balance « provisoire » inclut les écritures en attente ; les rejetées ne comptent jamais.
STATUTS_PROVISOIRES = {"validated", "pending"}
# Écriture ancienne que la migration 0003 n'a pas pu convertir : hors des états, à ressaisir.
STATUT_A_CORRIGER = "a_corriger"
DEVISE_COMPTABLE = "CDF"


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


def lignes_json(lignes: list[dict]) -> list[dict]:
    """Lignes normalisées -> nombres JSON (2 décimales), pour les réponses de l'API."""
    out = []
    for ln in lignes:
        item = {"account_number": ln["account_number"], "debit": float(ln["debit"]),
                "credit": float(ln["credit"]), "label": ln["label"]}
        if ln.get("debit_devise") is not None or ln.get("credit_devise") is not None:
            item["debit_devise"] = float(ln.get("debit_devise") or ZERO)
            item["credit_devise"] = float(ln.get("credit_devise") or ZERO)
        out.append(item)
    return out


def lignes_de(entry) -> list[dict] | None:
    """Lignes d'une écriture enregistrée (relation entry.lines), en Decimal.
    None si l'écriture n'a pas de lignes exploitables (statut « a_corriger »)."""
    lignes = []
    for ln in entry.lines or []:
        if ln.account is None:
            return None
        lignes.append({
            "account_number": ln.account.account_number, "label": ln.label or "",
            "debit": Decimal(ln.debit or 0).quantize(CENT), "credit": Decimal(ln.credit or 0).quantize(CENT),
            "debit_devise": ln.debit_devise, "credit_devise": ln.credit_devise,
        })
    if len(lignes) < 2:
        return None
    if sum((ln["debit"] for ln in lignes), ZERO) != sum((ln["credit"] for ln in lignes), ZERO):
        return None
    return lignes


def to_taux(value) -> Decimal:
    """Taux de change > 0, 6 décimales au plus."""
    try:
        t = Decimal(repr(value) if isinstance(value, float) else str(value))
    except (InvalidOperation, ValueError):
        raise EcritureInvalide(f"Taux invalide : {value!r}")
    if not t.is_finite() or t <= 0:
        raise EcritureInvalide("Le taux de change doit être strictement positif")
    return t.quantize(Decimal("0.000001"), rounding=ROUND_HALF_UP)


def convertir_en_cdf(lignes: list[dict], taux: Decimal) -> list[dict]:
    """Lignes saisies en devise -> lignes en CDF, montants devise conservés.
    Reste équilibrée : l'écart d'arrondi va sur la plus grande ligne du côté le plus faible."""
    out = []
    for ln in lignes:
        out.append({**ln, "debit_devise": ln["debit"], "credit_devise": ln["credit"],
                    "debit": (ln["debit"] * taux).quantize(CENT, rounding=ROUND_HALF_UP),
                    "credit": (ln["credit"] * taux).quantize(CENT, rounding=ROUND_HALF_UP)})
    ecart = sum((ln["debit"] for ln in out), ZERO) - sum((ln["credit"] for ln in out), ZERO)
    if ecart:
        cote = "credit" if ecart > 0 else "debit"
        cible = max((ln for ln in out if ln[cote] > 0), key=lambda ln: ln[cote])
        cible[cote] += abs(ecart)
    return out


def controler_ecriture(raw_lines, comptes_actifs: dict) -> list[dict]:
    """Normalise, équilibre et vérifie les comptes. Renvoie les lignes normalisées."""
    lignes = normaliser_lignes(raw_lines)
    verifier_comptes(lignes, comptes_actifs)
    return lignes
