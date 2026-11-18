"""Persistance des prévisions depuis l'archive brute, sur un payload Open-Meteo réel."""

import gzip
import json
from collections import Counter
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from sqlalchemy import Connection, func, insert, select
from typer.testing import CliRunner

from wsb import schema as s
from wsb.cli import app
from wsb.pipeline import persistance_previsions as pp
from wsb.pipeline.persistance_previsions import normaliser_previsions
from wsb.referentiel import load_referentiel
from wsb.registry import load_registry
from wsb.seed import seed

FIXTURES = Path(__file__).parent / "fixtures" / "open_meteo_real"
RUN = datetime(2026, 11, 3, tzinfo=UTC)
# gem_regional, run 2026-11-03T00Z, 84 h : 8 variables, l'heure 0 n'est gardée que pour les
# 6 variables instantanées (rafales et précipitation portent sur l'heure précédente).
ATTENDUES = 84 * 8 - 2


def _payload(conn: Connection, racine: Path, n: int, source: str, corps: bytes, **kw: Any) -> int:
    (racine / f"{n}.gz").write_bytes(gzip.compress(corps))
    valeurs = {
        "sha256": f"{n:064x}",
        "body_sha256": "b" * 64,
        "hash_version": 1,
        "source": source,
        "location": "sta-test",
        "fetched_at": datetime(2026, 11, 4, 16, 41, tzinfo=UTC),
        "url": "https://example.test/",
        "http_status": 200,
        "body_bytes": len(corps),
        "blob_path": f"{n}.gz",
        **kw,
    }
    return int(
        conn.execute(
            insert(s.raw_payloads).values(valeurs).returning(s.raw_payloads.c.id)
        ).scalar_one()
    )


@pytest.mark.db
def test_payload_reel_insere_une_fois(conn: Connection, config_dir: Path, tmp_path: Path) -> None:
    seed(conn, load_referentiel(config_dir))
    registre = load_registry()
    entree = next(
        e
        for e in json.loads((FIXTURES / "manifest.json").read_text())
        if e["model"] == "gem_regional"
    )
    bon = _payload(
        conn,
        tmp_path,
        1,
        "open-meteo/gem_regional",
        (FIXTURES / "gem_regional.json").read_bytes(),
        url=entree["url"],
        fetched_at=datetime.fromisoformat(entree["fetched_at"]),
    )
    # Payload non conforme : compté en échec, sans bloquer les autres.
    _payload(conn, tmp_path, 2, "open-meteo/gem_global", b"{}")
    # Réponse en erreur : jamais normalisée.
    _payload(conn, tmp_path, 3, "open-meteo/gem_global", b"{}", http_status=500)
    brut = conn.execute(select(s.raw_payloads).order_by(s.raw_payloads.c.id)).all()

    b = normaliser_previsions(conn, registre, racine=tmp_path)
    assert (b.payloads, b.runs, b.previsions) == (1, 1, ATTENDUES)
    assert b.echecs == Counter({"open-meteo/gem_global : PayloadError": 1})

    run = conn.execute(select(s.forecast_runs)).one()
    assert run.issued_at == RUN
    assert run.issued_at.utcoffset() == timedelta(0)
    assert run.payload_id == bon
    assert conn.execute(select(func.count()).select_from(s.forecasts)).scalar_one() == ATTENDUES
    temperature = conn.execute(
        select(s.forecasts)
        .join(s.variables, s.variables.c.id == s.forecasts.c.variable_id)
        .where(
            s.variables.c.code == "temperature_2m",
            s.forecasts.c.valid_time == RUN + timedelta(hours=3),
        )
    ).one()
    assert temperature.value == 15.0
    assert temperature.lead_time_hours == 3.0
    assert temperature.valid_time.utcoffset() == timedelta(0)
    assert (temperature.run_id, temperature.payload_id) == (run.id, bon)

    # Rejouer ne duplique rien ; seul le payload en échec est retenté.
    b2 = normaliser_previsions(conn, registre, racine=tmp_path)
    assert (b2.payloads, b2.runs, b2.previsions) == (0, 0, 0)
    assert b2.echecs.total() == 1
    assert conn.execute(select(func.count()).select_from(s.forecasts)).scalar_one() == ATTENDUES
    assert conn.execute(select(s.raw_payloads).order_by(s.raw_payloads.c.id)).all() == brut


def test_cli_avance_par_lots(monkeypatch: pytest.MonkeyPatch) -> None:
    appels: list[int] = []
    lots = [
        pp.Bilan(payloads=2, runs=1, previsions=10, dernier_id=5),
        pp.Bilan(previsions=0, echecs=Counter({"x/y : PayloadError": 1}), dernier_id=9),
        pp.Bilan(),
    ]

    class Transaction:
        def __enter__(self) -> None:
            return None

        def __exit__(self, *args: object) -> None:
            return None

    def normaliser(_conn: object, _registre: object, *, apres_id: int, lot: int) -> pp.Bilan:
        appels.append(apres_id)
        return lots[len(appels) - 1]

    monkeypatch.setattr(pp, "normaliser_previsions", normaliser)
    monkeypatch.setattr(
        "wsb.db.create_engine_utc",
        lambda: SimpleNamespace(begin=Transaction, dispose=lambda: None),
    )
    resultat = CliRunner().invoke(app, ["normalize-forecasts", "--lot", "2"])
    assert appels == [0, 5, 9]
    assert resultat.exit_code == 1
    assert "2 payloads normalisés, 1 runs, 10 prévisions, 1 payloads en échec" in resultat.output


@pytest.mark.db
def test_blob_corrompu_isole_et_replay_strict(
    conn: Connection, config_dir: Path, tmp_path: Path
) -> None:
    seed(conn, load_referentiel(config_dir))
    registre = load_registry()
    corrompu = _payload(conn, tmp_path, 1, "open-meteo/gem_global", b"{}")
    contenu = bytearray((tmp_path / "1.gz").read_bytes())
    contenu[10:12] = b"\xff\xff"  # bloc deflate invalide : zlib.error
    (tmp_path / "1.gz").write_bytes(bytes(contenu))
    b = normaliser_previsions(conn, registre, racine=tmp_path)
    assert b.payloads == 0
    assert b.echecs == Counter({"open-meteo/gem_global : error": 1})
    assert b.dernier_id == corrompu

    # Replay : une source archivée hors registre fait tout échouer, rien n'est perdu.
    _payload(conn, tmp_path, 2, "ancien/modele", b"{}")
    with pytest.raises(KeyError), conn.begin_nested():
        normaliser_previsions(conn, registre, depuis=RUN, racine=tmp_path, apres_id=corrompu)
