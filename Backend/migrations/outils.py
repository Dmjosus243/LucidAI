"""Aides communes aux migrations : créer une table ou compléter celle qui existe.

Les bases existantes ont été créées par l'ancien init_db (SQL brut, colonnes ajoutées
au fil du temps). Ces aides rendent les premières migrations idempotentes : une table
absente est créée ; une table présente reçoit seulement ses colonnes manquantes.
Aucune colonne existante n'est modifiée ou supprimée.
"""
import sqlalchemy as sa
from alembic import op


def inspecteur():
    return sa.inspect(op.get_bind())


def table_existe(nom: str) -> bool:
    return inspecteur().has_table(nom)


def colonnes(nom: str) -> set[str]:
    return {c["name"] for c in inspecteur().get_columns(nom)}


def assurer_table(nom: str, *elements) -> None:
    """Crée la table, ou ajoute les colonnes manquantes si elle existe déjà."""
    if not table_existe(nom):
        op.create_table(nom, *elements)
        return
    presentes = colonnes(nom)
    for el in elements:
        if isinstance(el, sa.Column) and el.name not in presentes:
            # Colonne ajoutée a posteriori : nullable, sans clé étrangère (comme l'ancien init_db)
            defaut = el.server_default.arg if el.server_default is not None else None
            op.add_column(nom, sa.Column(el.name, el.type, nullable=True, server_default=defaut))


def assurer_index(nom: str, table: str, cols: list[str], unique: bool = False) -> None:
    op.create_index(nom, table, cols, unique=unique, if_not_exists=True)


def dialecte() -> str:
    return op.get_bind().dialect.name
