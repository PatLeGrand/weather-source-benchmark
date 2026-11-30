import math
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from sqlalchemy import Connection
from test_pipeline_metriques import _inserer_obs, _inserer_prev, _inserer_run, ids_metriques
from typer.testing import CliRunner

from wsb.cli import app
from wsb.pipeline.appariement import apparier
from wsb.pipeline.rapport import BANDEAU, resoudre_variable
from wsb.pipeline.skill import (
    LigneSkill,
    charger_persistance,
    construire_cellules,
    formater,
    ne_bat_pas_persistance,
    skill_mae_interdit,
    skill_score,
)

__all__ = ["ids_metriques"]  # fixture réutilisée

T = datetime(2026, 11, 1, 12, tzinfo=UTC)
H = timedelta(hours=1)


def test_skill_score_valeurs_reference() -> None:
    # f : [1, -2, 3] → MAE 2, RMSE sqrt(14/3) ; ref : [2, 2, -4] → MAE 8/3, RMSE sqrt(8).
    s = skill_score([(1.0, 2.0), (-2.0, 2.0), (3.0, -4.0)])
    assert s.n == 3
    assert s.mae == pytest.approx(2.0)
    assert s.mae_ref == pytest.approx(8 / 3)
    assert s.ss_mae == pytest.approx(0.25)
    assert s.rmse == pytest.approx(math.sqrt(14 / 3))
    assert s.rmse_ref == pytest.approx(math.sqrt(8))
    assert s.ss_rmse == pytest.approx(1 - math.sqrt(7 / 12))
    assert s.bat_reference


def test_skill_score_reference_parfaite() -> None:
    s = skill_score([(1.0, 0.0), (0.0, 0.0)])
    assert (s.ss_mae, s.ss_rmse, s.bat_reference) == (None, None, False)
    egal = skill_score([(0.0, 0.0)])
    assert (egal.ss_mae, egal.bat_reference) == (None, False)


def test_skill_score_vide() -> None:
    with pytest.raises(ValueError):
        skill_score([])


def test_cellules_et_signal_a_6h() -> None:
    lignes = [
        LigneSkill("A", "s1", "6-24", T, 3.0, 1.0),
        LigneSkill("A", "s1", "0-6", T, 2.0, 1.0),
        LigneSkill("A", "s1", "0-6", T + H, 0.0, 1.0),
        LigneSkill("A", "s2", "0-6", T, 0.5, 1.0),
    ]
    cellules = construire_cellules(lignes)
    assert [(c.station, c.lead_bin, c.score.n) for c in cellules] == [
        ("s1", "0-6", 2),
        ("s2", "0-6", 1),
        ("s1", "6-24", 1),
    ]
    # s1/0-6 : MAE 1 = MAE_ref 1 → SS 0, ne bat pas ; s2 : SS 0,5 ; 6-24 hors signal.
    assert cellules[0].score.ss_mae == 0.0
    assert [ne_bat_pas_persistance(c) for c in cellules] == [True, False, False]
    texte = formater(cellules, "temperature_2m", T, T + H, 2)
    assert texte.splitlines()[0] == BANDEAU
    assert "Paires écartées faute d'observation à l'émission : 2" in texte
    assert texte.count("NE BAT PAS LA PERSISTANCE") == 1


def test_precipitations_refusees() -> None:
    assert skill_mae_interdit("precipitation_1h")
    assert not skill_mae_interdit("temperature_2m")


def test_cli_since_invalide() -> None:
    result = CliRunner().invoke(app, ["skill", "--variable", "temperature", "--since", "1w"])
    assert result.exit_code == 2


@pytest.mark.db
def test_persistance_base(conn: Connection, ids_metriques: dict[str, Any]) -> None:
    var_id, code, circulaire = resoudre_variable(conn, "temperature")
    _inserer_obs(conn, ids_metriques, code, T - 2 * H, 6.0)
    _inserer_obs(conn, ids_metriques, code, T - H, 50.0, flags=("HORS_PLAGE",))
    _inserer_obs(conn, ids_metriques, code, T, 9.0)  # valid_time = issued_at : non disponible
    _inserer_obs(conn, ids_metriques, code, T + H, 10.0)
    _inserer_obs(conn, ids_metriques, code, T + 2 * H, 12.0)
    gfs = _inserer_run(conn, ids_metriques, "open-meteo/gfs_global", T)
    _inserer_prev(conn, ids_metriques, gfs, code, T + H, 11.0)
    _inserer_prev(conn, ids_metriques, gfs, code, T + 2 * H, 10.0)
    icon = _inserer_run(conn, ids_metriques, "open-meteo/icon_global", T)
    _inserer_prev(conn, ids_metriques, icon, code, T + H, 20.0)
    _inserer_prev(conn, ids_metriques, icon, code, T + 2 * H, 12.0)
    # Émis à T - 10 h : aucune observation dans [T - 13 h, T - 10 h[ → paire écartée.
    ancien = _inserer_run(conn, ids_metriques, "open-meteo/gfs_global", T - 10 * H)
    _inserer_prev(conn, ids_metriques, ancien, code, T + H, 10.0)
    apparier(conn)

    lignes, exclues = charger_persistance(conn, var_id, T, T + 3 * H, circulaire=circulaire)
    assert exclues == 1
    # Persistance = 6 (T - 2 h) : erreurs ref [-4, -6] pour les deux sources.
    assert sorted((li.source, li.error, li.error_ref) for li in lignes) == [
        ("open-meteo/gfs_global", -2.0, -6.0),
        ("open-meteo/gfs_global", 1.0, -4.0),
        ("open-meteo/icon_global", 0.0, -6.0),
        ("open-meteo/icon_global", 10.0, -4.0),
    ]
    cellules = {c.source: c for c in construire_cellules(lignes)}
    gfs_c, icon_c = cellules["open-meteo/gfs_global"], cellules["open-meteo/icon_global"]
    assert (gfs_c.lead_bin, gfs_c.score.n, gfs_c.score.mae, gfs_c.score.mae_ref) == (
        "0-6",
        2,
        1.5,
        5.0,
    )
    assert gfs_c.score.ss_mae == pytest.approx(0.7)
    assert icon_c.score.ss_mae == 0.0
    assert not ne_bat_pas_persistance(gfs_c)
    assert ne_bat_pas_persistance(icon_c)


def test_persistance_ignore_les_observations_avant_mise_en_service(
    conn: Connection, ids_metriques: dict[str, Any]
) -> None:
    from wsb.schema import stations

    var_id, code, circulaire = resoudre_variable(conn, "temperature")
    minuit = datetime.combine(T.date(), datetime.min.time(), UTC)
    _inserer_obs(conn, ids_metriques, code, minuit - H, 6.0)  # seule persistance possible
    _inserer_obs(conn, ids_metriques, code, minuit + 2 * H, 10.0)
    gfs = _inserer_run(conn, ids_metriques, "open-meteo/gfs_global", minuit + H)
    _inserer_prev(conn, ids_metriques, gfs, code, minuit + 2 * H, 11.0)
    conn.execute(stations.update().values(commissioned_on=minuit.date()))
    apparier(conn)
    fenetre = (minuit, minuit + 3 * H)
    assert charger_persistance(conn, var_id, *fenetre, circulaire=circulaire) == ([], 1)

    conn.execute(stations.update().values(commissioned_on=None))
    apparier(conn)
    assert charger_persistance(conn, var_id, *fenetre, circulaire=circulaire) == ([], 0)
