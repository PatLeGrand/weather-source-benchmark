"""API de lecture (#18) : contrat JSON, UTC et valeurs de référence sur une base jetable."""

from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any
from uuid import uuid4

import pytest
from alembic import command
from alembic.config import Config
from fastapi.testclient import TestClient
from sqlalchemy import Connection, insert, select, text
from sqlalchemy.engine import make_url

from wsb.api.lecture import creer_app, iso_utc, sources_exclues, statut_source
from wsb.db import create_engine_utc
from wsb.referentiel import load_referentiel
from wsb.registry import load_registry
from wsb.schema import (
    forecast_runs,
    forecasts,
    job_runs,
    locations,
    provider_calls,
    provider_incidents,
    provider_models,
    providers,
    raw_payloads,
    variables,
)
from wsb.seed import seed

MAINTENANT = datetime(2026, 11, 18, 12, 0, tzinfo=UTC)
H = timedelta(hours=1)
RACINE = Path(__file__).resolve().parents[2]


# --- Fonctions pures -------------------------------------------------------------------


def test_iso_utc_convertit_et_refuse_naif() -> None:
    from zoneinfo import ZoneInfo

    montreal = datetime(2026, 11, 18, 7, 30, 15, 999, tzinfo=ZoneInfo("America/Toronto"))
    assert iso_utc(montreal) == "2026-11-18T12:30:15Z"
    assert iso_utc(None) is None
    with pytest.raises(ValueError):
        iso_utc(datetime(2026, 11, 18))  # noqa: DTZ001


@pytest.mark.parametrize(
    ("succes", "incident", "cadence", "attendu"),
    [
        (None, None, 6, "inconnu"),
        (None, MAINTENANT - H, 6, "erreur"),
        (MAINTENANT - 7 * H + timedelta(seconds=1), None, 6, "ok"),
        (MAINTENANT - 7 * H, None, 6, "retard"),  # seuil = cadence + 1 h, exclu
        (MAINTENANT - 2 * H, MAINTENANT - H, 12, "erreur"),
        (MAINTENANT - H, MAINTENANT - 2 * H, 6, "ok"),
        (MAINTENANT - 2 * H, None, 12, "ok"),  # GDPS (12 h) collecté il y a 2 h
        (MAINTENANT - 14 * H, None, 12, "retard"),  # GDPS il y a 14 h
        (MAINTENANT - 5 * H, None, 3, "retard"),  # OWM (3 h) il y a 5 h
    ],
)
def test_statut_source(
    succes: datetime | None, incident: datetime | None, cadence: int, attendu: str
) -> None:
    assert statut_source(succes, incident, MAINTENANT, cadence) == attendu


def test_cadences_du_registre() -> None:
    """Les cadences des cas de l'issue #134 sont bien celles du registre."""
    registre = load_registry()
    assert registre.source("environnement-canada/gdps").modele.cadence_snapshot_h == 12
    assert registre.source("openweathermap/forecast5").modele.cadence_snapshot_h == 3


def test_sources_exclues() -> None:
    registre = load_registry()
    actives = {s.id for s in registre.sources()} - {"environnement-canada/hrdps"}
    assert sources_exclues(registre, actives, "precipitation_1h") == [
        {"source": "weatherapi/forecast", "raison": "sémantique non tranchée"}
    ]
    # Toutes les sources servent la température : aucune exclusion.
    assert sources_exclues(registre, actives, "temperature_2m") == []
    # OWM ne sert pas le point de rosée.
    assert {"source": "openweathermap/forecast5", "raison": "variable non servie"} in (
        sources_exclues(registre, actives, "dew_point_2m")
    )


