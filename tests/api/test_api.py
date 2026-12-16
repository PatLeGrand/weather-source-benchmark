"""API de lecture (#18) : contrat JSON, UTC et valeurs de référence sur une base jetable."""

from collections.abc import Iterator
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from typing import Any
from uuid import uuid4

import pytest
from alembic import command
from alembic.config import Config
from fastapi.testclient import TestClient
from sqlalchemy import Connection, Engine, insert, select, text, update
from sqlalchemy.engine import make_url

from wsb.api.lecture import (
    NON_MESUREE,
    PAS_EN_SERVICE,
    SANS_OBSERVATION,
    SANS_STATION,
    cellules_scores,
    creer_app,
    heure_attendue,
    heures_attendues,
    iso_utc,
    raison_observations,
    sources_exclues,
    statut_source,
    statut_station,
)
from wsb.db import create_engine_utc
from wsb.pipeline.fiabilite import ALGORITHME as ALGORITHME_FIABILITE
from wsb.pipeline.metriques import ALGORITHME as ALGORITHME_METRIQUES
from wsb.pipeline.selections import Candidat, Decision, journaliser
from wsb.referentiel import load_referentiel
from wsb.registry import load_registry
from wsb.schema import (
    forecast_runs,
    forecasts,
    job_runs,
    locations,
    metric_aggregates,
    observations,
    provider_calls,
    provider_incidents,
    provider_models,
    providers,
    qc_events,
    raw_payloads,
    reliability_scores,
    sensors,
    stations,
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


def test_heure_attendue() -> None:
    """Heure H close à H + 45 min : à 12:00, la dernière heure normalisable est 11:00."""
    assert heure_attendue(MAINTENANT) == MAINTENANT - H
    assert heure_attendue(MAINTENANT + timedelta(minutes=45)) == MAINTENANT
    assert heure_attendue(MAINTENANT + timedelta(minutes=44, seconds=59)) == MAINTENANT - H


@pytest.mark.parametrize(
    ("derniere", "service", "attendu"),
    [
        (MAINTENANT - 2 * H, date(2026, 11, 1), "ok"),  # attendue 11:00, une heure de marge
        (MAINTENANT - 2 * H - timedelta(seconds=1), date(2026, 11, 1), "retard"),
        (MAINTENANT, date(2026, 11, 1), "ok"),
        (None, date(2026, 11, 1), "inconnu"),
        (MAINTENANT, None, "inconnu"),
        (MAINTENANT, date(2026, 11, 19), "inconnu"),  # pas encore en service
        (MAINTENANT, date(2026, 11, 18), "ok"),  # en service dès 00:00 UTC
    ],
)
def test_statut_station(derniere: datetime | None, service: date | None, attendu: str) -> None:
    assert statut_station(derniere, service, MAINTENANT) == attendu


def test_heures_attendues() -> None:
    fin = MAINTENANT - H  # 2026-11-18 11:00 UTC
    assert heures_attendues(date(2026, 11, 1), fin) == 24
    assert heures_attendues(date(2026, 11, 18), fin) == 11  # 01:00 à 11:00
    assert heures_attendues(date(2026, 11, 19), fin) == 0
    assert heures_attendues(None, fin) == 0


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
def base(pg_url: str, config_dir: Path) -> Iterator[tuple[Engine, TestClient]]:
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
        app = creer_app(engine=engine, horloge=lambda: MAINTENANT, registre=registre)
        yield engine, TestClient(app)
    finally:
        engine.dispose()
        with admin.connect() as c:
            c.execute(text(f'DROP DATABASE "{nom}"'))
        admin.dispose()


@pytest.fixture
def client(base: tuple[Engine, TestClient]) -> TestClient:
    return base[1]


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
        "cellules": [],
    }


# --- Scores et sélections (#203) -------------------------------------------------------

FIN = datetime(2026, 11, 17, tzinfo=UTC)


def _ids(conn: Connection) -> dict[str, int]:
    ids = {
        c: int(
            conn.execute(
                select(provider_models.c.id).where(provider_models.c.code == c)
            ).scalar_one()
        )
        for c in ("ecmwf_ifs025", "gfs_global", "gem_regional")
    }
    for v in ("temperature_2m", "relative_humidity_2m"):
        ids[v] = int(conn.execute(select(variables.c.id).where(variables.c.code == v)).scalar_one())
    return ids


