import math
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from sqlalchemy import Connection
from test_pipeline_metriques import _inserer_obs, _inserer_prev, _inserer_run, ids_metriques
from typer.testing import CliRunner

from wsb.cli import app
from wsb.pipeline.appariement import apparier
from wsb.pipeline.rapport import (
    BANDEAU,
    Ligne,
    charger_lignes,
    construire_rapport,
    formater,
    intersection,
    parser_duree,
    resoudre_variable,
    stations_sans_mise_en_service,
)

__all__ = ["ids_metriques"]  # fixture réutilisée

T = datetime(2026, 11, 1, 12, tzinfo=UTC)
H = timedelta(hours=1)

# A et B dans la tranche 0-6 : B manque t2 et la location 2 ; A a deux prévisions à t0.
LIGNES = [
    Ligne("A", "0-6", 1, T, 1.0),
    Ligne("A", "0-6", 1, T, 3.0),
    Ligne("A", "0-6", 1, T + H, -2.0),
    Ligne("A", "0-6", 1, T + 2 * H, 9.0),
    Ligne("A", "0-6", 2, T, 7.0),
    Ligne("B", "0-6", 1, T, 2.0),
    Ligne("B", "0-6", 1, T + H, 2.0),
    Ligne("A", "6-24", 1, T + 2 * H, 4.0),
]


def test_intersection_par_tranche() -> None:
    gardees = intersection(LIGNES)
    assert [li.error for li in gardees] == [1.0, 3.0, -2.0, 2.0, 2.0, 4.0]


def test_valeurs_reference() -> None:
    rapport = {(r.source, r.lead_bin): r for r in construire_rapport(LIGNES)}
    assert list(rapport) == [("A", "0-6"), ("B", "0-6"), ("A", "6-24")]
    a = rapport[("A", "0-6")]
    # Erreurs retenues [1, 3, -2] : ME = 2/3, MAE = 2, RMSE = sqrt(14/3).
    assert a.metriques.n == 3
    assert a.metriques.me == pytest.approx(2 / 3)
    assert a.metriques.mae == pytest.approx(2.0)
    assert a.metriques.rmse == pytest.approx(math.sqrt(14 / 3))
    assert (a.debut, a.fin) == (T, T + H)
    b = rapport[("B", "0-6")].metriques
    assert (b.n, b.me, b.mae, b.rmse) == (2, 2.0, 2.0, 2.0)
    assert rapport[("A", "6-24")].metriques.n == 1


def test_formater_bandeau_et_colonnes() -> None:
    texte = formater(construire_rapport(LIGNES), "temperature_2m", T - 30 * 24 * H, T)
    lignes = texte.splitlines()
    assert lignes[0] == BANDEAU == "Sans intervalle de confiance : aucune conclusion de classement"
    assert lignes[3].split()[:6] == ["fournisseur/modèle", "lead_bin", "N", "MAE", "ME", "RMSE"]
    assert lignes[5].split()[:6] == ["A", "0-6", "3", "2.000", "+0.667", "2.160"]
    vide = formater([], "temperature_2m", T, T)
    assert vide.splitlines()[0] == BANDEAU


def test_parser_duree() -> None:
    assert parser_duree("30d") == timedelta(days=30)
    assert parser_duree("12h") == timedelta(hours=12)
    for invalide in ("0d", "30", "-1d", "1w"):
        with pytest.raises(ValueError):
            parser_duree(invalide)


def test_cli_since_invalide() -> None:
    result = CliRunner().invoke(app, ["report", "--variable", "temperature", "--since", "1w"])
    assert result.exit_code == 2


@pytest.mark.db
def test_bout_en_bout_base(conn: Connection, ids_metriques: dict[str, Any]) -> None:
    var_id, code, circulaire = resoudre_variable(conn, "temperature")
    assert (code, circulaire) == ("temperature_2m", False)
    obs = {T: 10.0, T + H: 12.0, T + 2 * H: 14.0}
    prev = {
        "open-meteo/gfs_global": {T: 11.0, T + H: 10.0, T + 2 * H: 20.0},
        "open-meteo/icon_global": {T: 10.5, T + H: 13.0},  # absent à T + 2h
    }
    for vt, o in obs.items():
        _inserer_obs(conn, ids_metriques, code, vt, o)
    for source, valeurs in prev.items():
        for vt, f in valeurs.items():
            run = _inserer_run(conn, ids_metriques, source, vt - 2 * H)
            _inserer_prev(conn, ids_metriques, run, code, vt, f)
    apparier(conn)

    lignes = charger_lignes(conn, var_id, T - H, T + 3 * H, circulaire=circulaire)
    rapport = {r.source: r.metriques for r in construire_rapport(lignes)}
    # gfs sur l'intersection {T, T+1h} : erreurs [1, -2] ; icon : [0.5, 1].
    gfs, icon = rapport["open-meteo/gfs_global"], rapport["open-meteo/icon_global"]
    assert (gfs.n, gfs.me, gfs.mae) == (2, -0.5, 1.5)
    assert gfs.rmse == pytest.approx(math.sqrt(2.5))
    assert (icon.n, icon.me, icon.mae) == (2, 0.75, 0.75)
    assert icon.rmse == pytest.approx(math.sqrt(0.625))


def test_station_sans_mise_en_service_annoncee() -> None:
    texte = formater([], "temperature_2m", T, T, sans_mise_en_service=["sta-01"])
    assert (
        "Station sta-01 : insufficient_data (date de mise en service non renseignée, "
        "aucune paire exploitable)"
    ) in texte.splitlines()
    assert "insufficient_data" not in formater([], "temperature_2m", T, T)


@pytest.mark.db
def test_stations_sans_mise_en_service(conn: Connection, ids_metriques: dict[str, Any]) -> None:
    from wsb.schema import stations

    assert stations_sans_mise_en_service(conn) == []
    conn.execute(stations.update().values(commissioned_on=None))
    codes = conn.execute(stations.select().where(stations.c.active)).all()
    assert stations_sans_mise_en_service(conn) == sorted(r.code for r in codes)
