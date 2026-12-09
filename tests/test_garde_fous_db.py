"""Garde-fous de la connexion de test (#241) : un blocage échoue vite au lieu de figer la CI."""

import pytest
from conftest import DELAI_REQUETE
from sqlalchemy import Connection, text
from sqlalchemy.exc import OperationalError

pytestmark = pytest.mark.db


def test_delais_actifs(conn: Connection) -> None:
    for parametre in ("statement_timeout", "lock_timeout"):
        assert conn.execute(text(f"SHOW {parametre}")).scalar_one() == DELAI_REQUETE


def test_requete_trop_longue_annulee(conn: Connection) -> None:
    conn.execute(text("SET LOCAL statement_timeout = '100ms'"))
    with pytest.raises(OperationalError, match="statement timeout"), conn.begin_nested():
        conn.execute(text("SELECT pg_sleep(5)"))
