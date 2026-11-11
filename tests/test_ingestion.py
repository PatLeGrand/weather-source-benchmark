"""Contrat HTTP et intégration PostgreSQL de l'ingestion station (#45)."""

import hashlib
import json
from collections.abc import Iterator
from dataclasses import asdict
from datetime import UTC, datetime
from pathlib import Path
from unittest.mock import MagicMock
from uuid import uuid4

import pytest
from alembic import command
from alembic.config import Config
from fastapi.testclient import TestClient
from sqlalchemy import Engine, func, select, text
from sqlalchemy.engine import make_url

from wsb.archive import archiver_station, lire_blob
from wsb.db import create_engine_utc
from wsb.ingestion import MAX_BODY, _charger_jetons, creer_app
from wsb.schema import raw_payloads
from wsb.station.enregistrement import enregistrer

TOKEN = "jeton-factice-pour-tests"
HASH = hashlib.sha256(TOKEN.encode()).hexdigest()
AUTH = {"Authorization": f"Bearer {TOKEN}"}


def lot(station: str = "sta-test") -> dict[str, object]:
    e = enregistrer(
        station_id=station,
        method="GET",
        path="/weatherstation/updateweatherstation.php",
        query=f"ID=test&dateutc=2026-11-04+12:00:00&nonce={uuid4()}",
        body=b"",
        recu_le=datetime(2026, 11, 4, 12, tzinfo=UTC),
        clock_synced=True,
        monotonic_ns=123,
        boot_id="boot-test",
    )
    r = asdict(e)
    del r["station_id"], r["hash_version"]
    return {"station_id": station, "hash_version": 1, "records": [r]}


@pytest.fixture
def client() -> Iterator[TestClient]:
    with TestClient(creer_app(engine=MagicMock(spec=Engine), jetons={"sta-test": [HASH]})) as c:
        yield c


@pytest.mark.parametrize(
    "headers", [{}, {"Authorization": "Bearer faux"}, {"Authorization": "Basic faux"}]
)
def test_auth_avant_lecture(client: TestClient, headers: dict[str, str]) -> None:
    assert client.post("/ingest/station", content="pas du JSON", headers=headers).status_code == 401


def test_station_non_autorisee(client: TestClient) -> None:
    assert client.post("/ingest/station", json=lot("autre"), headers=AUTH).status_code == 403


def test_version_inconnue(client: TestClient) -> None:
    data = lot()
    data["hash_version"] = 2
    assert client.post("/ingest/station", json=data, headers=AUTH).status_code == 422


@pytest.mark.parametrize("body", [b"{", b"{}", b"null", b"\xff"])
def test_lot_illisible(client: TestClient, body: bytes) -> None:
    assert client.post("/ingest/station", content=body, headers=AUTH).status_code == 400


def test_taille_limitee(client: TestClient) -> None:
    response = client.post("/ingest/station", content=b"x" * (MAX_BODY + 1), headers=AUTH)
    assert response.status_code == 413


@pytest.mark.parametrize("path", ["/", "/docs", "/redoc", "/openapi.json", "/ingest/station/"])
def test_aucune_autre_route(client: TestClient, path: str) -> None:
    assert client.get(path).status_code == 404


@pytest.mark.parametrize("config", [{}, {"../x": [HASH]}, {"sta-test": [TOKEN]}, {"sta-test": []}])
def test_configuration_jetons_invalide(tmp_path: Path, config: object) -> None:
    p = tmp_path / "tokens.json"
    p.write_text(json.dumps(config))
    with pytest.raises(ValueError):
        _charger_jetons(p)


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


@pytest.mark.db
def test_rejeu_durable(pg_client: tuple[TestClient, Engine, str], tmp_path: Path) -> None:
    c, engine, station = pg_client
    data = lot(station)
    first = c.post("/ingest/station", json=data, headers=AUTH)
    assert first.status_code == 200
    ack = first.json()["acked"]
    assert first.json()["accepted"] == ack
    second = c.post("/ingest/station", json=data, headers=AUTH)
    assert second.status_code == 200
    assert second.json()["already_known"] == ack
    assert second.json()["accepted"] == []
    # Connexion indépendante : la réponse ne précède pas le commit.
    with engine.connect() as conn:
        rows = conn.execute(
            select(raw_payloads).where(raw_payloads.c.source == f"station:{station}")
        ).all()
    assert len(rows) == 1
    assert rows[0].sha256 == ack[0]
    assert rows[0].quarantine_reason is None
    record = json.loads(lire_blob(rows[0].blob_path, tmp_path))
    assert record["station_id"] == station
    assert record["clock_synced"] is True