def _agregat(
    conn: Connection,
    pm: int,
    var: int,
    fin: datetime,
    *,
    mae: float,
    ic: bool,
    fenetre: str = "cumul",
    lead_bin: str = "6-24",
    jours: int = 30,
) -> None:
    valeurs: dict[str, Any] = {
        "algorithm_version": ALGORITHME_METRIQUES,
        "provider_model_id": pm,
        "variable_id": var,
        "lead_bin": lead_bin,
        "fenetre": fenetre,
        "period_start": fin - timedelta(days=jours),
        "period_end": fin,
        "strate_type": "toutes",
        "strate": "toutes",
        "n": 250 if ic else 12,
        "me": 0.25,
        "mae": mae,
        "rmse": mae * 1.5,
        "sigma": 1.0,
        "mae_debiaisee": mae,
        "statut": "ok" if ic else "insufficient_data",
    }
    if ic:
        valeurs |= {
            "me_ci_low": 0.0,
            "me_ci_high": 0.5,
            "mae_ci_low": mae - 0.1,
            "mae_ci_high": mae + 0.1,
            "rmse_ci_low": mae * 1.5 - 0.1,
            "rmse_ci_high": mae * 1.5 + 0.1,
        }
    conn.execute(insert(metric_aggregates).values(valeurs))


def _fiabilite(conn: Connection, pm: int, var: int, p: float, mae: float) -> None:
    conn.execute(
        insert(reliability_scores).values(
            algorithm_version=ALGORITHME_FIABILITE,
            variable_id=var,
            lead_bin="6-24",
            fenetre="cumul",
            period_end=FIN,
            provider_model_id=pm,
            period_start=FIN - timedelta(days=30),
            statut="ok",
            n=240,
            n_instants=240,
            mae=mae,
            p_meilleur=p,
            bloc=24,
            replicats=1000,
            graine=1,
        )
    )


@pytest.mark.db
def test_scores_valeurs(base: tuple[Engine, TestClient]) -> None:
    engine, client = base
    with engine.begin() as conn:
        i = _ids(conn)
        temp = i["temperature_2m"]
        _agregat(conn, i["ecmwf_ifs025"], temp, FIN, mae=1.0, ic=True)
        _agregat(conn, i["gfs_global"], temp, FIN, mae=1.5, ic=True)
        _agregat(conn, i["gem_regional"], temp, FIN, mae=2.0, ic=False)
        # Période plus ancienne de la même cellule : ignorée.
        _agregat(conn, i["ecmwf_ifs025"], temp, FIN - timedelta(days=1), mae=9.0, ic=True)
        # Même fin, début plus ancien (autre période de calcul) : pas mêlé à la cellule.
        _agregat(conn, i["gfs_global"], temp, FIN, mae=8.0, ic=True, jours=60)
        _agregat(conn, i["ecmwf_ifs025"], temp, FIN, mae=3.0, ic=True, fenetre="30j")
        _fiabilite(conn, i["ecmwf_ifs025"], temp, 0.75, 1.0)
        _fiabilite(conn, i["gfs_global"], temp, 0.25, 1.5)
    r = client.get("/api/scores", params={"variable": "temperature_2m", "fenetre": "cumul"})
    assert r.status_code == 200
    corps = r.json()
    assert (corps["disponible"], corps["raison"], corps["paires"]) == (True, None, 0)
    (cellule,) = corps["cellules"]
    assert {k: v for k, v in cellule.items() if k not in ("sources", "modeles")} == {
        "variable": "temperature_2m",
        "unite": "degC",
        "lead_bin": "6-24",
        "fenetre": "cumul",
        "periode_debut": "2026-10-18T00:00:00Z",
        "periode_fin": "2026-11-17T00:00:00Z",
        "n_instants": 240,
    }
    # Trois modèles distincts : aucun partage (#210).
    assert cellule["modeles"] == [
        {"modele": "cmc-gem-rdps", "sources": ["open-meteo/gem_regional"]},
        {"modele": "ecmwf-ifs", "sources": ["open-meteo/ecmwf_ifs025"]},
        {"modele": "ncep-gfs", "sources": ["open-meteo/gfs_global"]},
    ]
    ecmwf, gem, gfs = cellule["sources"]
    assert ecmwf == {
        "source": "open-meteo/ecmwf_ifs025",
        "modele": "ecmwf-ifs",
        "modele_partage": False,
        "n": 250,
        "statut": "ok",
        "classee": True,
        "mae": {"valeur": 1.0, "ic_bas": 0.9, "ic_haut": 1.1},
        "rmse": {"valeur": 1.5, "ic_bas": 1.4, "ic_haut": 1.6},
        "biais": {"valeur": 0.25, "ic_bas": 0.0, "ic_haut": 0.5},
        "p_meilleur": 0.75,
    }
    assert (gfs["source"], gfs["p_meilleur"], gfs["classee"]) == (
        "open-meteo/gfs_global",
        0.25,
        True,
    )
    # Sans IC : valeurs brutes, IC null, ni P(meilleur) ni classement.
    assert gem["source"] == "open-meteo/gem_regional"
    assert (gem["statut"], gem["n"], gem["classee"], gem["p_meilleur"]) == (
        "insufficient_data",
        12,
        False,
        None,
    )
    assert gem["mae"] == {"valeur": 2.0, "ic_bas": None, "ic_haut": None}
    # Sans filtre de fenêtre : la cellule 30j apparaît aussi, sans P(meilleur).
    tout = client.get("/api/scores").json()["cellules"]
    assert [c["fenetre"] for c in tout] == ["30j", "cumul"]
    assert tout[0]["sources"][0]["p_meilleur"] is None
    assert tout[0]["n_instants"] is None
    # Filtre sans résultat : la raison le dit.
    vide = client.get("/api/scores", params={"lead_bin": "0-6"}).json()
    assert (vide["disponible"], vide["raison"], vide["cellules"]) == (
        False,
        "aucun score pour ces filtres",
        [],
    )
    assert client.get("/api/scores", params={"variable": "inconnue"}).status_code == 404
    assert client.get("/api/scores", params={"lead_bin": "x"}).status_code == 422
    assert client.get("/api/scores", params={"fenetre": "jour"}).status_code == 422


