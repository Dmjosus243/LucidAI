"""Propositions d'écritures à partir du brouillard de caisse (SYSCOHADA révisé).

Chaque opération de caisse {date, description, amount, direction, currency} devient
une ou deux PROPOSITIONS d'écriture (statut « pending ») qu'un humain valide.

  - Caisse suivie par devise : 5711 (CDF), 5712 (USD). Banque : 521. Virements de fonds caisse <-> banque : 585, en deux
    écritures liées par une même transfer_ref (journal CA puis journal BQ).
  - Reconnaissance par mots ENTIERS (après suppression des accents) : « ca » n'est
    plus trouvé dans « location ».
  - Une opération non reconnue est « à classer » : aucune écriture n'est proposée,
    jamais de compte par défaut (60 / 70).
  - La confiance est calculée (part du libellé expliquée par la règle reconnue),
    jamais fixe. La mémoire par organisation et le LLM arrivent au Lot 3.

Les choix de comptes discutables sont signalés dans QUESTIONS_EXPERT.
"""
from __future__ import annotations

import re
import unicodedata
import uuid
from dataclasses import dataclass
from datetime import datetime, timezone
from decimal import Decimal

from engine.ecritures import ZERO, EcritureInvalide, lignes_json, to_decimal

CAISSE = "571"  # compte collectif ; les écritures utilisent le sous-compte de la devise
CAISSE_PAR_DEVISE = {"CDF": "5711", "USD": "5712"}
BANQUE = "521"
VIREMENT = "585"

# Mots vides ignorés dans le calcul de la confiance
_MOTS_VIDES = {"de", "du", "des", "la", "le", "les", "l", "d", "a", "au", "aux", "en", "pour", "et",
               "sur", "par", "un", "une", "n", "no", "num"}


def normaliser_libelle(texte: str) -> str:
    t = unicodedata.normalize("NFKD", str(texte or "")).encode("ascii", "ignore").decode("ascii").lower()
    t = re.sub(r"[^a-z0-9]+", " ", t)
    return re.sub(r"\s+", " ", t).strip()


def _mots(texte: str) -> list[str]:
    return [m for m in normaliser_libelle(texte).split() if m not in _MOTS_VIDES and not m.isdigit()]


@dataclass(frozen=True)
class Regle:
    categorie: str
    libelle: str
    # Chaque motif est un groupe de mots qui doivent TOUS être présents (mots entiers)
    motifs: tuple[tuple[str, ...], ...]
    compte: str | None          # contrepartie de la caisse (None pour les virements)
    sens: str | None = None     # "in" / "out" : la règle ne s'applique qu'à ce sens
    virement: str | None = None  # "vers_banque" / "depuis_banque"


# Ordre important : les règles les plus précises d'abord.
REGLES: tuple[Regle, ...] = (
    Regle("virement", "Versement d'espèces en banque",
          (("versement", "banque"), ("depot", "banque"), ("versement", "bancaire"), ("depot", "bancaire"),
           ("versement", "especes", "compte")), None, "out", "vers_banque"),
    Regle("virement", "Retrait bancaire pour la caisse",
          (("retrait", "banque"), ("retrait", "bancaire"), ("alimenter", "caisse"),
           ("approvisionnement", "caisse"), ("alimentation", "caisse")), None, "in", "depuis_banque"),
    Regle("fournisseur", "Règlement fournisseur", (("fournisseur",), ("fournisseurs",)), "401", "out"),
    Regle("client", "Règlement client", (("client",), ("clients",)), "411", "in"),
    Regle("tva", "Paiement de la TVA", (("tva",),), "444", "out"),
    Regle("ipr", "Paiement de l'IPR retenu", (("ipr",),), "447", "out"),
    Regle("cnss", "Cotisations CNSS", (("cnss",),), "431", "out"),
    Regle("avance_personnel", "Avance au personnel",
          (("avance", "salaire"), ("avance", "personnel"), ("acompte", "salaire")), "421", "out"),
    Regle("salaires", "Salaires", (("salaire",), ("salaires",), ("paie",), ("remuneration",)), "661", "out"),
    Regle("emprunt", "Remboursement d'emprunt",
          (("remboursement", "pret"), ("remboursement", "emprunt"), ("echeance", "pret"),
           ("echeance", "emprunt")), "162", "out"),
    Regle("emprunt_recu", "Emprunt reçu", (("pret",), ("emprunt",)), "162", "in"),
    Regle("interets", "Intérêts", (("interets",), ("interet",)), "671", "out"),
    Regle("apport", "Apport en compte courant d'associé",
          (("apport",), ("apports",)), "462", "in"),
    Regle("loyer", "Locations, charges locatives",
          (("loyer",), ("loyers",), ("location",), ("bail",)), "622", "out"),
    Regle("energie", "Carburant, eau, électricité (autres achats)",
          (("carburant",), ("essence",), ("gasoil",), ("gazoil",), ("mazout",), ("electricite",), ("snel",),
           ("regideso",), ("eau",)), "605", "out"),
    Regle("fournitures", "Fournitures non stockées (autres achats)",
          (("fournitures",), ("fourniture",)), "605", "out"),
    Regle("telecom", "Frais de télécommunications",
          (("telephone",), ("internet",), ("credit", "communication"), ("unites",), ("airtime",)), "628", "out"),
    Regle("entretien", "Entretien et réparations",
          (("entretien",), ("reparation",), ("reparations",), ("maintenance",)), "624", "out"),
    Regle("assurance", "Primes d'assurance", (("assurance",),), "625", "out"),
    Regle("frais_bancaires", "Frais bancaires", (("frais", "bancaires"), ("agios",), ("commission", "bancaire")),
          "631", "out"),
    Regle("transport", "Frais de transport", (("transport",), ("taxi",), ("frais", "route")), "618", "out"),
    Regle("achat_marchandises", "Achats de marchandises",
          (("achat", "marchandises"), ("achats", "marchandises"), ("marchandises",)), "601", "out"),
    Regle("vente", "Ventes de marchandises",
          (("vente",), ("ventes",), ("recette",), ("recettes",)), "701", "in"),
    Regle("prestation", "Services vendus", (("prestation",), ("prestations",)), "706", "in"),
)

