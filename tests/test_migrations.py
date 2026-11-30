"""Migrations : conformes au schéma déclaré, et réversibles."""

from pathlib import Path

import pytest
from alembic import command
from alembic.autogenerate import compare_metadata
from alembic.config import Config
from alembic.migration import MigrationContext
from sqlalchemy import CheckConstraint, Connection, inspect, text
from sqlalchemy.exc import DBAPIError

from wsb import schema

pytestmark = pytest.mark.db

ALEMBIC_INI = Path(__file__).resolve().parents[1] / "alembic.ini"


def _config(conn: Connection) -> Config:
    cfg = Config(str(ALEMBIC_INI))
    cfg.attributes["connection"] = conn
    return cfg


def test_base_conforme_au_schema(conn: Connection) -> None:
    command.upgrade(_config(conn), "head")
    diff = compare_metadata(MigrationContext.configure(conn), schema.metadata)
    assert diff == []


def test_contraintes_check_conformes(conn: Connection) -> None:
    # compare_metadata ignore les CHECK : on compare leurs noms.
    command.upgrade(_config(conn), "head")
    en_base = {
        (t, c["name"])
        for t in schema.metadata.tables
        for c in inspect(conn).get_check_constraints(t)
    }
    declarees = {
        (t.name, c.name)
        for t in schema.metadata.tables.values()
        for c in t.constraints
        if isinstance(c, CheckConstraint)
    }
    assert en_base == declarees


def test_downgrade_puis_upgrade(conn: Connection) -> None:
    # Dans la transaction annulée de `conn` : le DDL PostgreSQL est transactionnel.
    cfg = _config(conn)
    command.upgrade(cfg, "head")
    command.downgrade(cfg, "base")
    assert set(inspect(conn).get_table_names()) & set(schema.metadata.tables) == set()
    command.upgrade(cfg, "head")
    assert set(schema.metadata.tables) <= set(inspect(conn).get_table_names())


def test_downgrade_refuse_si_archive_non_vide(conn: Connection) -> None:
    cfg = _config(conn)
    command.upgrade(cfg, "head")
    conn.execute(
        text(
            "INSERT INTO raw_payloads (sha256, hash_version, source, fetched_at, url, "
            "http_status, body_bytes, body_sha256, blob_path) VALUES (repeat('b', 64), 1, "
            "'station:x', '2026-11-04T00:00:00Z', '/', 200, 0, repeat('c', 64), 'station/x/b')"
        )
    )
    with pytest.raises(DBAPIError, match="downgrade refusé"), conn.begin_nested():
        command.downgrade(cfg, "0001")


def test_downgrade_0011_refuse_si_journal_non_vide(conn: Connection) -> None:
    cfg = _config(conn)
    command.upgrade(cfg, "head")
    conn.execute(
        text(
            "INSERT INTO raw_payloads (sha256, hash_version, source, fetched_at, url, "
            "http_status, body_bytes, body_sha256, blob_path) VALUES (repeat('d', 64), 1, "
            "'a/b', '2026-11-04T00:00:00Z', '/', 200, 0, repeat('c', 64), 'a/b/d')"
        )
    )
    conn.execute(
        text(
            "INSERT INTO payload_normalisations (payload_id, version_normaliseur, resultat, "
            "nb_runs, nb_previsions, motif) SELECT id, 'v', 'echec', 0, 0, 'x' FROM raw_payloads"
        )
    )
    with pytest.raises(DBAPIError, match="downgrade refusé"), conn.begin_nested():
        command.downgrade(cfg, "0010")


def test_wsb_lecture_ne_lit_que_le_schema_grafana(conn: Connection) -> None:
    # Rôle de test dans la transaction annulée : CREATE ROLE est transactionnel.
    command.upgrade(_config(conn), "head")
    conn.execute(text("CREATE ROLE wsb_test_grafana NOLOGIN IN ROLE wsb_lecture"))
    # Vue ajoutée après la migration : lisible grâce aux privilèges par défaut.
    conn.execute(text("CREATE VIEW grafana.vue_future AS SELECT 1 AS x"))
    conn.execute(text("SET LOCAL ROLE wsb_test_grafana"))
    for vue in ("observations", "previsions", "metriques", "vue_future"):
        conn.execute(text(f"SELECT * FROM grafana.{vue} LIMIT 1"))
        for droit in ("INSERT", "UPDATE", "DELETE", "TRUNCATE"):
            assert not conn.execute(
                text("SELECT has_table_privilege(:t, :d)"), {"t": f"grafana.{vue}", "d": droit}
            ).scalar()
    for interdit in (
        "SELECT 1 FROM public.observations LIMIT 1",
        "SELECT 1 FROM public.raw_payloads LIMIT 1",
        "CREATE VIEW grafana.x AS SELECT 1",
    ):
        conn.execute(text("SAVEPOINT s"))
        with pytest.raises(DBAPIError, match="permission denied"):
            conn.execute(text(interdit))
        conn.execute(text("ROLLBACK TO SAVEPOINT s"))
