"""Probabilité de pluie multi-modèles et Brier en CLI (#223).

Valeurs de référence calculées à la main dans les commentaires.
"""

from dataclasses import replace
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from sqlalchemy import Connection, insert
from test_pipeline_metriques import _inserer_run, ids_metriques
from typer.testing import CliRunner

from wsb import schema as s
from wsb.cli import app
from wsb.pipeline import precipitations as pr
from wsb.pipeline.appariement import apparier
from wsb.pipeline.multimodeles import (
    MODELES_MIN,
    SOURCE,
    Ensemble,
    LigneModele,
    charger_lignes_modeles,
    formater,
    probabilites,
)

__all__ = ["ids_metriques"]  # fixture réutilisée

T = datetime(2026, 11, 1, 12, tzinfo=UTC)
H = timedelta(hours=1)
GFS, ICON, RDPS = "ncep-gfs", "dwd-icon", "cmc-gem-rdps"


def _l(
    source: str, modele: str, i: int, run_h: int, prev: float, obs: float, lbin: str = "0-6"
) -> LigneModele:
    """Paire à `T + i h`, run émis `run_h` heures avant l'heure valide."""
    vt = T + i * H
    return LigneModele("S1", source, modele, lbin, vt, vt - run_h * H, prev, obs)


LIGNES = [
    # t0, obs 1,5 mm. GFS : deux runs, le plus récent (2 h) prévoit 2,0.
    _l("om/gfs", GFS, 0, 5, 0.0, 1.5),
    _l("om/gfs", GFS, 0, 2, 2.0, 1.5),
    _l("om/icon", ICON, 0, 2, 0.5, 1.5),
    # RDPS servi par deux fournisseurs, même run : un seul membre, plus petit code source
    # (« geomet/rdps » < « om/gem_regional ») → 6,0.
    _l("om/gem_regional", RDPS, 0, 2, 0.1, 1.5),
    _l("geomet/rdps", RDPS, 0, 2, 6.0, 1.5),
    # t1 : RDPS manquant → heure écartée.
    _l("om/gfs", GFS, 1, 2, 3.0, 0.0),
    _l("om/icon", ICON, 1, 2, 3.0, 0.0),
    # t2, obs 0 : membres 0 ; 0 ; 0,3.
    _l("om/gfs", GFS, 2, 2, 0.0, 0.0),
    _l("om/icon", ICON, 2, 2, 0.0, 0.0),
    _l("om/gem_regional", RDPS, 2, 2, 0.3, 0.0),
    # Tranche 6-24 : deux modèles seulement (< MODELES_MIN) → non retenue.
    _l("om/gfs", GFS, 0, 8, 1.0, 1.5, "6-24"),
    _l("om/icon", ICON, 0, 8, 1.0, 1.5, "6-24"),
]


def test_probabilites_reference() -> None:
    sortie, ensembles = probabilites(LIGNES)
    p = {(li.valid_time, li.seuil): li.probabilite for li in sortie}
    # t0 : membres 2,0 ; 0,5 ; 6,0 (m = 3).
    assert p[(T, 0.2)] == 1.0
    assert p[(T, 1.0)] == pytest.approx(2 / 3)
    assert p[(T, 5.0)] == pytest.approx(1 / 3)
    assert p[(T, 10.0)] == 0.0
    # t2 : un seul membre >= 0,2 (0,3).
    assert p[(T + 2 * H, 0.2)] == pytest.approx(1 / 3)
    assert p[(T + 2 * H, 1.0)] == 0.0
    assert {t for t, _ in p} == {T, T + 2 * H}  # t1 écartée
    assert {li.source for li in sortie} == {SOURCE}
    assert {li.lead_bin for li in sortie} == {"0-6"}
    assert {(li.valid_time, li.observation) for li in sortie} == {(T, 1.5), (T + 2 * H, 0.0)}

    assert ensembles == [
        Ensemble("S1", "0-6", (RDPS, ICON, GFS), 2, 1),
        Ensemble("S1", "6-24", (ICON, GFS), 0, 1),
    ]
    assert [e.retenu for e in ensembles] == [True, False]
    assert MODELES_MIN == 3


