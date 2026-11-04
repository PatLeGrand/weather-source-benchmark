"""Migrations : conformes au schéma déclaré, et réversibles."""

from pathlib import Path

import pytest
from alembic import command
from alembic.autogenerate import compare_metadata
from alembic.config import Config
from alembic.migration import MigrationContext
from sqlalchemy import CheckConstraint, Connection, inspect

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
