"""Environnement Alembic : l'URL de la base est lue dans DATABASE_URL."""

from logging.config import fileConfig

from alembic import context
from sqlalchemy import pool

from wsb.db import create_engine_utc, database_url
from wsb.schema import metadata

config = context.config

# Appel programmatique (tests, connexion injectée) : la journalisation reste à l'appelant.
# Sinon, ne jamais couper les loggers existants (défaut de fileConfig).
if config.config_file_name is not None and "connection" not in config.attributes:
    fileConfig(config.config_file_name, disable_existing_loggers=False)

# Référence pour `alembic revision --autogenerate` et tests/test_migrations.py.
target_metadata = metadata


def run_migrations_offline() -> None:
    context.configure(
        url=database_url(),
        target_metadata=target_metadata,
        literal_binds=True,
        dialect_opts={"paramstyle": "named"},
    )
    with context.begin_transaction():
        context.run_migrations()


def run_migrations_online() -> None:
    # Connexion fournie par l'appelant (tests) : il garde la main sur la transaction.
    connection = config.attributes.get("connection")
    if connection is not None:
        context.configure(connection=connection, target_metadata=target_metadata)
        with context.begin_transaction():
            context.run_migrations()
        return

    engine = create_engine_utc(poolclass=pool.NullPool)
    with engine.connect() as connection:
        context.configure(connection=connection, target_metadata=target_metadata)
        with context.begin_transaction():
            context.run_migrations()


if context.is_offline_mode():
    run_migrations_offline()
else:
    run_migrations_online()
