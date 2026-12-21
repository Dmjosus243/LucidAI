"""Migration réversible : lignes d'écriture vers le format unique.

Ancien format (branche feature/audit-ai-2026) :
    {"account": "530", "debit": 100, "credit": None, "amount": 100, "label": "..."}
    {"label": "...", "amount": 100, "tax_rate": 16}          (OCR, sans compte)
Nouveau format :
    {"account_number": "571", "debit": 100.0, "credit": 0.0, "label": "..."}

Utilisation (TOUJOURS d'abord sur une copie de la base) :
    cd Backend
    python -m scripts.migrer_lignes_ecritures              # simulation, rien n'est écrit
    python -m scripts.migrer_lignes_ecritures --appliquer  # sauvegarde puis conversion
    python -m scripts.migrer_lignes_ecritures --annuler    # restaure la sauvegarde

- Avant toute modification, les lignes et le statut d'origine sont copiés dans la
  table journal_entries_sauvegarde_lot1 ; --annuler les restaure puis supprime la table.
- Les numéros de compte ne sont PAS changés automatiquement (530 -> 571, etc.) :
  une écriture sur un compte absent du plan reste hors des états et est listée
  pour correction humaine.
- Une écriture inconvertible (sans compte, déséquilibrée) garde ses lignes
  d'origine ; elle est listée et reste exclue des états financiers.
"""
import argparse

from sqlalchemy import JSON, Column, DateTime, MetaData, String, Table, Uuid, inspect

from database import JournalEntry, SessionLocal, engine, utcnow
from engine.ecritures import EcritureInvalide, lignes_pour_stockage, normaliser_lignes

_meta = MetaData()
SAUVEGARDE = Table(
    "journal_entries_sauvegarde_lot1", _meta,
    Column("id", Uuid, primary_key=True),
    Column("lines", JSON),
    Column("status", String),
    Column("saved_at", DateTime),
)


def convertir_ligne(ligne) -> dict | None:
    if not isinstance(ligne, dict):
        return None
    numero = ligne.get("account_number") or ligne.get("account") or ligne.get("compte")
    if not numero:
        return None
    return {
        "account_number": str(numero).strip(),
        "debit": ligne.get("debit") or 0,
        "credit": ligne.get("credit") or 0,
        "label": str(ligne.get("label") or ligne.get("libelle") or ""),
    }


def convertir(lines) -> list[dict] | None:
    """Lignes converties au format unique, ou None si l'écriture est inconvertible."""
    if not isinstance(lines, list):
        return None
    converties = [convertir_ligne(ln) for ln in lines]
    if any(c is None for c in converties):
        return None
    try:
        return lignes_pour_stockage(normaliser_lignes(converties))
    except EcritureInvalide:
        return None


def appliquer(db, ecrire: bool) -> dict:
    rapport = {"converties": 0, "deja_au_format": 0, "inconvertibles": []}
    if ecrire:
        _meta.create_all(bind=db.get_bind(), tables=[SAUVEGARDE])
        sauvegardees = {r[0] for r in db.execute(SAUVEGARDE.select().with_only_columns(SAUVEGARDE.c.id))}
    for e in db.query(JournalEntry).order_by(JournalEntry.created_at).all():
        nouvelles = convertir(e.lines)
        if nouvelles is None:
            rapport["inconvertibles"].append({"entry_ref": e.entry_ref, "status": e.status})
            continue
        if nouvelles == e.lines:
            rapport["deja_au_format"] += 1
            continue
        rapport["converties"] += 1
        if ecrire:
            if e.id not in sauvegardees:
                db.execute(SAUVEGARDE.insert().values(id=e.id, lines=e.lines, status=e.status, saved_at=utcnow()))
            e.lines = nouvelles
    if ecrire:
        db.commit()
    else:
        db.rollback()
    return rapport


def annuler(db) -> int:
    if not inspect(db.get_bind()).has_table(SAUVEGARDE.name):
        return 0
    n = 0
    for row in db.execute(SAUVEGARDE.select()).all():
        e = db.get(JournalEntry, row.id)
        if e is not None:
            e.lines = row.lines
            e.status = row.status
            n += 1
    db.commit()
    SAUVEGARDE.drop(bind=db.get_bind())
    return n


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    g = parser.add_mutually_exclusive_group()
    g.add_argument("--appliquer", action="store_true", help="sauvegarder puis convertir")
    g.add_argument("--annuler", action="store_true", help="restaurer la sauvegarde")
    args = parser.parse_args(argv)
    print(f"Base : {engine.url.render_as_string(hide_password=True)}")
    with SessionLocal() as db:
        if args.annuler:
            print(f"{annuler(db)} écriture(s) restaurée(s).")
            return 0
        r = appliquer(db, ecrire=args.appliquer)
    mode = "Appliqué" if args.appliquer else "Simulation"
    print(f"{mode} : {r['converties']} convertie(s), {r['deja_au_format']} déjà au format, "
          f"{len(r['inconvertibles'])} inconvertible(s).")
    for i in r["inconvertibles"]:
        print(f"  À corriger à la main : {i['entry_ref']} (statut {i['status']})")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