def test_cellules_scores_masque_p_meilleur_sans_ic() -> None:
    ligne: dict[str, Any] = {
        "variable": "temperature_2m",
        "unite": "degC",
        "lead_bin": "6-24",
        "fenetre": "cumul",
        "period_start": FIN - timedelta(days=30),
        "period_end": FIN,
        "source": "a/b",
        "n": 10,
        "statut": "insufficient_data",
        "me": 0.1,
        "me_ci_low": None,
        "me_ci_high": None,
        "mae": 1.0,
        "mae_ci_low": None,
        "mae_ci_high": None,
        "rmse": 1.2,
        "rmse_ci_low": None,
        "rmse_ci_high": None,
        "p_meilleur": 0.9,
        "n_instants": 10,
    }
    (cellule,) = cellules_scores([ligne])
    source = cellule["sources"][0]
    assert (source["p_meilleur"], source["classee"]) == (None, False)

    # Modèles sous-jacents (#210) : partage signalé, modèle inconnu regroupé en dernier.
    lignes = [
        {**ligne, "source": "ec/hrdps", "modele": "cmc-gem-hrdps"},
        {**ligne, "source": "om/hrdps", "modele": "cmc-gem-hrdps"},
        {**ligne, "source": "om/gfs", "modele": "ncep-gfs"},
        {**ligne, "source": "owm/forecast5", "modele": None},
    ]
    (cellule,) = cellules_scores(lignes)
    assert {s["source"]: (s["modele"], s["modele_partage"]) for s in cellule["sources"]} == {
        "ec/hrdps": ("cmc-gem-hrdps", True),
        "om/hrdps": ("cmc-gem-hrdps", True),
        "om/gfs": ("ncep-gfs", False),
        "owm/forecast5": (None, False),
    }
    assert cellule["modeles"] == [
        {"modele": "cmc-gem-hrdps", "sources": ["ec/hrdps", "om/hrdps"]},
        {"modele": "ncep-gfs", "sources": ["om/gfs"]},
        {"modele": None, "sources": ["owm/forecast5"]},
    ]