QUESTIONS_EXPERT = [
    "Apport du gérant : compte courant d'associé 462 (choisi) ou capital 101 / compte de l'exploitant 104 "
    "selon la forme juridique et la décision d'apport ?",
    "Salaires payés en caisse : 661 directement (choisi) ou 422 si la paie est comptabilisée au préalable ?",
    "Fournitures de bureau : 605 (non stockées, choisi) ou 604 (stockées) ?",
    "Remboursement de prêt : 162 (établissement de crédit, choisi) ou 168 / 462 selon le prêteur ? "
    "La part d'intérêts (671) doit être séparée du capital.",
    "Paiement de TVA à la DGI : 444 (choisi) ou sous-compte 4441 « TVA due » ?",
    "Caisse en devises : sous-comptes 5711 (CDF) / 5712 (USD) retenus au lieu de 571 unique "
    "(écart avec le tableau de recette, qui attend 571) : à confirmer.",
    "IPR : 447 « impôts retenus à la source » (choisi) ; INPP et ONEM : quels comptes (431, 433, 64x) ?",
]


def _ref(prefixe: str = "PRED") -> str:
    return f"{prefixe}-{datetime.now(timezone.utc).strftime('%Y%m%d')}-{uuid.uuid4().hex[:8].upper()}"


def _contient(mots: set[str], motif: tuple[str, ...]) -> bool:
    return all(m in mots for m in motif)


def classify(description: str, direction: str | None = None) -> tuple[Regle | None, float]:
    """(règle reconnue ou None, confiance calculée entre 0 et 1)."""
    mots_liste = _mots(description)
    mots = set(mots_liste)
    if not mots:
        return None, 0.0
    for regle in REGLES:
        if regle.sens and direction and regle.sens != direction:
            continue
        motif = next((m for m in regle.motifs if _contient(mots, m)), None)
        if motif is None:
            continue
        # Confiance : part des mots du libellé couverts par la règle (tous motifs confondus)
        vocab = {m for mm in regle.motifs for m in mm}
        couverture = len(mots & vocab) / len(mots)
        confiance = round(min(0.95, 0.55 + 0.4 * couverture), 2)
        return regle, confiance
    return None, 0.0


def _ligne(compte: str, debit: Decimal, credit: Decimal, label: str) -> dict:
    return {"account_number": compte, "debit": debit, "credit": credit, "label": label}


def predict_op(op: dict) -> dict | None:
    """Propose les écritures d'une opération de caisse.

    Renvoie None si le montant est invalide ou nul, sinon :
      {"statut": "propose" | "a_classer", "categorie", "confiance", "description",
       "date", "currency", "ecritures": [ {journal_code, transfer_ref, lines, ...} ]}
    """
    description = str(op.get("description") or "").strip()
    direction = op.get("direction", "in")
    if direction not in ("in", "out"):
        return None
    try:
        montant = to_decimal(op.get("amount"))
    except EcritureInvalide:
        return None
    if montant <= ZERO:
        return None
    date = op.get("date") or datetime.now(timezone.utc).strftime("%Y-%m-%d")
    devise = (op.get("currency") or "CDF").upper()

    regle, confiance = classify(description, direction)
    caisse = CAISSE_PAR_DEVISE.get(devise, CAISSE)
    base = {"date": date, "currency": devise, "description": description, "amount": float(montant),
            "direction": direction}
    if regle is None:
        return {**base, "statut": "a_classer", "categorie": "a_classer", "confiance": 0.0,
                "libelle_regle": "Opération à classer", "ecritures": []}

    label = description or regle.libelle
    if regle.virement:
        ref = _ref("VIR")
        if regle.virement == "vers_banque":
            ecritures = [
                {"journal_code": "CA", "lines": [_ligne(VIREMENT, montant, ZERO, label),
                                                 _ligne(caisse, ZERO, montant, label)]},
                {"journal_code": "BQ", "lines": [_ligne(BANQUE, montant, ZERO, label),
                                                 _ligne(VIREMENT, ZERO, montant, label)]},
            ]
        else:
            ecritures = [
                {"journal_code": "BQ", "lines": [_ligne(VIREMENT, montant, ZERO, label),
                                                 _ligne(BANQUE, ZERO, montant, label)]},
                {"journal_code": "CA", "lines": [_ligne(caisse, montant, ZERO, label),
                                                 _ligne(VIREMENT, ZERO, montant, label)]},
            ]
        for e in ecritures:
            e["transfer_ref"] = ref
    else:
        if direction == "in":
            lignes = [_ligne(caisse, montant, ZERO, label), _ligne(regle.compte, ZERO, montant, label)]
        else:
            lignes = [_ligne(regle.compte, montant, ZERO, label), _ligne(caisse, ZERO, montant, label)]
        ecritures = [{"journal_code": "CA", "transfer_ref": None, "lines": lignes}]

    for e in ecritures:
        e["entry_ref"] = _ref()
        e["lines"] = lignes_json(e["lines"])
    return {**base, "statut": "propose", "categorie": regle.categorie, "confiance": confiance,
            "libelle_regle": regle.libelle, "ecritures": ecritures}


def predict_cash_book(operations: list[dict]) -> list[dict]:
    return [p for p in (predict_op(op) for op in operations) if p]