def test_dernier_run_l_emporte_sur_le_code_source() -> None:
    # Le run plus récent gagne même si sa source a le plus grand code.
    lignes = [
        _l("a/rdps", RDPS, 0, 6, 0.0, 0.0),
        _l("z/rdps", RDPS, 0, 1, 9.0, 0.0),
        _l("om/gfs", GFS, 0, 1, 0.0, 0.0),
        _l("om/icon", ICON, 0, 1, 0.0, 0.0),
    ]
    sortie, _ = probabilites(lignes)
    assert {li.seuil: li.probabilite for li in sortie}[5.0] == pytest.approx(1 / 3)


def test_brier_multimodeles_reference() -> None:
    sortie, _ = probabilites(LIGNES)
    cellules, exclusions = pr.construire_brier(sortie, {("S1", "0-6", "om/gfs")})
    score = {c.seuil: c.score for c in cellules}
    # Seuil 1 mm : t0 p = 2/3, o = 1 ; t2 p = 0, o = 0 → BS = (1/3)² / 2 = 1/18.
    # ō = 1/2, BS_clim = 1/4 → BSS = 1 - (1/18) / (1/4) = 7/9.
    assert score[1.0].n == 2
    assert score[1.0].brier == pytest.approx(1 / 18)
    assert score[1.0].bss == pytest.approx(7 / 9)
    assert score[1.0].statut_ic == "insufficient_data"
    assert exclusions == [pr.Exclusion("S1", "om/gfs", "0-6", None, pr.MOTIF_SANS_PROBABILITE)]


def test_modele_peu_present_n_ecarte_pas_les_autres_heures() -> None:
    # Dix heures avec GFS, ICON, RDPS ; un quatrième modèle seulement aux deux dernières
    # (couverture 2/10 < 50 %) : il n'est pas membre, les dix heures sont gardées avec m = 3.
    ecmwf = "ecmwf-ifs"
    lignes = [
        _l(src, mod, i, 2, 1.0, 1.0)
        for i in range(10)
        for src, mod in (("om/gfs", GFS), ("om/icon", ICON), ("geomet/rdps", RDPS))
    ] + [_l("om/ecmwf", ecmwf, i, 2, 0.0, 1.0) for i in (8, 9)]
    sortie, (ens,) = probabilites(lignes, seuils=[1.0])
    assert (ens.modeles, ens.heures_retenues, ens.heures_ecartees) == (
        tuple(sorted((GFS, ICON, RDPS))),
        10,
        0,
    )
    assert ens.couverture_insuffisante == (ecmwf,)
    assert {li.probabilite for li in sortie} == {1.0}  # 3 membres sur 3, le 4e ne vote pas
    texte = formater([], [], [ens], T, T + 9 * H)
    assert f"non membres (couverture < 50%) : {ecmwf}" in texte


def test_bss_masque_sans_ic_du_brier() -> None:
    # Brier en insufficient_data (N = 2) : le BSS (7/9 = 0,778) n'est pas affiché.
    sortie, ensembles = probabilites(LIGNES)
    cellules, _ = pr.construire_brier(sortie, set())
    (cellule,) = [c for c in cellules if c.seuil == 1.0]
    assert cellule.score.bss == pytest.approx(7 / 9)  # calculé, mais pas affiché
    texte = formater(cellules, [], ensembles, T - 24 * H, T)
    (ligne,) = [li for li in texte.splitlines() if li.startswith("S1") and " 1  " in li]
    assert ligne.split()[-2:] == ["insufficient_data", "n/d"]


