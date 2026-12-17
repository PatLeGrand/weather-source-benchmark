import math
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from sqlalchemy import Connection, select
from test_pipeline_metriques import _inserer_obs, _inserer_prev, _inserer_run, ids_metriques
from typer.testing import CliRunner

from wsb.cli import app
from wsb.pipeline.appariement import apparier
from wsb.pipeline.rapport import (
    BANDEAU,
    RETARD_ARRET,
    Ligne,
    charger_lignes,
    construire_rapport,
    exclure_arretees,
    formater,
    formater_modeles,
    intersection,
    modeles_sources,
    note_arretees,
    parser_duree,
    plancher_applicable,
    resoudre_variable,
    sources_arretees,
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


def test_sources_arretees_par_rapport_a_la_plus_recente() -> None:
    dernieres = {"A": T, "B": T - RETARD_ARRET, "C": T - RETARD_ARRET - H}
    assert sources_arretees(dernieres) == {"C"}  # B pile à la limite : gardée
    assert sources_arretees({}) == set()
    # Toutes anciennes mais au même rythme : aucune n'est arrêtée par rapport aux autres.
    assert sources_arretees({"A": T - 30 * RETARD_ARRET, "B": T - 30 * RETARD_ARRET}) == set()


def test_exclure_arretees_par_tranche_avant_intersection() -> None:
    vieux = T - RETARD_ARRET - H
    lignes = [
        Ligne("A", "0-6", 1, T, 1.0),
        Ligne("B", "0-6", 1, T, 2.0),
        Ligne("C", "0-6", 1, vieux, 0.0),
        # Dans 6-24, C est la seule source : jamais arrêtée par rapport à elle-même.
        Ligne("C", "6-24", 1, vieux, 5.0),
    ]
    gardees, exclues = exclure_arretees(lignes)
    assert [(li.source, li.lead_bin) for li in gardees] == [
        ("A", "0-6"),
        ("B", "0-6"),
        ("C", "6-24"),
    ]
    assert exclues == {"0-6": {"C": vieux}}
    # Sans exclusion, C (sans instant commun) viderait l'intersection de la tranche 0-6.
    assert [li.source for li in intersection(lignes) if li.lead_bin == "0-6"] == []
    assert [li.source for li in intersection(gardees) if li.lead_bin == "0-6"] == ["A", "B"]
    assert note_arretees(exclues["0-6"]) == (
        f"sources arrêtées exclues : C (dernière paire {vieux:%Y-%m-%d})"
    )
    assert note_arretees({}) is None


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
def test_modeles_sources_depuis_le_registre(
    conn: Connection, ids_metriques: dict[str, Any]
) -> None:
    modeles = modeles_sources(conn)
    assert modeles["open-meteo/gem_regional"] == modeles["environnement-canada/rdps"]
    assert modeles["open-meteo/gem_regional"] == "cmc-gem-rdps"
    assert modeles["open-meteo/gfs_global"] == "ncep-gfs"
    assert modeles["openweathermap/forecast5"] is None
    assert modeles["weatherapi/forecast"] is None


def test_formater_modeles_partages_et_inconnus() -> None:
    modeles = {"ec/rdps": "cmc-gem-rdps", "om/rdps": "cmc-gem-rdps", "om/gfs": "ncep-gfs"}
    lignes = formater_modeles(["om/gfs", "owm/f5", "om/rdps", "ec/rdps", "om/gfs"], modeles)
    assert lignes == [
        "Modèles sous-jacents (des sources du même modèle ne sont pas des avis indépendants) :",
        "  cmc-gem-rdps (partagé) : ec/rdps, om/rdps",
        "  ncep-gfs : om/gfs",
        "  modèle inconnu : owm/f5",
    ]  # owm/f5 absent du mapping : traité comme inconnu
    debut = datetime(2026, 11, 1, tzinfo=UTC)
    rapport = construire_rapport([Ligne("om/gfs", "0-6", 1, debut, 1.0)])
    texte = formater(rapport, "temperature_2m", debut, debut, modeles=modeles)
    assert "  ncep-gfs : om/gfs" in texte
    assert "Modèles sous-jacents" not in formater(rapport, "temperature_2m", debut, debut)


@pytest.mark.db
def test_stations_sans_mise_en_service(conn: Connection, ids_metriques: dict[str, Any]) -> None:
    from wsb.schema import stations

    assert stations_sans_mise_en_service(conn) == []
    conn.execute(stations.update().values(commissioned_on=None))
    codes = conn.execute(stations.select().where(stations.c.active)).all()
    assert stations_sans_mise_en_service(conn) == sorted(r.code for r in codes)


def _version(
    conn: Connection, ids: dict[str, Any], variable: str, debut: datetime, f: float
) -> None:
    from wsb.schema import uncertainty_floors

    conn.execute(
        uncertainty_floors.insert().values(
            station_id=ids["station"],
            variable_id=ids["variables"][variable],
            valid_from=debut,
            floor=f,
            sensor_component=f,
            sensor_source="defaut",
            representativeness=0.0,
            justification="test",
        )
    )


@pytest.mark.db
def test_plancher_applicable_par_periode(conn: Connection, ids_metriques: dict[str, Any]) -> None:
    ids, lieu = ids_metriques, {ids_metriques["location"]}
    temp = ids["variables"]["temperature_2m"]
    j = timedelta(days=1)
    assert plancher_applicable(conn, temp, lieu, T, T + j) is None  # aucune version
    # Trois versions : 0,5 dès T, 1,0 dès T+10 j, 0,8 dès T+20 j.
    _version(conn, ids, "temperature_2m", T, 0.5)
    _version(conn, ids, "temperature_2m", T + 10 * j, 1.0)
    _version(conn, ids, "temperature_2m", T + 20 * j, 0.8)
    # Dans une seule version.
    assert plancher_applicable(conn, temp, lieu, T + 2 * j, T + 9 * j) == 0.5
    assert plancher_applicable(conn, temp, lieu, T + 11 * j, T + 19 * j) == 1.0
    assert plancher_applicable(conn, temp, lieu, T + 21 * j, T + 30 * j) == 0.8
    # Avant la première : la première vaut aussi pour le passé.
    assert plancher_applicable(conn, temp, lieu, T - 30 * j, T - 20 * j) == 0.5
    # À cheval : la plus grande, par prudence.
    assert plancher_applicable(conn, temp, lieu, T + 15 * j, T + 25 * j) == 1.0
    # Bornes (incluses, comme les paires `valid_time <= fin`) : une version qui commence à
    # `fin` compte ; celle qui finit à `debut` ne compte plus.
    assert plancher_applicable(conn, temp, lieu, T + 2 * j, T + 10 * j) == 1.0
    assert plancher_applicable(conn, temp, lieu, T + 20 * j, T + 25 * j) == 0.8
    # Autre variable, autre lieu, aucun lieu : rien.
    assert plancher_applicable(conn, ids["variables"]["wind_speed_10m"], lieu, T, T + j) is None
    assert plancher_applicable(conn, temp, {-1}, T, T + j) is None
    assert plancher_applicable(conn, temp, set(), T, T + j) is None
    with pytest.raises(ValueError, match="fuseau"):
        plancher_applicable(conn, temp, lieu, T.replace(tzinfo=None), T + j)

    # Seconde station, à un autre lieu, dont la seule version (2,0) date de T+15 j.
    from wsb.schema import locations, stations

    loc = conn.execute(select(locations).where(locations.c.id == ids["location"])).one()
    lieu2 = conn.execute(
        locations.insert()
        .values(code="sta-test-2", name="Seconde", lat=loc.lat, lon=loc.lon, zone_id=loc.zone_id)
        .returning(locations.c.id)
    ).scalar_one()
    sta2 = conn.execute(
        stations.insert()
        .values(code="sta-test-2", location_id=lieu2, brand="X", model="Y")
        .returning(stations.c.id)
    ).scalar_one()
    _version(conn, {**ids, "station": sta2}, "temperature_2m", T + 15 * j, 2.0)
    # Bornes indépendantes par station : la première station n'est pas coupée par la seconde.
    assert plancher_applicable(conn, temp, lieu, T + 11 * j, T + 19 * j) == 1.0
    # Première version de la seconde station étendue au passé ; maximum sur les deux.
    assert plancher_applicable(conn, temp, {lieu2}, T + 2 * j, T + 9 * j) == 2.0
    assert plancher_applicable(conn, temp, lieu | {lieu2}, T + 2 * j, T + 9 * j) == 2.0
