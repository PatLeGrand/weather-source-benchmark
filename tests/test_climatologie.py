from datetime import UTC, datetime, timedelta, timezone
from pathlib import Path

import pytest
from sqlalchemy import Engine, select
from starlette.testclient import TestClient

from wsb.climatologie import parser_normales, station_proche, url_csv, valeur_climatologique
from wsb.providers.base import PayloadError

FIXTURES = Path(__file__).parent / "fixtures" / "climatologie"


def test_fixture_reelle() -> None:
    valeurs = parser_normales(
        (FIXTURES / "montreal.csv").read_bytes(), "MONTREAL TRUDEAU (AIRPORT)"
    )
    assert valeurs == [-9.2, -8.0, -2.0, 6.2, 13.9, 19.0, 21.7, 20.6, 16.0, 8.9, 2.3, -5.0]
    proche = station_proche((FIXTURES / "proximite.html").read_bytes())
    assert "climate_id=7025251" in proche
    url, nom, climate_id = url_csv((FIXTURES / "resultats.html").read_bytes())
    assert "yr=1991" in url
    assert nom == "MONTREAL TRUDEAU (AIRPORT)"
    assert climate_id == "7025250"


@pytest.mark.parametrize("body", [b"", b"erreur", b"LOCATION_NAME,PERIOD_OF_RECORD\na,Normal"])
def test_csv_invalide(body: bytes) -> None:
    with pytest.raises(PayloadError):
        parser_normales(body, "MONTREAL TRUDEAU (AIRPORT)")


def test_station_erronee_et_valeur_manquante() -> None:
    body = (FIXTURES / "montreal.csv").read_bytes()
    with pytest.raises(PayloadError):
        parser_normales(body, "AUTRE")
    with pytest.raises(PayloadError):
        parser_normales(body.replace(b'"-9.2"', b'"M"'), "MONTREAL TRUDEAU (AIRPORT)")


@pytest.mark.parametrize(
    "instant",
    [
        datetime(2026, 1, 1, tzinfo=UTC).replace(tzinfo=None),
        datetime(2026, 1, 1, tzinfo=timezone(timedelta(hours=1))),
    ],
)
def test_utc_obligatoire(instant: datetime) -> None:
    with pytest.raises(ValueError, match="UTC"):
        valeur_climatologique(None, "station", "temperature_2m", instant)  # type: ignore[arg-type]


def test_selection_absente() -> None:
    with pytest.raises(PayloadError):
        station_proche(b"1991-2020 Canadian Climate Normals Locations nearest to farthest")


def test_ingestion_archive_base_idempotence(
    pg_client: tuple[TestClient, Engine, str], config_dir: Path, tmp_path: Path
) -> None:
    import httpx

    from wsb.archive import lire_blob
    from wsb.climatologie import ingerer
    from wsb.pipeline.normalisation import normaliser
    from wsb.referentiel import load_referentiel
    from wsb.schema import climate_normals, raw_payloads
    from wsb.seed import seed

    _, engine, _ = pg_client
    ref = load_referentiel(config_dir)
    with engine.begin() as conn:
        seed(conn, ref)

    def repondre(request: httpx.Request) -> httpx.Response:
        fichier = (
            "proximite.html"
            if "station_select" in request.url.path
            else "resultats.html"
            if "results_" in request.url.path
            else "montreal.csv"
        )
        return httpx.Response(200, content=(FIXTURES / fichier).read_bytes())

    with httpx.Client(transport=httpx.MockTransport(repondre)) as client:
        assert ingerer(engine, ref, client, racine=tmp_path) == 12
        assert ingerer(engine, ref, client, racine=tmp_path) == 0
    with engine.connect() as conn:
        assert len(conn.execute(select(climate_normals)).all()) == 12
        raws = conn.execute(select(raw_payloads)).all()
        assert len(raws) == 3
        for raw in raws:
            assert lire_blob(raw.blob_path, tmp_path) in [
                p.read_bytes() for p in FIXTURES.iterdir() if p.suffix in {".csv", ".html"}
            ]
        assert (
            valeur_climatologique(
                conn, "sta-test", "temperature_2m", datetime(2028, 2, 29, tzinfo=UTC)
            )
            == -8.0
        )
        assert (
            valeur_climatologique(
                conn, "sta-test", "precipitation_1h", datetime(2028, 2, 29, tzinfo=UTC)
            )
            is None
        )

    with engine.begin() as conn:
        assert normaliser(conn, ref.registre, racine=tmp_path).previsions == 0
