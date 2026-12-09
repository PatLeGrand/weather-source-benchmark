"""Garde-fous de la connexion de test (#241) : un blocage échoue vite au lieu de figer la CI."""

import pytest
from conftest import DELAI_REQUETE
from sqlalchemy import Connection, text
from sqlalchemy.exc import OperationalError

pytestmark = pytest.mark.db

QUERY_CANCELED = "57014"  # SQLSTATE, indépendant de la langue du serveur


def test_delais_actifs(conn: Connection) -> None:
    for parametre in ("statement_timeout", "lock_timeout"):
        actif = conn.execute(text(f"SELECT current_setting('{parametre}')::interval")).scalar()
        attendu = conn.execute(text("SELECT CAST(:d AS interval)"), {"d": DELAI_REQUETE}).scalar()
        assert actif == attendu


def test_requete_trop_longue_annulee(conn: Connection) -> None:
    conn.execute(text("SET LOCAL statement_timeout = '100ms'"))
    with pytest.raises(OperationalError) as erreur, conn.begin_nested():
        conn.execute(text("SELECT pg_sleep(5)"))
    assert getattr(erreur.value.orig, "sqlstate", None) == QUERY_CANCELED
