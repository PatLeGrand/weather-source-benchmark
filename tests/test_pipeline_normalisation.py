"""Rejeu atomique des dérivées, archive intacte et protections rétablies."""

import gzip
import json
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from sqlalchemy import Connection, insert, select, text
from sqlalchemy.exc import DBAPIError

from wsb import schema as s
from wsb.pipeline.normalisation import normaliser
from wsb.referentiel import load_referentiel
from wsb.registry import load_registry
from wsb.seed import seed


@pytest.mark.db
def test_job_replay_et_archive_intacte(conn: Connection, config_dir: Path, tmp_path: Path) -> None:
    seed(conn, load_referentiel(config_dir))
    debut = datetime(2026, 7, 1, tzinfo=UTC)
    for i in range(181):
        corps = json.dumps({"query": "tempf=500", "clock_synced": True}).encode()
        chemin = f"{i}.gz"
        (tmp_path / chemin).write_bytes(gzip.compress(corps))
        conn.execute(
            insert(s.raw_payloads).values(
                sha256=f"{i:064x}",
                body_sha256="b" * 64,
                hash_version=1,
                source="station:sta-test",
                fetched_at=debut + timedelta(minutes=i),
                url="/",
                http_status=200,
                body_bytes=len(corps),
                blob_path=chemin,
            )
        )
    registre = load_registry()
    brut = conn.execute(select(s.raw_payloads).order_by(s.raw_payloads.c.id)).all()
    blobs = {p.name: p.read_bytes() for p in tmp_path.glob("*.gz")}
    premier = normaliser(conn, registre, racine=tmp_path)
    assert premier.observations > 0
    assert premier.evenements > 0
    avant = (
        conn.execute(select(s.observations).order_by(s.observations.c.valid_time)).mappings().all()
    )
    assert normaliser(conn, registre, racine=tmp_path).observations == 0
    assert normaliser(conn, registre, racine=tmp_path).evenements == 0
    rejoue = normaliser(conn, registre, depuis=debut, racine=tmp_path)
    assert rejoue.observations == premier.observations
    apres = (
        conn.execute(select(s.observations).order_by(s.observations.c.valid_time)).mappings().all()
    )
    assert [{k: v for k, v in r.items() if k != "id"} for r in apres] == [
        {k: v for k, v in r.items() if k != "id"} for r in avant
    ]
    assert conn.execute(select(s.raw_payloads).order_by(s.raw_payloads.c.id)).all() == brut
    assert {p.name: p.read_bytes() for p in tmp_path.glob("*.gz")} == blobs
    with pytest.raises(DBAPIError), conn.begin_nested():
        conn.execute(text("DELETE FROM observations"))
    # Une reconstruction échouée annule aussi sa purge et restaure les triggers.
    with pytest.raises(FileNotFoundError), conn.begin_nested():
        normaliser(conn, registre, depuis=debut, racine=tmp_path / "absent")
    assert (
        conn.execute(select(s.observations).order_by(s.observations.c.valid_time)).mappings().all()
        == apres
    )
    with pytest.raises(DBAPIError), conn.begin_nested():
        conn.execute(text("DELETE FROM observations"))


@pytest.mark.db
def test_previsions_insertion_incrementale_et_replay(
    conn: Connection, config_dir: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from types import SimpleNamespace

    from wsb.pipeline import persistance_previsions
    from wsb.providers.base import ForecastPoint

    seed(conn, load_referentiel(config_dir))
    registre = load_registry()
    source = next(
        source
        for source in registre.sources()
        if source.variables_connues.get("temperature_2m") is not None
        and source.variables_connues["temperature_2m"].semantique == "instant"
    )
    lieu = conn.execute(select(s.locations.c.code)).scalar_one()
    debut = datetime(2026, 7, 1, tzinfo=UTC)
    point = ForecastPoint(
        source_id=source.id,
        location_id=lieu,
        variable="temperature_2m",
        issued_at=None,
        valid_time=debut,
        value=12.0,
        unite_source=source.variables_connues["temperature_2m"].unite_source,
    )
    appels: list[int] = []

    def parse(payload: object) -> list[ForecastPoint]:
        appels.append(1)
        return [point]

    monkeypatch.setattr(
        persistance_previsions, "adapter_for", lambda *args: SimpleNamespace(parse=parse)
    )
    (tmp_path / "prevision.gz").write_bytes(gzip.compress(b"{}"))
    conn.execute(
        insert(s.raw_payloads).values(
            sha256="f" * 64,
            body_sha256="b" * 64,
            hash_version=1,
            source=source.id,
            location=lieu,
            fetched_at=debut,
            url="https://example.test/",
            http_status=200,
            body_bytes=2,
            blob_path="prevision.gz",
        )
    )
    assert normaliser(conn, registre, racine=tmp_path).previsions == 1
    assert normaliser(conn, registre, racine=tmp_path).previsions == 0
    assert len(appels) == 1
    assert normaliser(conn, registre, depuis=debut, racine=tmp_path).previsions == 1
    assert len(appels) == 2
    assert len(conn.execute(select(s.forecast_runs)).all()) == 1
    assert conn.execute(select(s.forecasts.c.value)).scalar_one() == 12.0