@pytest.mark.db
@pytest.mark.parametrize(
    ("field", "value", "reason"),
    [
        ("id", "0" * 64, "hash_mismatch"),
        ("received_at", "invalide", "invalid_record"),
        ("monotonic_ns", -1, "invalid_record"),
        ("query", "PASSWORD=valeur-a-masquer", "secret_masked"),
        ("extra", {"PASSWORD": "valeur-a-masquer"}, "invalid_record"),
    ],
)
def test_quarantaine_et_masquage(
    pg_client: tuple[TestClient, Engine, str],
    tmp_path: Path,
    field: str,
    value: object,
    reason: str,
) -> None:
    c, engine, station = pg_client
    data = lot(station)
    records = data["records"]
    assert isinstance(records, list)
    records[0][field] = value
    response = c.post("/ingest/station", json=data, headers=AUTH)
    assert response.status_code == 200
    assert response.json()["quarantined"] == [{"id": records[0]["id"], "reason": reason}]
    with engine.connect() as conn:
        row = conn.execute(
            select(raw_payloads).where(raw_payloads.c.source == f"station:{station}")
        ).one()
    assert row.quarantine_reason == reason
    assert b"valeur-a-masquer" not in lire_blob(row.blob_path, tmp_path)
    replay = c.post("/ingest/station", json=data, headers=AUTH)
    assert replay.json()["already_known"] == response.json()["acked"]


@pytest.mark.db
def test_echec_ecriture_pas_d_acquittement(
    pg_client: tuple[TestClient, Engine, str], monkeypatch: pytest.MonkeyPatch
) -> None:
    c, engine, station = pg_client
    from wsb import ingestion

    original = archiver_station
    calls = 0

    def panne(*args: object, **kwargs: object) -> bool:
        nonlocal calls
        calls += 1
        if calls == 2:
            raise OSError("disque plein")
        return original(*args, **kwargs)  # type: ignore[arg-type]

    monkeypatch.setattr(ingestion, "archiver_station", panne)
    data = lot(station)
    other = lot(station)["records"]
    assert isinstance(data["records"], list) and isinstance(other, list)
    data["records"].extend(other)
    response = c.post("/ingest/station", json=data, headers=AUTH)
    assert response.status_code == 503
    assert "acked" not in response.json()
    with engine.connect() as conn:
        assert (
            conn.scalar(
                select(func.count())
                .select_from(raw_payloads)
                .where(raw_payloads.c.source == f"station:{station}")
            )
            == 0
        )
    monkeypatch.setattr(ingestion, "archiver_station", original)
    assert len(c.post("/ingest/station", json=data, headers=AUTH).json()["acked"]) == 2


def test_rotation_et_limite_de_debit() -> None:
    ancien = hashlib.sha256(b"ancien-jeton-factice").hexdigest()
    with TestClient(
        creer_app(engine=MagicMock(spec=Engine), jetons={"sta-test": [ancien, HASH]})
    ) as c:
        data = lot()
        for _ in range(60):
            assert c.post("/ingest/station", json=data, headers=AUTH).status_code == 200
        response = c.post(
            "/ingest/station", json=data, headers={"Authorization": "Bearer ancien-jeton-factice"}
        )
        assert response.status_code == 429  # Rotation : le quota appartient à la station.
        assert response.headers["Retry-After"] == "60"


def test_limite_nombre_records(client: TestClient) -> None:
    data = lot()
    assert isinstance(data["records"], list)
    data["records"] *= 501
    assert client.post("/ingest/station", json=data, headers=AUTH).status_code == 400


def test_demarrage_charge_les_hash(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    path = tmp_path / "tokens.json"
    path.write_text(json.dumps({"sta-test": [HASH]}))
    monkeypatch.setenv("WSB_STATION_TOKENS_FILE", str(path))
    with TestClient(creer_app(engine=MagicMock(spec=Engine))) as c:
        assert c.post("/ingest/station", json=lot(), headers=AUTH).status_code == 200


@pytest.mark.db
def test_lots_concurrents_sans_doublon(pg_client: tuple[TestClient, Engine, str]) -> None:
    from concurrent.futures import ThreadPoolExecutor
    from threading import Barrier

    c, engine, station = pg_client
    data = lot(station)
    barriere = Barrier(2)

    def envoyer() -> dict[str, object]:
        barriere.wait(timeout=5)
        response = c.post("/ingest/station", json=data, headers=AUTH)
        assert response.status_code == 200
        result: dict[str, object] = response.json()
        return result

    with ThreadPoolExecutor(max_workers=2) as pool:
        futures = [pool.submit(envoyer) for _ in range(2)]
        resultats = [f.result(timeout=10) for f in futures]
    assert sorted(bool(r["accepted"]) for r in resultats) == [False, True]
    with engine.connect() as conn:
        assert conn.scalar(select(func.count()).select_from(raw_payloads)) == 1
