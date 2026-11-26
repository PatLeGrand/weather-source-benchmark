"""Bornes UTC et affichage de la complétude."""

import gzip
import json
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from unittest.mock import MagicMock

import pytest
from sqlalchemy import Connection, insert, select
from typer.testing import CliRunner

from wsb.cli import app
from wsb.completude import WU_ATTENDUS, bilan_journalier
from wsb.referentiel import load_referentiel
from wsb.schema import provider_calls, providers, raw_payloads
from wsb.seed import seed


def test_jour_utc_et_plafond() -> None:
    conn = MagicMock()
    conn.execute.return_value.mappings.return_value = [
        {"recus": 1110, "attendus": 86400 / 78},
        {"recus": 0, "attendus": 4},
    ]
    bilans = bilan_journalier(conn, date(2026, 11, 1))
    assert [b["pourcentage"] for b in bilans] == [100, 0]
    params = conn.execute.call_args.args[1]
    assert params["debut"] == datetime(2026, 11, 1, tzinfo=UTC)
    assert params["fin"] == datetime(2026, 11, 2, tzinfo=UTC)


def test_status_date_invalide() -> None:
    result = CliRunner().invoke(app, ["status", "--jour", "invalide"])
    assert result.exit_code == 2
    assert "YYYY-MM-DD" in result.output


@pytest.mark.db
def test_archives_et_creneaux(conn: Connection, config_dir: Path) -> None:
    seed(conn, load_referentiel(config_dir))
    debut = datetime(2026, 11, 1, tzinfo=UTC)
    provider_id = conn.execute(
        select(providers.c.id).where(providers.c.code == "open-meteo")
    ).scalar_one()
    for i, (source, lieu, heure, quarantaine, statut) in enumerate(
        [
            ("station:sta-test", None, 1, None, 200),
            ("station:sta-test", None, 2, "invalid_record", 200),
            ("station:sta-test", None, 24, None, 200),
            ("open-meteo/ecmwf_ifs025", "sta-test", 1, None, 200),
            ("open-meteo/ecmwf_ifs025", "sta-test", 1, None, 200),
            ("open-meteo/ecmwf_ifs025", "sta-test", 2, None, 500),
        ]
    ):
        conn.execute(
            insert(raw_payloads).values(
                sha256=f"{i + 123456:064x}",
                hash_version=1,
                source=source,
                location=lieu,
                fetched_at=debut + timedelta(hours=heure),
                ingested_at=debut + timedelta(days=2),
                url="https://example.test",
                http_status=statut,
                body_bytes=0,
                body_sha256="0" * 64,
                blob_path=f"completude-test-{i}",
                quarantine_reason=quarantaine,
            )
        )
    conn.execute(insert(provider_calls).values(provider_id=provider_id, called_at=debut))
    bilans = bilan_journalier(conn, debut.date())
    station = next(b for b in bilans if b["source"] == "station:sta-test")
    assert station["recus"] == 1
    assert station["derniere_reception"] == debut + timedelta(hours=1)
    fournisseur = next(
        b for b in bilans if b["source"] == "open-meteo/ecmwf_ifs025" and b["lieu"] == "sta-test"
    )
    assert fournisseur["recus"] == 1
    assert fournisseur["appels"] == 1


def test_status_affichage(monkeypatch: pytest.MonkeyPatch) -> None:
    engine = MagicMock()
    monkeypatch.setattr("wsb.db.create_engine_utc", lambda: engine)
    calcul = MagicMock(
        return_value=[
            {
                "type": "station",
                "source": "sta-test",
                "lieu": None,
                "recus": 0,
                "attendus": 86400 / 78,
                "pourcentage": 0,
                "derniere_reception": None,
                "appels": None,
            },
            {
                "type": "fournisseur",
                "source": "test/modele",
                "lieu": "lieu-test",
                "recus": 4,
                "attendus": 4,
                "pourcentage": 100,
                "derniere_reception": None,
                "appels": 4,
            },
        ]
    )
    monkeypatch.setattr("wsb.completude.bilan_journalier", calcul)
    result = CliRunner().invoke(app, ["status", "--jour", "2026-11-01"])
    assert result.exit_code == 0
    assert calcul.call_args.args[1] == date(2026, 11, 1)
    assert "station sta-test :" in result.output
    fournisseur = next(
        ligne for ligne in result.output.splitlines() if ligne.startswith("fournisseur")
    )
    assert "dernière réception : —" in fournisseur
    assert "appels HTTP fournisseur (global) : 4" in fournisseur
    engine.dispose.assert_called_once()


