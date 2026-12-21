"""Charge le plan de comptes SYSCOHADA révisé dans les organisations existantes.

    cd Backend
    python -m scripts.charger_plan_comptable            # simulation : affiche ce qui serait ajouté
    python -m scripts.charger_plan_comptable --appliquer

Idempotent : seuls les comptes manquants sont ajoutés ; un compte existant (même
désactivé ou renommé par l'organisation) n'est jamais modifié.
"""
import argparse

from database import Organization, SessionLocal
from services.plan_comptable import charger_plan_organisation


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--appliquer", action="store_true", help="écrire en base (sinon simulation)")
    args = parser.parse_args(argv)
    with SessionLocal() as db:
        total = 0
        for org in db.query(Organization).order_by(Organization.created_at).all():
            n = charger_plan_organisation(db, org.id)
            total += n
            print(f"{org.id}  {org.name[:40]:40}  +{n} compte(s)")
        if args.appliquer:
            db.commit()
            print(f"Terminé : {total} compte(s) ajouté(s).")
        else:
            db.rollback()
            print(f"Simulation : {total} compte(s) seraient ajoutés. Relancer avec --appliquer.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
