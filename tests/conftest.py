"""Fixtures partagées : connexion PostgreSQL et configuration de test."""

import hashlib
import os
import shutil
from collections.abc import Iterator
from pathlib import Path
from uuid import uuid4

import pytest
from alembic import command
from alembic.config import Config
from fastapi.testclient import TestClient
from sqlalchemy import Connection, Engine, text
from sqlalchemy.engine import make_url

from wsb.db import create_engine_utc
from wsb.ingestion import creer_app
from wsb.registry import CONFIG_DIR

TOKEN = "jeton-factice-pour-tests"
# Tables lues par l'appariement et les rapports (#241).
TABLES_A_ANALYSER = (
    "stations",
    "variables",
    "providers",
    "provider_models",
    "forecast_runs",
    "forecasts",
    "observations",
    "qc_events",
    "pairs",
)


def analyser(conn: Connection) -> None:
    """Statistiques à jour pour un gros jeu de test non commité (#241).

    Sans elles, le planificateur peut croire les tables vides et choisir des boucles imbriquées
    sur des milliers de lignes : l'appariement tournait alors plusieurs minutes. ANALYZE voit
    les lignes de sa propre transaction. `pg_statistic` est annulé avec le test ; `reltuples`
    et `relpages` de `pg_class` restent (mise à jour non transactionnelle), sans gêne puisque
    le planificateur se fie aussi à la taille réelle des tables.
    """
    conn.execute(text(f"ANALYZE {', '.join(TABLES_A_ANALYSER)}"))


# Délai maximal d'une requête ou d'une attente de verrou dans la connexion de test (#241).
DELAI_REQUETE = "30s"
HASH = hashlib.sha256(TOKEN.encode()).hexdigest()

ZONES_YAML = """\
version: 1
zones:
  zone-test:
    nom: Zone de test
    type: ville
"""

STATION_YAML = """\
version: 1
id: sta-test
nom: Station de test
zone: zone-test
marque: VEVOR
modele: YT60234
emplacement: {lat: 45.50171, lon: -73.56732, altitude_m: 30.0}
classe_omm: 4
mise_en_service: 2026-10-21
fuseau_console: America/Toronto
serveur_ntp: pool.ntp.org
capteurs:
  temperature_2m: {precision: 1.0, hauteur_m: 1.5, abri: non_ventile}
  precipitation_1h: {hauteur_m: 1.5, abri: aucun, note: auget non chauffé}
"""


@pytest.fixture
def config_dir(tmp_path: Path) -> Path:
    """Copie de la config réelle (variables, fournisseurs) + une zone et une station."""
    d = tmp_path / "config"
    d.mkdir()
    for nom in ("variables.yaml", "providers.yaml"):
        shutil.copy(CONFIG_DIR / nom, d / nom)
    (d / "zones.yaml").write_text(ZONES_YAML, encoding="utf-8")
    (d / "stations").mkdir()
    (d / "stations" / "sta-test.yaml").write_text(STATION_YAML, encoding="utf-8")
    return d


@pytest.fixture
def pg_url() -> str:
    url = os.environ.get("DATABASE_URL")
    if not url:
        if os.environ.get("CI"):
            pytest.fail("DATABASE_URL absent en CI : le service Postgres n'est pas testé")
        pytest.skip("DATABASE_URL absent")
    return url


@pytest.fixture
def conn(pg_url: str) -> Iterator[Connection]:
    """Connexion dans une transaction annulée à la fin : la base n'est jamais modifiée."""
    engine = create_engine_utc(pg_url)
    with engine.connect() as c:
        tx = c.begin()
        # Une requête ou un verrou bloqué échoue vite et clairement au lieu de figer la CI
        # jusqu'à son délai global (#241).
        c.execute(text(f"SET LOCAL statement_timeout = '{DELAI_REQUETE}'"))
        c.execute(text(f"SET LOCAL lock_timeout = '{DELAI_REQUETE}'"))
        try:
            yield c
        finally:
            tx.rollback()
    engine.dispose()


@pytest.fixture
def pg_client(pg_url: str, tmp_path: Path) -> Iterator[tuple[TestClient, Engine, str]]:
    # Base jetable dédiée : les vrais commits HTTP ne polluent pas les autres tests.
    name = f"wsb_ingestion_{uuid4().hex}"
    admin = create_engine_utc(pg_url, isolation_level="AUTOCOMMIT")
    with admin.connect() as conn:
        conn.execute(text(f'CREATE DATABASE "{name}"'))
    engine = create_engine_utc(
        make_url(pg_url).set(database=name).render_as_string(hide_password=False)
    )
    try:
        cfg = Config(str(Path(__file__).resolve().parents[1] / "alembic.ini"))
        with engine.begin() as conn:
            cfg.attributes["connection"] = conn
            command.upgrade(cfg, "head")
        station = f"test-{uuid4().hex}"
        with TestClient(creer_app(engine=engine, jetons={station: [HASH]}, racine=tmp_path)) as c:
            yield c, engine, station
    finally:
        engine.dispose()
        with admin.connect() as conn:
            conn.execute(text(f'DROP DATABASE "{name}"'))
        admin.dispose()
