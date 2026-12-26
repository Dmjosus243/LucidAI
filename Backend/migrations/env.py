"""Environnement Alembic : l'URL de la base vient de la configuration LucidAI."""
from alembic import context
from sqlalchemy import create_engine, pool

from config import config

target_metadata = None  # migrations écrites à la main (pas d'autogénération sur la prod)


def _url() -> str:
    url = context.config.attributes.get("url") or config.DATABASE_MIGRATIONS_URL or config.DATABASE_URL
    return url


def run_migrations_offline() -> None:
    context.configure(url=_url(), literal_binds=True, dialect_opts={"paramstyle": "named"},
                      render_as_batch=_url().startswith("sqlite"))
    with context.begin_transaction():
        context.run_migrations()


def run_migrations_online() -> None:
    connection = context.config.attributes.get("connection")
    if connection is not None:
        _run(connection)
        return
    engine = create_engine(_url(), poolclass=pool.NullPool)
    with engine.connect() as conn:
        _run(conn)


def _run(conn) -> None:
    context.configure(connection=conn, target_metadata=target_metadata,
                      render_as_batch=conn.dialect.name == "sqlite", transaction_per_migration=True)
    with context.begin_transaction():
        context.run_migrations()


if context.is_offline_mode():
    run_migrations_offline()
else:
    run_migrations_online()