def _payload_wu(
    conn: Connection, racine: Path, i: int, fetched_at: datetime, releves: list[datetime]
) -> None:
    chemin = f"wu-pws/sta-test/completude-{i}.json.gz"
    (racine / chemin).parent.mkdir(parents=True, exist_ok=True)
    corps = {"observations": [{"obsTimeUtc": f"{t:%Y-%m-%dT%H:%M:%SZ}"} for t in releves]}
    (racine / chemin).write_bytes(gzip.compress(json.dumps(corps).encode()))
    conn.execute(
        insert(raw_payloads).values(
            sha256=f"{i + 654321:064x}",
            hash_version=1,
            source="wu-pws/sta-test",
            fetched_at=fetched_at,
            url="https://example.test",
            http_status=200,
            body_bytes=0,
            body_sha256="0" * 64,
            blob_path=chemin,
        )
    )


@pytest.mark.db
def test_station_wu_compte_les_releves_5_min(
    conn: Connection, config_dir: Path, tmp_path: Path
) -> None:
    """Relevés distincts du jour UTC, rattrapage `history/all` compris, sur 288 attendus."""
    seed(conn, load_referentiel(config_dir))
    debut = datetime(2026, 11, 20, tzinfo=UTC)
    m = timedelta(minutes=5)
    matin = [debut + 9 * timedelta(hours=1) + k * m for k in range(11)]  # 09:00 → 09:50
    recu = debut + timedelta(hours=10)
    # La veille et l'intervalle encore ouvert (< 5 min avant la réception) ne comptent pas.
    _payload_wu(conn, tmp_path, 1, recu, [debut - m, *matin, recu - timedelta(minutes=2)])
    # Rattrapage du lendemain : un doublon, un relevé nouveau, un relevé du jour suivant.
    _payload_wu(
        conn,
        tmp_path,
        2,
        debut + timedelta(days=2),
        [matin[0], debut + 15 * timedelta(hours=1), debut + timedelta(days=1, hours=1)],
    )
    station = next(
        b for b in bilan_journalier(conn, debut.date(), racine=tmp_path) if b["type"] == "station"
    )
    assert station["source"] == "wu-pws/sta-test"
    assert (station["recus"], station["attendus"]) == (12, WU_ATTENDUS)
    assert station["pourcentage"] == pytest.approx(100 * 12 / 288)
    assert station["derniere_reception"] == recu


@pytest.mark.db
def test_station_wu_blob_illisible_ignore(
    conn: Connection, config_dir: Path, tmp_path: Path
) -> None:
    seed(conn, load_referentiel(config_dir))
    debut = datetime(2026, 11, 20, tzinfo=UTC)
    _payload_wu(conn, tmp_path, 1, debut + timedelta(hours=2), [debut + timedelta(hours=1)])
    _payload_wu(conn, tmp_path, 2, debut + timedelta(hours=3), [debut + timedelta(hours=2)])
    (tmp_path / "wu-pws/sta-test/completude-2.json.gz").write_bytes(b"tronque")
    _payload_wu(conn, tmp_path, 3, debut + timedelta(hours=4), [debut + timedelta(hours=3)])
    (tmp_path / "wu-pws/sta-test/completude-3.json.gz").unlink()
    station = next(
        b for b in bilan_journalier(conn, debut.date(), racine=tmp_path) if b["type"] == "station"
    )
    assert station["recus"] == 1