def test_docs_desactivees_par_defaut(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("WSB_API_DOCS", raising=False)
    client = TestClient(creer_app(horloge=lambda: MAINTENANT))
    assert client.get("/docs").status_code == 404
    assert client.get("/openapi.json").status_code == 404
    monkeypatch.setenv("WSB_API_DOCS", "1")
    assert TestClient(creer_app()).get("/openapi.json").status_code == 200


def test_sante_sans_base(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("DATABASE_URL", raising=False)
    r = TestClient(creer_app(horloge=lambda: MAINTENANT)).get("/api/sante")
    assert r.status_code == 503
    assert r.json() == {
        "statut": "erreur",
        "base": False,
        "derniere_collecte": None,
        "derniere_normalisation": None,
        "genere_le": "2026-11-18T12:00:00Z",
    }


def test_cors_localhost_5173_seulement() -> None:
    client = TestClient(creer_app(horloge=lambda: MAINTENANT))
    for origine, autorise in (("http://localhost:5173", True), ("https://exemple.test", False)):
        r = client.options(
            "/api/lieux",
            headers={"Origin": origine, "Access-Control-Request-Method": "GET"},
        )
        assert (r.headers.get("access-control-allow-origin") == origine) is autorise


# --- Base jetable ----------------------------------------------------------------------


def _payload(conn: Connection, i: int, source: str, fetched_at: datetime, **kw: Any) -> int:
    valeurs: dict[str, Any] = {
        "sha256": f"{i + 777000:064x}",
        "hash_version": 1,
        "source": source,
        "location": "sta-test",
        "fetched_at": fetched_at,
        "url": "https://example.test",
        "http_status": 200,
        "body_bytes": 0,
        "body_sha256": "0" * 64,
        "blob_path": f"api-test-{i}",
    } | kw
    return int(
        conn.execute(insert(raw_payloads).values(valeurs).returning(raw_payloads.c.id)).scalar_one()
    )


def _remplir(conn: Connection) -> None:
    ids = {
        code: conn.execute(select(providers.c.id).where(providers.c.code == code)).scalar_one()
        for code in ("open-meteo", "weatherapi")
    }

    def pm(code: str) -> int:
        return int(
            conn.execute(
                select(provider_models.c.id).where(provider_models.c.code == code)
            ).scalar_one()
        )

    lieu = conn.execute(select(locations.c.id).where(locations.c.code == "sta-test")).scalar_one()
    temp = conn.execute(
        select(variables.c.id).where(variables.c.code == "temperature_2m")
    ).scalar_one()
    hum = conn.execute(
        select(variables.c.id).where(variables.c.code == "relative_humidity_2m")
    ).scalar_one()

    ecmwf = "open-meteo/ecmwf_ifs025"
    # ecmwf_ifs025 (cadence 6 h, 4 créneaux attendus sur 24 h) : 2 créneaux couverts -> 50 %.
    p_ecmwf = _payload(conn, 1, ecmwf, MAINTENANT - timedelta(minutes=30))
    _payload(conn, 2, ecmwf, MAINTENANT - timedelta(minutes=40))  # même créneau
    _payload(conn, 3, ecmwf, MAINTENANT - 20 * H)
    _payload(conn, 4, ecmwf, MAINTENANT - 7 * H, http_status=500)
    _payload(conn, 5, ecmwf, MAINTENANT - 13 * H, quarantine_reason="invalide")
    p_ecmwf_ancien = _payload(conn, 6, ecmwf, MAINTENANT - 30 * H)
    # gfs_global (cadence 6 h) : dernier succès il y a 8 h -> retard (seuil 7 h).
    _payload(conn, 7, "open-meteo/gfs_global", MAINTENANT - 8 * H)
    # gem_regional (cadence 6 h) : dernier succès il y a 5 h -> ok (l'ancien seuil fixe de
    # 90 min l'aurait mis en retard).
    _payload(conn, 12, "open-meteo/gem_regional", MAINTENANT - 5 * H)
    # weatherapi : succès il y a 2 h, incident il y a 1 h -> erreur.
    p_wapi = _payload(conn, 8, "weatherapi/forecast", MAINTENANT - 2 * H)
    # Futur par rapport à l'horloge : ignoré.
    _payload(conn, 9, "open-meteo/icon_global", MAINTENANT + H)
    # gem_global : succès il y a 3 h puis erreur HTTP rattachée à son payload -> erreur,
    # sans toucher les autres modèles d'Open-Meteo.
    _payload(conn, 10, "open-meteo/gem_global", MAINTENANT - 3 * H)
    p_500 = _payload(conn, 11, "open-meteo/gem_global", MAINTENANT - H, http_status=500)
    conn.execute(
        insert(provider_incidents).values(
            provider_id=ids["open-meteo"],
            payload_id=p_500,
            occurred_at=MAINTENANT - H,
            kind="http_error",
            message="erreur 500",
        )
    )

    for delta in (H, 23 * H, 25 * H):
        conn.execute(
            insert(provider_calls).values(
                provider_id=ids["open-meteo"], called_at=MAINTENANT - delta
            )
        )
    for delta in (H, 30 * H):
        conn.execute(
            insert(provider_incidents).values(
                provider_id=ids["weatherapi"],
                occurred_at=MAINTENANT - delta,
                kind="http",
                message="erreur 500",
            )
        )

    for job, statut, fin in (
        ("collecte", "succes", MAINTENANT - timedelta(minutes=10)),
        ("collecte", "echec", MAINTENANT - timedelta(minutes=5)),
        ("normalisation", "succes", MAINTENANT - timedelta(minutes=50)),
    ):
        conn.execute(
            insert(job_runs).values(
                job=job, started_at=fin - timedelta(minutes=1), finished_at=fin, status=statut
            )
        )

    def run(pm_id: int, issued: datetime | None, fetched: datetime, payload: int) -> int:
        return int(
            conn.execute(
                insert(forecast_runs)
                .values(
                    provider_model_id=pm_id,
                    location_id=lieu,
                    issued_at=issued,
                    fetched_at=fetched,
                    payload_id=payload,
                )
                .returning(forecast_runs.c.id)
            ).scalar_one()
        )

    def points(run_id: int, payload: int, var: int, valeurs: dict[timedelta, float]) -> None:
        for delta, v in valeurs.items():
            conn.execute(
                insert(forecasts).values(
                    run_id=run_id,
                    variable_id=var,
                    valid_time=MAINTENANT + delta,
                    value=v,
                    payload_id=payload,
                )
            )

    ancien = run(pm("ecmwf_ifs025"), MAINTENANT - 36 * H, MAINTENANT - 30 * H, p_ecmwf_ancien)
    points(ancien, p_ecmwf_ancien, temp, {H: 99.0})
    recent = run(
        pm("ecmwf_ifs025"), MAINTENANT - 6 * H, MAINTENANT - timedelta(minutes=30), p_ecmwf
    )
    points(recent, p_ecmwf, temp, {-H: 1.0, timedelta(0): 2.0, H: 3.5, 48 * H: 4.0, 49 * H: 5.0})
    points(recent, p_ecmwf, hum, {H: 80.0})
    # Snapshot sans heure de run : l'heure de collecte sert d'émission.
    snap = run(pm("forecast"), None, MAINTENANT - 2 * H, p_wapi)
    points(snap, p_wapi, temp, {2 * H: -1.25})
    # Run plus récent sans la variable demandée : n'écrase pas le précédent.
    autre = run(pm("forecast"), None, MAINTENANT - H, p_wapi)
    points(autre, p_wapi, hum, {2 * H: 70.0})
    # Précipitation WeatherAPI en base alors que le registre la dit « inconnue » : exclue.
    precip = conn.execute(
        select(variables.c.id).where(variables.c.code == "precipitation_1h")
    ).scalar_one()
    points(autre, p_wapi, precip, {2 * H: 0.4})


@pytest.fixture
def client(pg_url: str, config_dir: Path) -> Iterator[TestClient]:
    nom = f"wsb_api_{uuid4().hex}"
    admin = create_engine_utc(pg_url, isolation_level="AUTOCOMMIT")
    with admin.connect() as c:
        c.execute(text(f'CREATE DATABASE "{nom}"'))
    engine = create_engine_utc(
        make_url(pg_url).set(database=nom).render_as_string(hide_password=False)
    )
    try:
        cfg = Config(str(RACINE / "alembic.ini"))
        with engine.begin() as c:
            cfg.attributes["connection"] = c
            command.upgrade(cfg, "head")
        with engine.begin() as c:
            seed(c, load_referentiel(config_dir))
            _remplir(c)
        registre = load_registry(config_dir / "providers.yaml", config_dir / "variables.yaml")
        yield TestClient(creer_app(engine=engine, horloge=lambda: MAINTENANT, registre=registre))
    finally:
        engine.dispose()
        with admin.connect() as c:
            c.execute(text(f'DROP DATABASE "{nom}"'))
        admin.dispose()


@pytest.mark.db
def test_sante(client: TestClient) -> None:
    assert client.get("/api/sante").json() == {
        "statut": "ok",
        "base": True,
        "derniere_collecte": "2026-11-18T11:50:00Z",
        "derniere_normalisation": "2026-11-18T11:10:00Z",
        "genere_le": "2026-11-18T12:00:00Z",
    }


@pytest.mark.db
def test_sources(client: TestClient) -> None:
    r = client.get("/api/sources")
    assert r.status_code == 200
    sources = {s["id"]: s for s in r.json()}
    assert sources["open-meteo/ecmwf_ifs025"] == {
        "id": "open-meteo/ecmwf_ifs025",
        "nom": "Open-Meteo - ECMWF IFS 0,25°",
        "statut": "ok",
        "derniere_collecte": "2026-11-18T11:30:00Z",
        "appels_24h": 2,
        "incidents_24h": 0,
        "completude_24h": 50.0,
    }
    assert sources["open-meteo/gfs_global"]["statut"] == "retard"
    assert sources["open-meteo/gem_regional"]["statut"] == "ok"
    assert sources["open-meteo/gfs_global"]["incidents_24h"] == 0
    gem = sources["open-meteo/gem_global"]
    assert (gem["statut"], gem["incidents_24h"], gem["appels_24h"]) == ("erreur", 1, 2)
    assert sources["open-meteo/gfs_global"]["completude_24h"] == 25.0
    assert sources["open-meteo/icon_global"]["statut"] == "inconnu"
    assert sources["open-meteo/icon_global"]["derniere_collecte"] is None
    wapi = sources["weatherapi/forecast"]
    assert (wapi["statut"], wapi["incidents_24h"], wapi["appels_24h"]) == ("erreur", 1, 0)
    assert all(
        s["derniere_collecte"] is None or s["derniere_collecte"].endswith("Z")
        for s in sources.values()
    )


@pytest.mark.db
def test_lieux_et_variables(client: TestClient) -> None:
    assert client.get("/api/lieux").json() == [
        {"code": "sta-test", "nom": "Station de test", "lat": 45.50171, "lon": -73.56732}
    ]
    variables_ = client.get("/api/variables").json()
    assert {"code": "temperature_2m", "nom": "Température de l'air", "unite": "degC"} in variables_


@pytest.mark.db
def test_previsions(client: TestClient) -> None:
    r = client.get("/api/previsions", params={"lieu": "sta-test", "variable": "temperature_2m"})
    assert r.status_code == 200
    assert r.json() == {
        "lieu": "sta-test",
        "variable": "temperature_2m",
        "unite": "degC",
        "series": [
            {
                "source": "open-meteo/ecmwf_ifs025",
                "modele": "ecmwf-ifs",
                "emis_le": "2026-11-18T06:00:00Z",
                "points": [
                    {"t": "2026-11-18T12:00:00Z", "v": 2.0},
                    {"t": "2026-11-18T13:00:00Z", "v": 3.5},
                    {"t": "2026-11-20T12:00:00Z", "v": 4.0},
                ],
            },
            {
                "source": "weatherapi/forecast",
                "modele": None,
                "emis_le": "2026-11-18T10:00:00Z",
                "points": [{"t": "2026-11-18T14:00:00Z", "v": -1.25}],
            },
        ],
        "exclues": [],
    }
    precip = client.get(
        "/api/previsions", params={"lieu": "sta-test", "variable": "precipitation_1h"}
    ).json()
    assert precip["series"] == []
    assert {"source": "weatherapi/forecast", "raison": "sémantique non tranchée"} in precip[
        "exclues"
    ]
    court = client.get(
        "/api/previsions", params={"lieu": "sta-test", "variable": "temperature_2m", "heures": 1}
    ).json()
    assert [p["t"] for p in court["series"][0]["points"]] == [
        "2026-11-18T12:00:00Z",
        "2026-11-18T13:00:00Z",
    ]


@pytest.mark.db
@pytest.mark.parametrize(
    ("params", "code"),
    [
        ({"lieu": "inconnu", "variable": "temperature_2m"}, 404),
        ({"lieu": "sta-test", "variable": "inconnue"}, 404),
        ({"lieu": "sta-test", "variable": "temperature_2m", "heures": 0}, 422),
        ({"lieu": "sta-test", "variable": "temperature_2m", "heures": 241}, 422),
        ({"lieu": "sta-test", "variable": "temperature_2m", "heures": "x"}, 422),
        ({"variable": "temperature_2m"}, 422),
    ],
)
def test_previsions_erreurs(client: TestClient, params: dict[str, Any], code: int) -> None:
    assert client.get("/api/previsions", params=params).status_code == code


@pytest.mark.db
def test_scores_indisponibles(client: TestClient) -> None:
    assert client.get("/api/scores").json() == {
        "disponible": False,
        "raison": "observations station non disponibles",
        "paires": 0,
    }
