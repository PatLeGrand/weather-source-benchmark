"""Accès à PostgreSQL : toute connexion du projet passe par `create_engine_utc`."""

import os
from typing import Any

from sqlalchemy import Engine, create_engine, event


def database_url() -> str:
    url = os.environ.get("DATABASE_URL")
    if not url:
        raise RuntimeError(
            "Variable d'environnement DATABASE_URL absente : "
            "copier .env.example et l'exporter (ex. postgresql+psycopg://<utilisateur>:<mot_de_passe>@hote:5432/base)."
        )
    return url


def create_engine_utc(url: str | None = None, **kwargs: Any) -> Engine:
    """Engine dont chaque session est en UTC, quels que soient PGTZ, le rôle ou la base."""
    engine = create_engine(url or database_url(), **kwargs)

    # Engine synchrone psycopg ; un engine async devra écouter engine.sync_engine.
    @event.listens_for(engine, "connect")
    def _session_utc(dbapi_connection: Any, _record: Any) -> None:
        # SET hors transaction : sinon le rollback du pool au retour de connexion l'annulerait.
        autocommit = dbapi_connection.autocommit
        dbapi_connection.autocommit = True
        with dbapi_connection.cursor() as cursor:
            cursor.execute("SET TIME ZONE 'UTC'")
        dbapi_connection.autocommit = autocommit

    return engine