def _decision(**kw: Any) -> Decision:
    base: dict[str, Any] = {
        "lead_bin": "6-24",
        "fenetre": "cumul",
        "period_start": FIN - timedelta(days=30),
        "period_end": FIN,
        "status": "insufficient_data",
        "provider_model_id": None,
        "p_meilleur": None,
        "candidats": (),
        "motif": "motif",
        "algorithm_version": "selection-test",
        "decide_le": FIN + H,
        "valide_jusqu_au": MAINTENANT + 7 * 24 * H,
    }
    return Decision(**(base | kw))


@pytest.mark.db
def test_selections(base: tuple[Engine, TestClient]) -> None:
    engine, client = base
    vide = client.get("/api/selections").json()
    assert vide == {"disponible": False, "raison": "aucune décision journalisée", "decisions": []}
    with engine.begin() as conn:
        i = _ids(conn)
        temp, hum = i["temperature_2m"], i["relative_humidity_2m"]
        ecmwf, gfs = i["ecmwf_ifs025"], i["gfs_global"]
        # Ancienne décision de la même cellule : remplacée par la suivante.
        # (période précédente : une seule décision par période, index ux_selections_periode).
        journaliser(
            conn,
            _decision(
                variable_id=temp,
                motif="ancienne",
                period_start=FIN - timedelta(days=37),
                period_end=FIN - timedelta(days=7),
                decide_le=FIN,
            ),
        )
        journaliser(
            conn,
            _decision(
                variable_id=temp,
                status="selected",
                provider_model_id=ecmwf,
                p_meilleur=0.9,
                candidats=(
                    Candidat(ecmwf, 250, 1.0, 0.9, 1.1, 0.9),
                    Candidat(gfs, 250, 1.5, 1.4, 1.6, 0.1),
                ),
                motif="ecmwf nettement meilleure",
            ),
        )
        journaliser(
            conn,
            _decision(
                variable_id=temp,
                lead_bin="24-48",
                fenetre="90j",
                status="tied",
                candidats=(
                    Candidat(ecmwf, 250, 1.0, 0.9, 1.1, 0.5),
                    Candidat(gfs, 250, 1.01, 0.9, 1.1, 0.5),
                ),
                motif="indiscernables",
                decide_le=FIN + 2 * H,
                valide_jusqu_au=MAINTENANT - H,  # expirée
            ),
        )
        journaliser(
            conn,
            _decision(
                variable_id=hum,
                lead_bin="0-6",
                fenetre="30j",
                candidats=(Candidat(ecmwf, 12, 3.0, None, None, None),),
                motif="trop peu de paires",
            ),
        )
    corps = client.get("/api/selections").json()
    assert corps["disponible"] is True and corps["raison"] is None
    assert len(corps["decisions"]) == 3  # une seule décision par cellule
    par_statut = {d["statut"]: d for d in corps["decisions"]}
    sel, tied, insuf = (par_statut[s] for s in ("selected", "tied", "insufficient_data"))
    assert sel == {
        "variable": "temperature_2m",
        "lead_bin": "6-24",
        "fenetre": "cumul",
        "statut": "selected",
        "source": "open-meteo/ecmwf_ifs025",
        "p_meilleur": 0.9,
        "score": "mae",
        "seuil": None,
        "candidats": [
            {
                "source": "open-meteo/ecmwf_ifs025",
                "n": 250,
                "mae": 1.0,
                "mae_ic_bas": 0.9,
                "mae_ic_haut": 1.1,
                "p_meilleur": 0.9,
            },
            {
                "source": "open-meteo/gfs_global",
                "n": 250,
                "mae": 1.5,
                "mae_ic_bas": 1.4,
                "mae_ic_haut": 1.6,
                "p_meilleur": 0.1,
            },
        ],
        "motif": "ecmwf nettement meilleure",
        "periode_debut": "2026-10-18T00:00:00Z",
        "periode_fin": "2026-11-17T00:00:00Z",
        "decide_le": "2026-11-17T01:00:00Z",
        "valide_jusqu_au": "2026-11-25T12:00:00Z",
        "algorithm_version": "selection-test",
        "expiree": False,
    }
    assert (tied["statut"], tied["source"], tied["p_meilleur"], tied["expiree"]) == (
        "tied",
        None,
        None,
        True,
    )
    assert [c["source"] for c in tied["candidats"]] == [
        "open-meteo/ecmwf_ifs025",
        "open-meteo/gfs_global",
    ]
    assert (insuf["variable"], insuf["statut"], insuf["source"], insuf["motif"]) == (
        "relative_humidity_2m",
        "insufficient_data",
        None,
        "trop peu de paires",
    )
    assert insuf["candidats"][0]["mae_ic_bas"] is None
    assert insuf["candidats"][0]["p_meilleur"] is None
    # Filtres et dates en Z.
    un = client.get("/api/selections", params={"fenetre": "90j"}).json()["decisions"]
    assert [d["statut"] for d in un] == ["tied"]
    for d in corps["decisions"]:
        for cle in ("periode_debut", "periode_fin", "decide_le", "valide_jusqu_au"):
            assert d[cle].endswith("Z")
    assert client.get("/api/selections", params={"variable": "inconnue"}).status_code == 404
    assert client.get("/api/selections", params={"fenetre": "jour"}).status_code == 422


