"""Bornes UTC et affichage de la complétude."""

import gzip
import json
from datetime import UTC, date, datetime, time, timedelta
from pathlib import Path
from typing import Any
from unittest.mock import MagicMock

import pytest
from sqlalchemy import Connection, insert, select, text
from typer.testing import CliRunner

from wsb.cli import app
from wsb.completude import (
    WU_ATTENDUS,
    WU_RATTRAPAGE,
    bilan_journalier,
    jours_recalcules,
    stocker_jour,
)
from wsb.ordonnancement import JOBS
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
    conn: Connection,
    racine: Path,
    i: int,
    fetched_at: datetime,
    releves: list[datetime],
    station: str = "sta-test",
) -> None:
    chemin = f"wu-pws/{station}/completude-{i}.json.gz"
    (racine / chemin).parent.mkdir(parents=True, exist_ok=True)
    corps = {"observations": [{"obsTimeUtc": f"{t:%Y-%m-%dT%H:%M:%SZ}"} for t in releves]}
    (racine / chemin).write_bytes(gzip.compress(json.dumps(corps).encode()))
    conn.execute(
        insert(raw_payloads).values(
            sha256=f"{i + 654321:064x}",
            hash_version=1,
            source=f"wu-pws/{station}",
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
def test_station_wu_jour_utc_de_changement_d_heure(
    conn: Connection, config_dir: Path, tmp_path: Path
) -> None:
    """Rattrapage WU par jour local (25 h le 2026-11-01), complétude par jour UTC (#214)."""
    seed(conn, load_referentiel(config_dir))
    m = timedelta(minutes=5)

    def releves(debut: datetime, fin: datetime) -> list[datetime]:
        return [debut + k * m for k in range((fin - debut) // m)]

    veille = releves(datetime(2026, 10, 31, 4, tzinfo=UTC), datetime(2026, 11, 1, 4, tzinfo=UTC))
    jour = releves(datetime(2026, 11, 1, 4, tzinfo=UTC), datetime(2026, 11, 2, 5, tzinfo=UTC))
    assert (len(veille), len(jour)) == (288, 300)  # 24 h EDT, puis 25 h
    recu = datetime(2026, 11, 2, 6, tzinfo=UTC)
    _payload_wu(conn, tmp_path, 1, recu, veille)
    _payload_wu(conn, tmp_path, 2, recu + m, jour)
    station = next(
        b
        for b in bilan_journalier(conn, date(2026, 11, 1), racine=tmp_path)
        if b["type"] == "station"
    )
    assert (station["recus"], station["pourcentage"]) == (288, 100)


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


CLES = ("type", "source", "lieu", "recus", "attendus", "pourcentage")


def _vue(conn: Connection, jour: date) -> list[dict[str, Any]]:
    conn.execute(text("RESET ROLE"))  # `wsb_app` n'a pas accès au schéma `grafana`
    return [
        dict(r)
        for r in conn.execute(
            text(
                "SELECT * FROM grafana.completude WHERE jour = :jour "
                "ORDER BY type DESC, source, lieu NULLS FIRST"
            ),
            {"jour": jour},
        ).mappings()
    ]


@pytest.mark.db
def test_vue_grafana_egale_bilan_journalier(
    conn: Connection, config_dir: Path, tmp_path: Path
) -> None:
    """Station WU, console et fournisseurs : la vue reprend `bilan_journalier` à l'identique."""
    station_wu = (config_dir / "stations" / "sta-test.yaml").read_text(encoding="utf-8")
    (config_dir / "stations" / "sta-wu.yaml").write_text(
        station_wu.replace("id: sta-test", "id: sta-wu"), encoding="utf-8"
    )
    seed(conn, load_referentiel(config_dir))
    debut = datetime(2026, 11, 20, tzinfo=UTC)
    jour = debut.date()
    # Console de sta-test : 2 réceptions valides, 1 en quarantaine, 1 le lendemain.
    # Fournisseur : 2 créneaux couverts à sta-test, 1 réponse en erreur à sta-wu.
    for i, (source, lieu, minutes, quarantaine, statut) in enumerate(
        [
            ("station:sta-test", None, 60, None, 200),
            ("station:sta-test", None, 61, None, 200),
            ("station:sta-test", None, 62, "invalid_record", 200),
            ("station:sta-test", None, 24 * 60 + 1, None, 200),
            ("open-meteo/ecmwf_ifs025", "sta-test", 60, None, 200),
            ("open-meteo/ecmwf_ifs025", "sta-test", 13 * 60, None, 200),
            ("open-meteo/ecmwf_ifs025", "sta-wu", 60, None, 500),
        ]
    ):
        conn.execute(
            insert(raw_payloads).values(
                sha256=f"{i + 180000:064x}",
                hash_version=1,
                source=source,
                location=lieu,
                fetched_at=debut + timedelta(minutes=minutes),
                url="https://example.test",
                http_status=statut,
                body_bytes=0,
                body_sha256="0" * 64,
                blob_path=f"completude-vue-{i}",
                quarantine_reason=quarantaine,
            )
        )
    # Station WU : 12 relevés du jour, dont un arrivé par rattrapage 5 jours plus tard.
    m = timedelta(minutes=5)
    matin = [debut + timedelta(hours=9) + k * m for k in range(11)]
    _payload_wu(conn, tmp_path, 1, debut + timedelta(hours=10), matin, station="sta-wu")
    _payload_wu(
        conn, tmp_path, 2, debut + timedelta(days=5), [debut + timedelta(hours=15)], "sta-wu"
    )

    # Écrit avec le compte des jobs (`wsb_app`), comme le job `completude` en production.
    conn.execute(text("SET LOCAL ROLE wsb_app"))
    # Même ordre que la vue : stations puis fournisseurs, par source et lieu.
    attendus = sorted(
        bilan_journalier(conn, jour, racine=tmp_path),
        key=lambda b: (b["type"] != "station", b["source"], b["lieu"] or ""),
    )
    assert len({b["type"] for b in attendus}) == 2
    assert stocker_jour(conn, jour, racine=tmp_path) == len(attendus)
    vue = _vue(conn, jour)
    assert [{k: v[k] for k in CLES} for v in vue] == [
        {k: (float(b[k]) if k == "attendus" else b[k]) for k in CLES} for b in attendus
    ]
    assert {v["debut"] for v in vue} == {debut}
    # Valeurs connues, indépendantes du calcul.
    par_cle = {(v["source"], v["lieu"]): v for v in vue}
    assert par_cle["station:sta-test", None]["recus"] == 2
    assert par_cle["station:sta-test", None]["attendus"] == pytest.approx(86400 / 78)
    assert par_cle["wu-pws/sta-wu", None]["recus"] == 12
    assert par_cle["wu-pws/sta-wu", None]["pourcentage"] == pytest.approx(100 * 12 / 288)
    om = "open-meteo/ecmwf_ifs025"
    assert (par_cle[om, "sta-test"]["recus"], par_cle[om, "sta-wu"]["recus"]) == (2, 0)

    # Idempotent : un recalcul remplace les lignes du jour sans en ajouter.
    conn.execute(text("SET LOCAL ROLE wsb_app"))
    assert stocker_jour(conn, jour, racine=tmp_path) == len(attendus)
    assert [{k: v[k] for k in CLES} for v in _vue(conn, jour)] == [
        {k: v[k] for k in CLES} for v in vue
    ]


def test_jours_recalcules_couvrent_le_rattrapage_wu() -> None:
    jours = list(jours_recalcules(datetime(2026, 12, 2, 1, 10, tzinfo=UTC)))
    assert jours[0] == date(2026, 12, 1)
    assert jours[-1] == date(2026, 11, 23)
    # Le plus ancien jour ne lit plus de nouvelle réponse après minuit le jour du job.
    fin_lecture = datetime.combine(jours[-1], time(), UTC) + timedelta(days=1) + WU_RATTRAPAGE
    assert fin_lecture == datetime(2026, 12, 2, tzinfo=UTC)
    with pytest.raises(ValueError, match="fuseau"):
        list(jours_recalcules(datetime(2026, 12, 2)))  # noqa: DTZ001


def test_job_completude(monkeypatch: pytest.MonkeyPatch) -> None:
    calcul = MagicMock(return_value=42)
    monkeypatch.setattr("wsb.completude.recalculer", calcul)
    detail = JOBS["completude"](MagicMock(), datetime(2026, 12, 2, 1, 10, tzinfo=UTC))
    assert detail == "42 bilans du 2026-11-23 au 2026-12-01 UTC"
    assert len(calcul.call_args.args[1]) == 9


@pytest.mark.parametrize(
    ("options", "message"),
    [
        (["--since", "x"], "YYYY-MM-DD"),
        (["--since", "2026-11-01", "--until", "x"], "YYYY-MM-DD"),
        (["--since", "2026-11-03", "--until", "2026-11-01"], "précéder"),
        (["--since", "2026-11-01", "--until", "2999-01-01"], "pas encore close"),
    ],
)
def test_completude_cli_refuse(options: list[str], message: str) -> None:
    result = CliRunner().invoke(app, ["completude", *options])
    assert result.exit_code == 2
    assert message in result.output


def test_completude_cli_periode(monkeypatch: pytest.MonkeyPatch) -> None:
    engine = MagicMock()
    monkeypatch.setattr("wsb.db.create_engine_utc", lambda: engine)
    calcul = MagicMock(return_value=30)
    monkeypatch.setattr("wsb.completude.recalculer", calcul)
    result = CliRunner().invoke(
        app, ["completude", "--since", "2026-11-01", "--until", "2026-11-03"]
    )
    assert result.exit_code == 0, result.output
    assert calcul.call_args.args[1] == [date(2026, 11, 1), date(2026, 11, 2), date(2026, 11, 3)]
    assert "30 bilans stockés, 3 jours du 2026-11-01 au 2026-11-03 UTC" in result.output
    engine.dispose.assert_called_once()
