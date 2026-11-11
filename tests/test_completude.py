"""Bornes UTC et affichage de la complétude."""

from datetime import UTC, date, datetime
from unittest.mock import MagicMock

from typer.testing import CliRunner

from wsb.cli import app
from wsb.completude import bilan_journalier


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