# --- Observations (#177) ---------------------------------------------------------------


def test_raison_observations() -> None:
    service = date(2026, 10, 21)
    assert raison_observations(None, False, None, MAINTENANT, 0) == SANS_STATION
    assert raison_observations("sta", False, service, MAINTENANT, 3) == NON_MESUREE
    assert raison_observations("sta", True, None, MAINTENANT, 3) == PAS_EN_SERVICE
    # Mise en service = 00:00 UTC du jour : demain -> pas encore, aujourd'hui -> en service.
    assert raison_observations("sta", True, date(2026, 11, 19), MAINTENANT, 0) == PAS_EN_SERVICE
    assert raison_observations("sta", True, date(2026, 11, 18), MAINTENANT, 1) is None
    assert raison_observations("sta", True, service, MAINTENANT, 0) == SANS_OBSERVATION
    assert raison_observations("sta", True, service, MAINTENANT, 2) is None


def _observations(engine: Engine) -> None:
    """Température de `sta-test` (mise en service le 2026-10-21) autour de `MAINTENANT`."""
    with engine.begin() as conn:
        station = conn.execute(
            select(stations.c.id).where(stations.c.code == "sta-test")
        ).scalar_one()
        temp = conn.execute(
            select(variables.c.id).where(variables.c.code == "temperature_2m")
        ).scalar_one()
        payload = _payload(conn, 50, "station:sta-test", MAINTENANT, location=None)

        precip = conn.execute(
            select(variables.c.id).where(variables.c.code == "precipitation_1h")
        ).scalar_one()

        def obs(
            delta: timedelta,
            v: float,
            flags: list[str] | None = None,
            var: int = temp,
            fenetre: timedelta | None = None,
        ) -> int:
            fin = MAINTENANT + delta
            return int(
                conn.execute(
                    insert(observations)
                    .values(
                        station_id=station,
                        variable_id=var,
                        valid_time=fin,
                        value=v,
                        window_start=fin - fenetre if fenetre else None,
                        window_end=fin if fenetre else None,
                        qc_flags=flags or [],
                        payload_id=payload,
                    )
                    .returning(observations.c.id)
                ).scalar_one()
            )

        def evenement(obs_id: int, flag: str, version: str) -> None:
            conn.execute(
                insert(qc_events).values(
                    station_id=station,
                    variable_id=temp,
                    observation_id=obs_id,
                    window_start=MAINTENANT - H,
                    window_end=MAINTENANT - H,
                    flag=flag,
                    algorithm_version=version,
                )
            )

        obs(-48 * H, 9.0)  # borne basse exclue
        obs(-13 * H, -0.5)  # 2026-11-17 23:00 UTC
        # Événement d'une autre version du QC : ignoré.
        evenement(obs(-3 * H, 1.5), "SAUT", "qc-0")
        # 10:00 manquante : trou, jamais comblé.
        evenement(obs(-H, 7.0), "SAUT", "qc-1")
        obs(-30 * timedelta(minutes=1), 40.0, ["HORS_PLAGE"])
        obs(timedelta(0), 2.5, ["PLUIE_INCOHERENTE"])  # flag informatif : reste valide
        obs(H, 3.0)  # futur
        # Cumul 2026-11-17 23:30 -> 2026-11-18 00:30 UTC, à cheval sur minuit.
        obs(-11 * H - 30 * timedelta(minutes=1), 0.4, var=precip, fenetre=H)


