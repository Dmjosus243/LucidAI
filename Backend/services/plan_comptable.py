"""Plan de comptes SYSCOHADA révisé : référentiel versionné et chargement par organisation.

Le référentiel est le fichier referentiels/syscohada_revise.csv (versionné avec le code).
Chaque organisation reçoit sa propre copie dans chart_of_accounts : elle peut ensuite
désactiver un compte ou créer des sous-comptes sans toucher au référentiel.
"""
import csv
import uuid
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path

from sqlalchemy.orm import Session

from database import ChartOfAccount

REFERENTIEL = Path(__file__).resolve().parents[1] / "referentiels" / "syscohada_revise.csv"
NATURES = {"actif", "passif", "charge", "produit", "hors_bilan", "analytique"}


@dataclass(frozen=True)
class CompteReference:
    numero: str
    intitule: str
    classe: str
    nature: str
    a_verifier: bool


@lru_cache(maxsize=1)
def charger_referentiel() -> tuple[CompteReference, ...]:
    """Lit le référentiel. Lève ValueError si le fichier est incohérent."""
    with REFERENTIEL.open(encoding="utf-8", newline="") as f:
        lignes = [ligne for ligne in f if not ligne.startswith("#")]
    comptes = []
    vus = set()
    for row in csv.DictReader(lignes, delimiter=";"):
        numero = row["numero"].strip()
        if not numero.isdigit() or numero[0] != row["classe"].strip():
            raise ValueError(f"Référentiel : numéro ou classe invalide ({numero})")
        if row["nature"] not in NATURES:
            raise ValueError(f"Référentiel : nature inconnue pour {numero}")
        if numero in vus:
            raise ValueError(f"Référentiel : compte en double ({numero})")
        vus.add(numero)
        comptes.append(CompteReference(numero, row["intitule"].strip(), row["classe"].strip(),
                                       row["nature"], row["a_verifier"].strip() == "oui"))
    return tuple(comptes)


def charger_plan_organisation(db: Session, organization_id) -> int:
    """Ajoute à l'organisation les comptes du référentiel qui lui manquent.

    Idempotent : un compte déjà présent (même désactivé) n'est jamais modifié.
    Ne fait pas de commit : l'appelant valide la transaction. Renvoie le nombre de
    comptes ajoutés."""
    org_id = uuid.UUID(str(organization_id))
    existants = {
        n for (n,) in db.query(ChartOfAccount.account_number)
        .filter(ChartOfAccount.organization_id == org_id).all()
    }
    ajoutes = 0
    for c in charger_referentiel():
        if c.numero in existants:
            continue
        db.add(ChartOfAccount(
            id=uuid.uuid4(), organization_id=org_id, account_number=c.numero,
            account_name=c.intitule, account_type=c.nature, is_active=True,
        ))
        ajoutes += 1
    if ajoutes:
        db.flush()
    return ajoutes


def comptes_actifs(db: Session, organization_id) -> dict[str, ChartOfAccount]:
    """Comptes ACTIFS de l'organisation, indexés par numéro."""
    rows = (
        db.query(ChartOfAccount)
        .filter(ChartOfAccount.organization_id == uuid.UUID(str(organization_id)),
                ChartOfAccount.is_active.is_(True))
        .all()
    )
    return {r.account_number: r for r in rows}


def intitules(db: Session, organization_id) -> dict[str, str]:
    """Numéro -> intitulé, pour tous les comptes de l'organisation (actifs ou non)."""
    rows = (
        db.query(ChartOfAccount.account_number, ChartOfAccount.account_name)
        .filter(ChartOfAccount.organization_id == uuid.UUID(str(organization_id)))
        .all()
    )
    return dict(rows)