def test_entrees_invalides() -> None:
    with pytest.raises(ValueError, match="fuseau"):
        probabilites([replace(LIGNES[0], issued_at=datetime(2026, 11, 1))])  # noqa: DTZ001
    with pytest.raises(ValueError, match="non finie"):
        probabilites([replace(LIGNES[0], prevision=float("nan"))])
    autre_obs = [*LIGNES[:2], replace(LIGNES[2], observation=9.9), *LIGNES[3:]]
    with pytest.raises(ValueError, match="observations différentes"):
        probabilites(autre_obs)


def test_formater() -> None:
    sortie, ensembles = probabilites(LIGNES)
    cellules, exclusions = pr.construire_brier(sortie, {("S1", "0-6", "weatherapi/forecast")})
    texte = formater(cellules, exclusions, ensembles, T - 24 * H, T)
    assert "aucun classement" in texte
    assert f"S1 0-6 : 3 modèles ({RDPS}, {ICON}, {GFS}), 2 h retenues, 1 h écartées" in texte
    assert "non retenu (moins de 3 modèles)" in texte
    assert "insufficient_data" in texte
    assert "0.0556" in texte  # Brier 1/18 au seuil 1 mm
    assert "sans probabilité de précipitation : weatherapi/forecast" in texte
    assert "1.0: 1.00 -> 1.00 (n 1)" in texte  # fiabilité au seuil 0,2 mm, t0


def test_formater_encodable_cp1252() -> None:
    # Sortie redirigée sous Windows : stdout en cp1252, « → » ou « ō » feraient échouer la CLI.
    sortie, ensembles = probabilites(LIGNES)
    cellules, exclusions = pr.construire_brier(sortie, {("S1", "0-6", "weatherapi/forecast")})
    formater(cellules, exclusions, ensembles, T - 24 * H, T).encode("cp1252")


def test_formater_vide() -> None:
    texte = formater([], [], [], T - H, T)
    assert "aucune source à modèle identifié" in texte
    assert "aucun score" in texte


def _mesure(conn: Connection, table: Any, valeurs: dict[str, Any], vt: datetime, v: float) -> None:
    conn.execute(
        insert(table).values(valid_time=vt, value=v, window_start=vt - H, window_end=vt, **valeurs)
    )


@pytest.mark.db
def test_bout_en_bout_base(conn: Connection, ids_metriques: dict[str, Any]) -> None:
    var = ids_metriques["variables"][pr.VARIABLE]
    commun = {"variable_id": var, "payload_id": ids_metriques["payload"]}
    _mesure(conn, s.observations, {"station_id": ids_metriques["station"], **commun}, T, 1.5)
    for source, valeur in (
        ("open-meteo/gfs_global", 2.0),
        ("open-meteo/icon_global", 0.5),
        ("open-meteo/gem_regional", 6.0),
        ("environnement-canada/rdps", 0.1),  # même modèle que gem_regional, run plus ancien
        ("weatherapi/forecast", 9.0),  # modèle non identifié : pas un membre
    ):
        heures = 3 if source.startswith("environnement") else 2
        run = _inserer_run(conn, ids_metriques, source, T - heures * H)
        _mesure(conn, s.forecasts, {"run_id": run, **commun}, T, valeur)
    apparier(conn)

    lignes = charger_lignes_modeles(conn, T - H, T + H)
    assert sorted((li.source, li.modele) for li in lignes) == [
        ("environnement-canada/rdps", RDPS),
        ("open-meteo/gem_regional", RDPS),
        ("open-meteo/gfs_global", GFS),
        ("open-meteo/icon_global", ICON),
    ]
    sortie, _ = probabilites(lignes)
    # RDPS : le run d'Open-Meteo (2 h) est plus récent que celui de GeoMet (3 h) → 6,0.
    assert {li.seuil: li.probabilite for li in sortie}[5.0] == pytest.approx(1 / 3)


def test_cli_brier_since_invalide() -> None:
    assert CliRunner().invoke(app, ["precip", "--since", "1w", "--brier"]).exit_code == 2