def _get_obs(client: TestClient, **params: Any) -> Any:
    r = client.get("/api/observations", params={"lieu": "sta-test"} | params)
    assert r.status_code == 200
    return r.json()


@pytest.mark.db
def test_observations(base: tuple[Engine, TestClient]) -> None:
    engine, client = base
    vide = _get_obs(client, variable="temperature_2m")
    assert (vide["points"], vide["raison"]) == ([], SANS_OBSERVATION)

    _observations(engine)
    assert _get_obs(client, variable="temperature_2m") == {
        "lieu": "sta-test",
        "variable": "temperature_2m",
        "unite": "degC",
        "station": "sta-test",
        "mise_en_service": "2026-10-21",
        "debut": "2026-11-16T12:00:00Z",
        "fin": "2026-11-18T12:00:00Z",
        "points": [
            {"t": "2026-11-17T23:00:00Z", "v": -0.5, "valide": True},
            {"t": "2026-11-18T09:00:00Z", "v": 1.5, "valide": True},
            {"t": "2026-11-18T11:00:00Z", "v": 7.0, "valide": False},
            {"t": "2026-11-18T11:30:00Z", "v": 40.0, "valide": False},
            {"t": "2026-11-18T12:00:00Z", "v": 2.5, "valide": True},
        ],
        "raison": None,
    }
    court = _get_obs(client, variable="temperature_2m", heures=1)
    assert [p["t"] for p in court["points"]] == [
        "2026-11-18T11:30:00Z",
        "2026-11-18T12:00:00Z",
    ]
    # Capteur absent de la station.
    hum = _get_obs(client, variable="relative_humidity_2m")
    assert (hum["unite"], hum["points"], hum["raison"]) == ("percent", [], NON_MESUREE)
    assert _get_obs(client, variable="precipitation_1h")["points"] == [
        {"t": "2026-11-18T00:30:00Z", "v": 0.4, "valide": True}
    ]


@pytest.mark.db
def test_stations(base: tuple[Engine, TestClient]) -> None:
    engine, client = base
    vide = client.get("/api/stations").json()
    assert vide == [
        {
            "code": "sta-test",
            "nom": "Station de test",
            "source": "station:sta-test",
            "mise_en_service": "2026-10-21",
            "statut": "inconnu",
            "derniere_collecte": None,
            "derniere_observation": None,
            "completude_24h": 0.0,
        }
    ]
    _observations(engine)
    # Heure attendue 11:00 ; fenêtre ]10:00 la veille, 11:00]. Heures valides : 23:00 la
    # veille, 00:00 (pluie finie à 00:30) et 09:00 ; 11:00 est exclue par le QC, 12:00 est
    # hors fenêtre mais reste la dernière observation valide. 3 / 24 = 12,5 %.
    assert client.get("/api/stations").json() == [
        vide[0]
        | {
            "statut": "ok",
            "derniere_collecte": "2026-11-18T12:00:00Z",
            "derniere_observation": "2026-11-18T12:00:00Z",
            "completude_24h": 12.5,
        }
    ]
    # Réponses écartées de `derniere_collecte` : erreur HTTP, quarantaine, futur. Une mesure
    # valide à 11:30 la veille (tronquée à 11:00, borne basse exclue) est hors fenêtre : la
    # complétude ne bouge pas.
    with engine.begin() as conn:
        _payload(conn, 60, "station:sta-test", MAINTENANT + 4 * H)
        _payload(conn, 61, "station:sta-test", MAINTENANT + H, http_status=500)
        recent = _payload(conn, 62, "station:sta-test", MAINTENANT + 2 * H, quarantine_reason="x")
        sta = conn.execute(select(stations.c.id).where(stations.c.code == "sta-test")).scalar_one()
        temp = conn.execute(
            select(variables.c.id).where(variables.c.code == "temperature_2m")
        ).scalar_one()
        conn.execute(
            insert(observations).values(
                station_id=sta,
                variable_id=temp,
                valid_time=MAINTENANT - 24 * H - 30 * timedelta(minutes=1),
                value=1.0,
                payload_id=recent,
            )
        )
    bornes = client.get("/api/stations").json()[0]
    assert (bornes["derniere_collecte"], bornes["completude_24h"]) == ("2026-11-18T12:00:00Z", 12.5)

    # À 15:45 : 15:00 attendue, dernière heure valide 13:00 → retard. Les réponses de 13:00
    # (HTTP 500) et 14:00 (quarantaine) ne comptent pas, celle de 16:00 est future.
    tard = creer_app(engine=engine, horloge=lambda: MAINTENANT + 3 * H + timedelta(minutes=45))
    plus_tard = TestClient(tard).get("/api/stations").json()[0]
    assert (plus_tard["statut"], plus_tard["derniere_collecte"]) == (
        "retard",
        "2026-11-18T12:00:00Z",
    )

    with engine.begin() as conn:
        conn.execute(
            update(stations)
            .where(stations.c.code == "sta-test")
            .values(commissioned_on=date(2026, 11, 18))
        )
    # En service depuis 00:00 : 11 heures attendues, 00:00 (fenêtre commencée la veille) et
    # 23:00 la veille ne comptent plus ; reste 09:00. 1 / 11 = 9,1 %.
    jour = client.get("/api/stations").json()[0]
    assert (jour["statut"], jour["completude_24h"]) == ("ok", 9.1)


