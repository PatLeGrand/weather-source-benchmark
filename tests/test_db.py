"""Connexion PostgreSQL : toute session ouverte par le projet est en UTC."""

import os
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta, timezone

import pytest
from sqlalchemy import Engine, create_engine, text

from wsb.db import create_engine_utc

pytestmark = pytest.mark.db

# Fuseau hostile : si la fabrique ne forçait pas l'UTC, la session le prendrait.
AUTRE_FUSEAU = "America/Toronto"


@pytest.fixture
def url(monkeypatch: pytest.MonkeyPatch) -> str:
    url = os.environ.get("DATABASE_URL")
    if not url:
        if os.environ.get("CI"):
            pytest.fail("DATABASE_URL absent en CI : le service Postgres n'est pas testé")
        pytest.skip("DATABASE_URL absent")
    monkeypatch.setenv("PGTZ", AUTRE_FUSEAU)
    return url


@pytest.fixture
def engine(url: str) -> Iterator[Engine]:
    engine = create_engine_utc(url)
    yield engine
    engine.dispose()


def _fuseau(engine: Engine) -> str:
    with engine.connect() as conn:
        return str(conn.execute(text("SHOW TIME ZONE")).scalar_one())


def test_temoin_sans_fabrique_la_session_suit_pgtz(url: str) -> None:
    # Garantit que le test suivant n'est pas vert par accident.
    brut = create_engine(url)
    try:
        assert _fuseau(brut) == AUTRE_FUSEAU
    finally:
        brut.dispose()


def test_session_en_utc_malgre_pgtz(engine: Engine) -> None:
    assert _fuseau(engine) == "UTC"


def test_utc_survit_au_rollback_du_pool(engine: Engine) -> None:
    with engine.connect() as conn:
        conn.execute(text("SELECT 1"))
        conn.rollback()
    assert _fuseau(engine) == "UTC"


def test_utc_apres_reconnexion(url: str) -> None:
    engine = create_engine_utc(url, pool_pre_ping=True)
    try:
        assert _fuseau(engine) == "UTC"
        engine.dispose()
        assert _fuseau(engine) == "UTC"
    finally:
        engine.dispose()


def test_aller_retour_timestamptz(engine: Engine) -> None:
    instant = datetime(2026, 1, 15, 12, 0, tzinfo=UTC)
    plus5 = instant.astimezone(timezone(timedelta(hours=5)))
    with engine.connect() as conn:
        lu = conn.execute(text("SELECT CAST(:t AS timestamptz)"), {"t": plus5}).scalar_one()
        litteral = conn.execute(text("SELECT CAST('2026-01-15 12:00' AS timestamptz)")).scalar_one()
    assert lu == instant
    assert lu.utcoffset() == timedelta(0)
    # Un littéral sans fuseau est interprété en UTC, pas dans le fuseau du client.
    assert litteral == instant
