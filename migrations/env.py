"""Environnement Alembic : l'URL de la base est lue dans DATABASE_URL."""

from logging.config import fileConfig

from alembic import context
from sqlalchemy import pool

from wsb.db import create_engine_utc, database_url

config = context.config

if config.config_file_name is not None:
    fileConfig(config.config_file_name)

# Sera branchée sur les métadonnées du modèle SQLAlchemy quand il existera.
target_metadata = None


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
    engine = create_engine_utc(poolclass=pool.NullPool)
    with engine.connect() as connection:
        context.configure(connection=connection, target_metadata=target_metadata)
        with context.begin_transaction():
            context.run_migrations()


if context.is_offline_mode():
    run_migrations_offline()
else:
    run_migrations_online()