@pytest.mark.db
def test_observations_mise_en_service(base: tuple[Engine, TestClient]) -> None:
    engine, client = base
    _observations(engine)

    def service(jour: date | None) -> Any:
        with engine.begin() as conn:
            conn.execute(
                update(stations).where(stations.c.code == "sta-test").values(commissioned_on=jour)
            )
        return _get_obs(client, variable="temperature_2m")

    # En service le jour même à 00:00 UTC : la mesure de la veille à 23:00 est marquée.
    jour = service(date(2026, 11, 18))
    assert [p["valide"] for p in jour["points"]] == [False, True, False, False, True]
    assert (jour["mise_en_service"], jour["raison"]) == ("2026-11-18", None)
    # Fenêtre commencée avant la mise en service (#158) : marquée, même finie après.
    pluie = _get_obs(client, variable="precipitation_1h")
    assert pluie["points"] == [{"t": "2026-11-18T00:30:00Z", "v": 0.4, "valide": False}]
    assert pluie["raison"] == SANS_OBSERVATION
    # Pas encore en service (demain ou date absente) : tout est renvoyé, rien de valide.
    for date_service in (date(2026, 11, 19), None):
        attente = service(date_service)
        assert len(attente["points"]) == 5
        assert not any(p["valide"] for p in attente["points"])
        assert attente["raison"] == PAS_EN_SERVICE


@pytest.mark.db
def test_observations_lieu_sans_station(base: tuple[Engine, TestClient]) -> None:
    engine, client = base
    with engine.begin() as conn:
        conn.execute(update(stations).values(active=False))
    r = _get_obs(client, variable="temperature_2m")
    assert (r["station"], r["mise_en_service"], r["points"]) == (None, None, [])
    assert r["raison"] == SANS_STATION


@pytest.mark.db
def test_observations_capteurs(base: tuple[Engine, TestClient]) -> None:
    engine, client = base
    _observations(engine)
    with engine.begin() as conn:
        lieu = conn.execute(
            select(locations.c.id).where(locations.c.code == "sta-test")
        ).scalar_one()
        # Seconde station du lieu, triée avant, sans capteur : la station mesurée l'emporte.
        conn.execute(insert(stations).values(code="aaa", location_id=lieu, brand="X", model="Y"))
    assert _get_obs(client, variable="temperature_2m")["station"] == "sta-test"
    # Capteur désactivé : l'historique reste affiché, sans « variable non mesurée ».
    with engine.begin() as conn:
        conn.execute(update(sensors).values(active=False))
    r = _get_obs(client, variable="temperature_2m")
    assert (r["station"], len(r["points"]), r["raison"]) == ("sta-test", 5, None)
    hum = _get_obs(client, variable="relative_humidity_2m")
    assert (hum["station"], hum["raison"]) == ("aaa", NON_MESUREE)


