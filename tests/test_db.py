"""Vérifie la connexion PostgreSQL et que la session est en UTC."""

import os

import pytest
from sqlalchemy import create_engine, text


@pytest.mark.db
def test_postgres_reachable_and_utc() -> None:
    url = os.environ.get("DATABASE_URL")
    if not url:
        if os.environ.get("CI"):
            pytest.fail("DATABASE_URL absent en CI : le service Postgres n'est pas testé")
        pytest.skip("DATABASE_URL absent")

    engine = create_engine(url)
    try:
        with engine.connect() as conn:
            assert conn.execute(text("SELECT 1")).scalar_one() == 1
            tz = conn.execute(text("SHOW TIME ZONE")).scalar_one()
            assert tz in {"UTC", "Etc/UTC"}
    finally:
        engine.dispose()
