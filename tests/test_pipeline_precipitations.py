import json
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
from sqlalchemy import Connection, insert
from test_pipeline_metriques import _inserer_run, ids_metriques
from typer.testing import CliRunner

from wsb import schema as s
from wsb.cli import app
from wsb.pipeline.appariement import apparier
from wsb.pipeline.precipitations import (
    VARIABLE,
    Contingence,
    Ligne,
    charger_lignes,
    construire,
    contingence,
    formater,
)
from wsb.pipeline.rapport import BANDEAU

__all__ = ["ids_metriques"]  # fixture réutilisée

T = datetime(2026, 11, 1, 12, tzinfo=UTC)
H = timedelta(hours=1)
CAS = Path(__file__).parents[1] / ".claude/skills/weather-verification/assets/cas_de_test.json"

# Paires (prévision, observation) en mm, tables calculées à la main par seuil.
PAIRES = [(1.0, 1.0), (2.0, 5.0), (0.9, 1.0), (1.0, 0.5), (0.0, 0.0), (0.0, 0.2)]


def test_valeurs_reference_partagees() -> None:
    for cas in json.loads(CAS.read_text())["contingence"]:
        t = Contingence(cas["h"], cas["m"], cas["fa"], cas["cn"])
        att = cas["attendu"]
        assert t.n == att["n"]
        assert t.pod == pytest.approx(att["pod"])
        assert t.far == pytest.approx(att["far"])
        assert t.csi == pytest.approx(att["csi"])
        assert t.ets == pytest.approx(att["ets"])


@pytest.mark.parametrize(
    ("seuil", "table", "pod", "far", "csi", "ets"),
    [
        # Seuil inclusif : 1.0 >= 1.0 est un événement. He = 3 * 3 / 6 = 1,5.
        (1.0, Contingence(2, 1, 1, 2), 2 / 3, 1 / 3, 0.5, 0.2),
        # He = 5 * 4 / 6 = 10/3 ; ETS = (4 - 10/3) / (5 - 10/3) = 0,4.
        (0.2, Contingence(4, 1, 0, 1), 0.8, 0.0, 0.8, 0.4),
        # Aucun événement prévu : FAR non défini, He = 0.
        (5.0, Contingence(0, 1, 0, 5), 0.0, None, 0.0, 0.0),
        # Aucun événement observé ni prévu : tout est non défini.
        (10.0, Contingence(0, 0, 0, 6), None, None, None, None),
    ],
)
def test_contingence_par_seuil(
    seuil: float,
    table: Contingence,
    pod: float | None,
    far: float | None,
    csi: float | None,
    ets: float | None,
) -> None:
    t = contingence(PAIRES, seuil)
    assert t == table
    for obtenu, attendu in ((t.pod, pod), (t.far, far), (t.csi, csi), (t.ets, ets)):
        assert obtenu == (None if attendu is None else pytest.approx(attendu))


def test_cas_degeneres() -> None:
    vide = contingence([], 1.0)
    assert (vide.n, vide.pod, vide.far, vide.csi, vide.ets) == (0, None, None, None, None)
    # Toutes les heures pluvieuses et prévues : H = He = N, ETS non défini (0/0).
    parfait = contingence([(1.0, 1.0), (2.0, 3.0)], 1.0)
    assert (parfait.pod, parfait.far, parfait.csi, parfait.ets) == (1.0, 0.0, 1.0, None)
    # Minimum de l'ETS : H = 0, M = FA = 1, CN = 0, He = 0,5 → -1/3.
    assert contingence([(0.0, 1.0), (1.0, 0.0)], 1.0).ets == pytest.approx(-1 / 3)


def test_construire_intersection_et_cellules() -> None:
    lignes = [
        Ligne("sta", "a/x", "0-6", T, 1.0, 1.0),
        Ligne("sta", "b/y", "0-6", T, 0.0, 1.0),
        Ligne("sta", "a/x", "0-6", T + H, 2.0, 0.0),  # absent pour b : exclu
        Ligne("sta", "a/x", "6-24", T + H, 2.0, 0.0),  # seule source de sa tranche
    ]
    cellules = construire(lignes, seuils=(1.0,))
    assert [(c.source, c.lead_bin, c.table) for c in cellules] == [
        ("a/x", "0-6", Contingence(1, 0, 0, 0)),
        ("b/y", "0-6", Contingence(0, 1, 0, 0)),
        ("a/x", "6-24", Contingence(0, 0, 1, 0)),
    ]
    texte = formater(cellules, T, T + H)
    assert texte.splitlines()[0] == BANDEAU
    assert "n/d" in texte


def test_cli_since_invalide() -> None:
    assert CliRunner().invoke(app, ["precip", "--since", "1w"]).exit_code == 2


def _mesure(
    conn: Connection, table: Any, valeurs: dict[str, Any], vt: datetime, v: float, debut: datetime
) -> None:
    conn.execute(
        insert(table).values(valid_time=vt, value=v, window_start=debut, window_end=vt, **valeurs)
    )


@pytest.mark.db
def test_bout_en_bout_base(conn: Connection, ids_metriques: dict[str, Any]) -> None:
    var = ids_metriques["variables"][VARIABLE]
    commun = {"variable_id": var, "payload_id": ids_metriques["payload"]}
    obs = {"station_id": ids_metriques["station"], **commun}
    for vt, o in ((T, 1.0), (T + H, 0.0), (T + 2 * H, 6.0)):
        _mesure(conn, s.observations, obs, vt, o, vt - H)
    run = _inserer_run(conn, ids_metriques, "open-meteo/gfs_global", T - 2 * H)
    prev = {"run_id": run, **commun}
    _mesure(conn, s.forecasts, prev, T, 1.0, T - H)
    _mesure(conn, s.forecasts, prev, T + H, 0.2, T)
    # Cumul tri-horaire ]T-1h, T+2h] : fenêtre décalée, jamais appariée.
    _mesure(conn, s.forecasts, prev, T + 2 * H, 6.0, T - H)
    apparier(conn)

    lignes = charger_lignes(conn, T - H, T + 3 * H)
    assert [(li.valid_time, li.prevision, li.observation) for li in lignes] == [
        (T, 1.0, 1.0),
        (T + H, 0.2, 0.0),
    ]
    tables = {c.seuil: c.table for c in construire(lignes)}
    assert tables[0.2] == Contingence(1, 0, 1, 0)
    assert tables[1.0] == Contingence(1, 0, 0, 1)
    assert tables[10.0] == Contingence(0, 0, 0, 2)