@pytest.mark.db
@pytest.mark.parametrize(
    ("params", "code"),
    [
        ({"lieu": "inconnu", "variable": "temperature_2m"}, 404),
        ({"lieu": "sta-test", "variable": "inconnue"}, 404),
        ({"lieu": "sta-test", "variable": "temperature_2m", "heures": 0}, 422),
        ({"lieu": "sta-test", "variable": "temperature_2m", "heures": 241}, 422),
        ({"variable": "temperature_2m"}, 422),
    ],
)
def test_observations_erreurs(client: TestClient, params: dict[str, Any], code: int) -> None:
    assert client.get("/api/observations", params=params).status_code == code


@pytest.mark.db
def test_meteo(base: tuple[Engine, TestClient]) -> None:
    engine, client = base
    assert client.get("/api/meteo", params={"lieu": "inconnu"}).status_code == 404
    sans = client.get("/api/meteo", params={"lieu": "sta-test"}).json()
    assert sans["lieu"] == "sta-test" and sans["fenetre"] == "90j"
    assert sans["genere_le"] == "2026-11-18T12:00:00Z"
    codes = [v["variable"] for v in sans["variables"]]
    assert "pressure_msl" not in codes and "wind_direction_10m" not in codes
    temp = next(v for v in sans["variables"] if v["variable"] == "temperature_2m")
    # ECMWF émise à 06 h : échéances 6 h et 7 h (6-24), 54 h (48-72) ; sans décision, médiane
    # d'une seule source comparable. WeatherAPI (sans heure de run) reste à part.
    assert [(p["t"], p["v"], p["lead_bin"], p["mode"], p["statut"]) for p in temp["points"]] == [
        ("2026-11-18T12:00:00Z", 2.0, "6-24", "mediane_toutes", None),
        ("2026-11-18T13:00:00Z", 3.5, "6-24", "mediane_toutes", None),
        ("2026-11-20T12:00:00Z", 4.0, "48-72", "mediane_toutes", None),
    ]
    assert temp["decisions"] == {}
    assert temp["a_part"] == [
        {
            "source": "weatherapi/forecast",
            "modele": None,
            "collecte_le": "2026-11-18T10:00:00Z",
            "points": [{"t": "2026-11-18T14:00:00Z", "v": -1.25}],
        }
    ]
    with engine.begin() as conn:
        i = _ids(conn)
        ecmwf, gfs = i["ecmwf_ifs025"], i["gfs_global"]
        candidats = (
            Candidat(ecmwf, 250, 1.0, 0.9, 1.1, 0.6),
            Candidat(gfs, 250, 1.05, 0.9, 1.2, 0.4),
        )
        journaliser(
            conn,
            _decision(
                variable_id=i["temperature_2m"],
                fenetre="90j",
                status="selected",
                provider_model_id=ecmwf,
                p_meilleur=0.6,
                candidats=candidats,
                motif="ecmwf retenue",
            ),
        )
        journaliser(
            conn,
            _decision(
                variable_id=i["temperature_2m"],
                lead_bin="48-72",
                fenetre="90j",
                status="tied",
                candidats=candidats,
                motif="2 sources indiscernables de open-meteo/ecmwf_ifs025 — "
                "open-meteo/gfs_global : écart 0.05 ≤ plancher 0.2",
            ),
        )
    temp = next(
        v
        for v in client.get("/api/meteo", params={"lieu": "sta-test"}).json()["variables"]
        if v["variable"] == "temperature_2m"
    )
    assert temp["points"][0] == {
        "t": "2026-11-18T12:00:00Z",
        "v": 2.0,
        "lead_bin": "6-24",
        "statut": "selected",
        "expiree": False,
        "mode": "source_retenue",
        "sources": ["open-meteo/ecmwf_ifs025"],
        "repli": None,
    }
    assert temp["points"][2]["mode"] == "mediane_indiscernables"
    assert temp["points"][2]["sources"] == ["open-meteo/ecmwf_ifs025"]
    assert set(temp["decisions"]) == {"6-24", "48-72"}
    assert temp["decisions"]["6-24"]["source"] == "open-meteo/ecmwf_ifs025"
    assert temp["decisions"]["6-24"]["candidats"][0]["mae_ic_bas"] == 0.9
