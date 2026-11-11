"""Bornes UTC et affichage de la complétude."""

from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from unittest.mock import MagicMock

import pytest
from sqlalchemy import Connection, insert, select
from typer.testing import CliRunner

from wsb.cli import app
from wsb.completude import bilan_journalier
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
    station = next(b for b in bilans if b["source"] == "sta-test")
    assert station["recus"] == 1
    assert station["derniere_reception"] == debut + timedelta(hours=1)
    fournisseur = next(
        b for b in bilans if b["source"] == "open-meteo/ecmwf_ifs025" and b["lieu"] == "sta-test"
    )
    assert fournisseur["recus"] == 1
    assert fournisseur["appels"] == 1
