"""Moteur de métriques MVP (#61) : validation sur cas de référence et agrégation en base."""

import json
import math
from contextlib import nullcontext
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

import pytest
from alembic import command
from alembic.config import Config
from conftest import analyser
from sqlalchemy import Connection, insert, select, text

from wsb import schema as s
from wsb.pipeline.appariement import apparier
from wsb.pipeline.metriques import (
    ALGORITHME,
    agreger_periode,
    bornes_fenetre,
    calculer_et_stocker,
    calculer_fenetre,
    calculer_metriques,
    calculer_metriques_paires,
    erreur_circulaire,
    erreur_paire,
    strate_heure,
    strate_precipitation,
    strate_saison,
    strate_vent,
    strates,
)
from wsb.pipeline.qc import ALGORITHME as QC_ALGORITHME
from wsb.referentiel import load_referentiel
from wsb.seed import seed

CAS_DE_TEST_PATH = (
    Path(__file__).resolve().parents[1]
    / ".claude"
    / "skills"
    / "weather-verification"
    / "assets"
    / "cas_de_test.json"
)

T = datetime(2026, 11, 1, 12, tzinfo=UTC)
H = timedelta(hours=1)


def _charger_cas() -> list[dict[str, Any]]:
    data = json.loads(CAS_DE_TEST_PATH.read_text(encoding="utf-8"))
    assert data["version"] == 1
    assert data["convention_erreur"] == "f - o"
    assert data["convention_sigma"] == "ddof=0"
    cas: list[dict[str, Any]] = data["cas"]
    return cas


CAS_REFERENCE = _charger_cas()


@pytest.mark.parametrize("cas", CAS_REFERENCE, ids=[c["id"] for c in CAS_REFERENCE])
def test_valeurs_reference_cas_de_test(cas: dict[str, Any]) -> None:
    circulaire = bool(cas["circulaire"])
    paires_fo = [(float(p["f"]), float(p["o"])) for p in cas["paires"]]
    attendu = cas["attendu"]

    erreurs = [erreur_paire(f, o, circulaire=circulaire) for f, o in paires_fo]
    assert erreurs == pytest.approx(attendu["erreurs"], rel=1e-12, abs=1e-12)

    m = calculer_metriques_paires(paires_fo, circulaire=circulaire)
    assert m.n == attendu["n"]
    assert m.me == pytest.approx(attendu["me"], rel=1e-12, abs=1e-12)
    assert m.mae == pytest.approx(attendu["mae"], rel=1e-12, abs=1e-12)
    assert m.rmse == pytest.approx(attendu["rmse"], rel=1e-12, abs=1e-12)
    assert m.sigma == pytest.approx(attendu["sigma"], rel=1e-12, abs=1e-12)
    assert m.mae_debiaisee == pytest.approx(attendu["mae_debiaisee"], rel=1e-12, abs=1e-12)
    assert m.statut == "sans_ic"
    assert m.ic_mae is None
    # Identité pythagoricienne exacte pour ddof=0 : RMSE^2 = ME^2 + sigma^2
    assert m.rmse**2 == pytest.approx(m.me**2 + m.sigma**2, rel=1e-12, abs=1e-12)


def test_erreur_circulaire_bornes() -> None:
    assert erreur_circulaire(10.0, 350.0) == pytest.approx(20.0)
    assert erreur_circulaire(350.0, 10.0) == pytest.approx(-20.0)
    assert erreur_circulaire(180.0, 0.0) == pytest.approx(-180.0)
    assert erreur_circulaire(0.0, 180.0) == pytest.approx(-180.0)
    assert erreur_circulaire(360.0, 0.0) == pytest.approx(0.0)


def test_calculer_metriques_erreurs_invalides() -> None:
    with pytest.raises(ValueError, match="N = 0"):
        calculer_metriques([])
    with pytest.raises(ValueError, match="finies"):
        calculer_metriques([1.0, math.nan])
    with pytest.raises(ValueError, match="finies"):
        calculer_metriques([math.inf])


@pytest.fixture
def ids_metriques(conn: Connection, config_dir: Path) -> dict[str, Any]:
    seed(conn, load_referentiel(config_dir))
    loc_id = conn.execute(select(s.locations.c.id)).scalar_one()
    station_id = conn.execute(select(s.stations.c.id)).scalar_one()
    payload_id = conn.execute(
        insert(s.raw_payloads)
        .values(
            sha256="c" * 64,
            body_sha256="d" * 64,
            hash_version=1,
            source="station:sta-test",
            fetched_at=T,
            url="/",
            http_status=200,
            body_bytes=0,
            blob_path="test/metriques",
        )
        .returning(s.raw_payloads.c.id)
    ).scalar_one()
    vars_par_code = dict(conn.execute(select(s.variables.c.code, s.variables.c.id)).all())
    pm_rows = conn.execute(
        select(
            s.provider_models.c.id,
            s.providers.c.code.label("provider"),
            s.provider_models.c.code.label("provider_model"),
            s.models.c.code.label("model"),
        )
        .select_from(s.provider_models)
        .join(s.providers, s.providers.c.id == s.provider_models.c.provider_id)
        .outerjoin(s.models, s.models.c.id == s.provider_models.c.model_id)
        .order_by(s.provider_models.c.id)
    ).all()
    sources = {f"{r.provider}/{r.provider_model}": r for r in pm_rows}
    return {
        "variables": vars_par_code,
        "station": station_id,
        "location": loc_id,
        "payload": payload_id,
        "sources": sources,
    }


def _inserer_run(
    conn: Connection,
    ids: dict[str, Any],
    source_key: str,
    issued_at: datetime | None,
    *,
    fetched_at: datetime | None = None,
) -> int:
    pm_id = ids["sources"][source_key].id
    return int(
        conn.execute(
            insert(s.forecast_runs)
            .values(
                provider_model_id=pm_id,
                location_id=ids["location"],
                issued_at=issued_at,
                fetched_at=fetched_at or issued_at or T,
                payload_id=ids["payload"],
            )
            .returning(s.forecast_runs.c.id)
        ).scalar_one()
    )


def _inserer_obs(
    conn: Connection,
    ids: dict[str, Any],
    variable: str,
    valid_time: datetime,
    value: float,
    *,
    flags: tuple[str, ...] = (),
) -> int:
    return int(
        conn.execute(
            insert(s.observations)
            .values(
                station_id=ids["station"],
                variable_id=ids["variables"][variable],
                valid_time=valid_time,
                value=value,
                qc_flags=list(flags),
                payload_id=ids["payload"],
            )
            .returning(s.observations.c.id)
        ).scalar_one()
    )


def _inserer_prev(
    conn: Connection,
    ids: dict[str, Any],
    run_id: int,
    variable: str,
    valid_time: datetime,
    value: float,
) -> int:
    return int(
        conn.execute(
            insert(s.forecasts)
            .values(
                run_id=run_id,
                variable_id=ids["variables"][variable],
                valid_time=valid_time,
                value=value,
                payload_id=ids["payload"],
            )
            .returning(s.forecasts.c.id)
        ).scalar_one()
    )


@pytest.mark.db
def test_agregation_base_et_valeurs_reference(
    conn: Connection, ids_metriques: dict[str, Any]
) -> None:
    # Rejoue les 4 cas de `cas_de_test.json` via `apparier` -> `calculer_et_stocker`
    # sur deux sources distinctes et deux tranches d'échéance (`0-6` et `6-24`).
    Affectations = [
        ("temperature_biais_et_dispersion", "open-meteo/gfs_global", 2, "0-6"),
        ("pression_biais_constant_pur", "open-meteo/icon_global", 12, "6-24"),
        ("vent_direction_passage_nord_symetrique", "open-meteo/gfs_global", 3, "0-6"),
        ("vent_direction_biais_et_antipodal", "openweathermap/forecast5", 18, "6-24"),
    ]
    cas_par_id = {c["id"]: c for c in CAS_REFERENCE}

    pas_base = 0
    for cas_id, source_key, lead_h, _tranche in Affectations:
        cas = cas_par_id[cas_id]
        var = cas["variable"]
        for idx, paire in enumerate(cas["paires"]):
            vt = T + (pas_base + idx) * H
            issued = vt - lead_h * H
            # Si l'observation à (variable, vt) n'existe pas encore, on la crée.
            deja = conn.execute(
                select(s.observations.c.id).where(
                    s.observations.c.station_id == ids_metriques["station"],
                    s.observations.c.variable_id == ids_metriques["variables"][var],
                    s.observations.c.valid_time == vt,
                )
            ).scalar_one_or_none()
            if deja is None:
                _inserer_obs(conn, ids_metriques, var, vt, float(paire["o"]))
            r_id = _inserer_run(
                conn, ids_metriques, source_key, issued, fetched_at=issued + timedelta(minutes=5)
            )
            _inserer_prev(conn, ids_metriques, r_id, var, vt, float(paire["f"]))
        pas_base += 10

    # Observation invalide QC (`HORS_PLAGE`) et snapshot sans `issued_at` : exclus des agrégats.
    vt_exclu = T + 100 * H
    _inserer_obs(conn, ids_metriques, "temperature_2m", vt_exclu, 55.0, flags=("HORS_PLAGE",))
    r_exclu = _inserer_run(conn, ids_metriques, "open-meteo/gfs_global", vt_exclu - 2 * H)
    _inserer_prev(conn, ids_metriques, r_exclu, "temperature_2m", vt_exclu, 10.0)

    vt_snap = T + 101 * H
    _inserer_obs(conn, ids_metriques, "temperature_2m", vt_snap, 10.0)
    r_snap = _inserer_run(conn, ids_metriques, "openweathermap/forecast5", None, fetched_at=vt_snap)
    _inserer_prev(conn, ids_metriques, r_snap, "temperature_2m", vt_snap, 15.0)

    apparier(conn)

    debut_periode = T
    fin_periode = T + 50 * H
    bilan = calculer_et_stocker(conn, period_start=debut_periode, period_end=fin_periode)
    assert (bilan.cellules, bilan.inserees, bilan.modifiees, bilan.supprimees) == (4, 4, 0, 0)

    # Idempotence : relancer sans changement ne modifie aucune ligne.
    bilan_bis = calculer_et_stocker(conn, period_start=debut_periode, period_end=fin_periode)
    assert (bilan_bis.cellules, bilan_bis.inserees, bilan_bis.modifiees, bilan_bis.supprimees) == (
        4,
        0,
        0,
        0,
    )

    cellules = {
        (f"{c.provider}/{c.provider_model}", c.variable, c.lead_bin): c
        for c in agreger_periode(conn, period_start=debut_periode, period_end=fin_periode)
    }
    assert len(cellules) == 4

    for cas_id, source_key, _lead_h, tranche in Affectations:
        cas = cas_par_id[cas_id]
        att = cas["attendu"]
        c = cellules[(source_key, cas["variable"], tranche)]
        src_info = ids_metriques["sources"][source_key]
        assert c.model == src_info.model
        assert c.period_start == debut_periode
        assert c.period_end == fin_periode
        assert c.metriques.n == att["n"]
        assert c.metriques.me == pytest.approx(att["me"], rel=1e-12, abs=1e-12)
        assert c.metriques.mae == pytest.approx(att["mae"], rel=1e-12, abs=1e-12)
        assert c.metriques.rmse == pytest.approx(att["rmse"], rel=1e-12, abs=1e-12)
        assert c.metriques.sigma == pytest.approx(att["sigma"], rel=1e-12, abs=1e-12)
        assert c.metriques.mae_debiaisee == pytest.approx(
            att["mae_debiaisee"], rel=1e-12, abs=1e-12
        )
        assert c.metriques.statut == "sans_ic"
        assert c.metriques.ic_mae is None
        assert (c.strate_type, c.strate) == ("toutes", "toutes")

    en_base = conn.execute(
        select(s.metric_aggregates).where(s.metric_aggregates.c.algorithm_version == ALGORITHME)
    ).all()
    assert len(en_base) == 4
    for row in en_base:
        assert (row.fenetre, row.strate_type, row.statut) == ("jour", "toutes", "sans_ic")
        assert row.mae_ci_low is None


@pytest.mark.db
def test_rafraichissement_et_purge_apres_qc(
    conn: Connection, ids_metriques: dict[str, Any]
) -> None:
    obs1 = _inserer_obs(conn, ids_metriques, "temperature_2m", T, 10.0)
    obs2 = _inserer_obs(conn, ids_metriques, "temperature_2m", T + H, 10.0)
    r1 = _inserer_run(conn, ids_metriques, "open-meteo/gfs_global", T - 2 * H)
    _inserer_prev(conn, ids_metriques, r1, "temperature_2m", T, 12.0)
    _inserer_prev(conn, ids_metriques, r1, "temperature_2m", T + H, 14.0)

    apparier(conn)
    b1 = calculer_et_stocker(conn, period_start=T, period_end=T + H)
    assert (b1.cellules, b1.inserees, b1.modifiees, b1.supprimees) == (1, 1, 0, 0)
    ligne = conn.execute(select(s.metric_aggregates)).one()
    assert (ligne.n, ligne.me, ligne.mae) == (2, pytest.approx(3.0), pytest.approx(3.0))

    # Un événement QC exclut la seconde observation : la cellule passe à N=1 et est mise à jour.
    conn.execute(
        insert(s.qc_events).values(
            station_id=ids_metriques["station"],
            variable_id=ids_metriques["variables"]["temperature_2m"],
            observation_id=obs2,
            window_start=T,
            window_end=T + H,
            flag="SAUT",
            algorithm_version=QC_ALGORITHME,
        )
    )
    apparier(conn)
    b2 = calculer_et_stocker(conn, period_start=T, period_end=T + H)
    assert (b2.cellules, b2.inserees, b2.modifiees, b2.supprimees) == (1, 0, 1, 0)
    ligne2 = conn.execute(select(s.metric_aggregates)).one()
    assert (ligne2.n, ligne2.me, ligne2.mae, ligne2.sigma, ligne2.mae_debiaisee) == (
        1,
        pytest.approx(2.0),
        pytest.approx(2.0),
        pytest.approx(0.0),
        pytest.approx(0.0),
    )

    # Si la dernière observation valide est aussi exclue, la cellule obsolète est supprimée.
    conn.execute(
        insert(s.qc_events).values(
            station_id=ids_metriques["station"],
            variable_id=ids_metriques["variables"]["temperature_2m"],
            observation_id=obs1,
            window_start=T - H,
            window_end=T,
            flag="SAUT",
            algorithm_version=QC_ALGORITHME,
        )
    )
    apparier(conn)
    b3 = calculer_et_stocker(conn, period_start=T, period_end=T + H)
    assert (b3.cellules, b3.inserees, b3.modifiees, b3.supprimees) == (0, 0, 0, 1)
    assert conn.execute(select(s.metric_aggregates)).all() == []


@pytest.mark.db
def test_validation_periode_utc(conn: Connection) -> None:
    with pytest.raises(ValueError, match="fuseau"):
        agreger_periode(conn, period_start=datetime(2026, 11, 1, 0, 0))  # noqa: DTZ001
    with pytest.raises(ValueError, match="inférieur ou égal"):
        agreger_periode(conn, period_start=T + H, period_end=T)


# --- Stratifications et IC (#143) -------------------------------------------------------------


def test_strate_heure_tranches_utc() -> None:
    assert strate_heure(datetime(2026, 1, 1, 0, 0, tzinfo=UTC)) == "00-03"
    assert strate_heure(datetime(2026, 1, 1, 2, 59, tzinfo=UTC)) == "00-03"
    assert strate_heure(datetime(2026, 1, 1, 3, 0, tzinfo=UTC)) == "03-06"
    assert strate_heure(datetime(2026, 1, 1, 23, 0, tzinfo=UTC)) == "21-24"
    # Même instant exprimé dans un autre fuseau : la strate reste celle de l'heure UTC.
    local = datetime(2026, 1, 1, 21, 30, tzinfo=UTC).astimezone(ZoneInfo("America/Toronto"))
    assert strate_heure(local) == "21-24"


def test_strate_saison_mois_utc() -> None:
    attendu = {1: "DJF", 2: "DJF", 3: "MAM", 5: "MAM", 6: "JJA", 8: "JJA", 9: "SON", 11: "SON"}
    for mois, saison in attendu.items():
        assert strate_saison(datetime(2026, mois, 15, tzinfo=UTC)) == saison
    assert strate_saison(datetime(2026, 12, 1, tzinfo=UTC)) == "DJF"
    # 30 novembre 23:30 UTC = 1er décembre à UTC+1 : la saison suit le mois UTC.
    assert strate_saison(datetime(2026, 11, 30, 23, 30, tzinfo=UTC)) == "SON"


def test_seuils_de_regime() -> None:
    assert strate_precipitation(None) is None
    assert strate_precipitation(0.0) == "sec"
    assert strate_precipitation(0.19) == "sec"
    assert strate_precipitation(0.2) == "precipitant"
    assert strate_vent(None) is None
    assert strate_vent(5.49) == "faible"
    assert strate_vent(5.5) == "fort"
    vt = datetime(2026, 7, 1, 13, tzinfo=UTC)
    assert strates(vt, None, None) == [("toutes", "toutes"), ("heure", "12-15"), ("saison", "JJA")]
    assert strates(vt, 1.0, 2.0)[3:] == [("precipitation", "precipitant"), ("vent", "faible")]


def test_bornes_fenetre() -> None:
    fin = datetime(2026, 11, 25, 23, 59, 59, 999999, tzinfo=UTC)
    assert bornes_fenetre("30j", fin) == (datetime(2026, 10, 27, tzinfo=UTC), fin)
    assert bornes_fenetre("90j", fin)[0] == datetime(2026, 8, 28, tzinfo=UTC)
    assert bornes_fenetre("cumul", fin) == (None, fin)
    with pytest.raises(ValueError, match="fuseau"):
        bornes_fenetre("30j", datetime(2026, 11, 25))  # noqa: DTZ001


D0 = datetime(2026, 11, 2, tzinfo=UTC)  # après la mise en service de sta-test (2026-10-21)
JOURS = 20


def _inserer_obs_fenetre(
    conn: Connection,
    ids: dict[str, Any],
    variable: str,
    vt: datetime,
    value: float,
    *,
    flags: tuple[str, ...] = (),
) -> None:
    conn.execute(
        insert(s.observations).values(
            station_id=ids["station"],
            variable_id=ids["variables"][variable],
            valid_time=vt,
            window_start=vt - H,
            window_end=vt,
            value=value,
            qc_flags=list(flags),
            payload_id=ids["payload"],
        )
    )


@pytest.fixture
def jeu_strates(conn: Connection, ids_metriques: dict[str, Any]) -> str:
    """20 jours horaires de température ; erreur = n° de la tranche de 3 h + 1 (1 à 8).

    Pluie mesurée 1 mm les jours pairs, 0 mm les jours impairs (une heure flaggée) ; vent
    8 m/s les 5 premiers jours seulement ; une paire avant la mise en service.
    """
    src = "open-meteo/gfs_global"
    for i in range(JOURS * 24):
        vt = D0 + i * H
        jour = i // 24
        _inserer_obs(conn, ids_metriques, "temperature_2m", vt, 10.0)
        run = _inserer_run(conn, ids_metriques, src, vt - 3 * H)
        _inserer_prev(conn, ids_metriques, run, "temperature_2m", vt, 10.0 + vt.hour // 3 + 1)
        _inserer_obs_fenetre(
            conn,
            ids_metriques,
            "precipitation_1h",
            vt,
            1.0 if jour % 2 == 0 else 0.0,
            flags=("HORS_PLAGE",) if i == 24 else (),
        )
        if jour < 5:
            _inserer_obs(conn, ids_metriques, "wind_speed_10m", vt, 8.0)
    # Avant la mise en service : `qc_ok = false`, jamais compté (#158).
    avant = datetime(2026, 10, 20, 12, tzinfo=UTC)
    _inserer_obs(conn, ids_metriques, "temperature_2m", avant, 10.0)
    run = _inserer_run(conn, ids_metriques, src, avant - 3 * H)
    _inserer_prev(conn, ids_metriques, run, "temperature_2m", avant, 60.0)
    analyser(conn)  # 480 h non commitées : voir conftest.analyser (#241)
    apparier(conn)
    analyser(conn)
    return src


@pytest.mark.db
def test_strates_valeurs_reference_et_ic(conn: Connection, jeu_strates: str) -> None:
    fin = D0 + timedelta(days=JOURS) - timedelta(microseconds=1)
    bilan = calculer_et_stocker(conn, None, fin, fenetre="cumul", replicats=200)
    lignes = {
        (r.strate_type, r.strate): r
        for r in conn.execute(
            select(s.metric_aggregates).where(s.metric_aggregates.c.fenetre == "cumul")
        )
    }
    # toutes + 8 tranches + SON + sec/precipitant + fort (aucune heure à vent faible)
    assert set(lignes) == {
        ("toutes", "toutes"),
        *(("heure", f"{h:02d}-{h + 3:02d}") for h in range(0, 24, 3)),
        ("saison", "SON"),
        ("precipitation", "sec"),
        ("precipitation", "precipitant"),
        ("vent", "fort"),
    }
    assert bilan.cellules == bilan.inserees == 13
    n_total = JOURS * 24
    toutes = lignes[("toutes", "toutes")]
    assert toutes.period_start == D0  # la paire d'avant la mise en service est exclue
    assert (toutes.n, toutes.me, toutes.mae) == (n_total, pytest.approx(4.5), pytest.approx(4.5))
    assert toutes.rmse == pytest.approx(math.sqrt(sum(k * k for k in range(1, 9)) / 8))
    assert toutes.statut == "ok"
    assert toutes.me_ci_low <= toutes.me <= toutes.me_ci_high
    assert toutes.mae_ci_low <= toutes.mae <= toutes.mae_ci_high
    assert toutes.rmse_ci_low <= toutes.rmse <= toutes.rmse_ci_high

    # Une tranche de 3 h : erreur constante k + 1 ; 60 paires < N_MIN → aucun IC.
    for k, h in enumerate(range(0, 24, 3)):
        c = lignes[("heure", f"{h:02d}-{h + 3:02d}")]
        assert (c.n, c.me, c.mae, c.sigma) == (60, pytest.approx(k + 1), pytest.approx(k + 1), 0)
        assert c.statut == "insufficient_data"
        assert c.mae_ci_low is None
        assert c.mae_ci_high is None

    assert lignes[("saison", "SON")].n == n_total
    precipitant = lignes[("precipitation", "precipitant")]
    assert (precipitant.n, precipitant.statut) == (240, "ok")
    assert precipitant.mae_ci_low <= precipitant.mae <= precipitant.mae_ci_high
    assert lignes[("precipitation", "sec")].n == 239  # heure flaggée : régime inconnu
    assert lignes[("vent", "fort")].n == 120

    # Idempotence.
    bis = calculer_et_stocker(conn, None, fin, fenetre="cumul", replicats=200)
    assert (bis.inserees, bis.modifiees, bis.supprimees) == (0, 0, 0)

    # Vue Grafana : métriques exposées seulement avec IC.
    vue = {
        (r["strate_type"], r["strate"]): r
        for r in conn.execute(
            text("SELECT * FROM grafana.metriques WHERE fenetre = 'cumul'")
        ).mappings()
    }
    assert vue[("toutes", "toutes")]["mae"] == pytest.approx(4.5)
    assert vue[("toutes", "toutes")]["source"] == jeu_strates
    assert vue[("heure", "00-03")]["statut"] == "insufficient_data"
    assert vue[("heure", "00-03")]["mae"] is None
    assert vue[("heure", "00-03")]["n"] == 60

    # Précipitations jamais exposées par la vue, même avec IC (MAE/RMSE seuls trompeurs).
    pluie = dict(toutes._mapping)
    pluie["variable_id"] = conn.execute(
        select(s.variables.c.id).where(s.variables.c.code == "precipitation_1h")
    ).scalar_one()
    conn.execute(insert(s.metric_aggregates).values(**pluie))
    variables_vue = conn.execute(text("SELECT DISTINCT variable FROM grafana.metriques")).scalars()
    assert set(variables_vue) == {"temperature_2m"}


@pytest.mark.db
def test_fenetre_jour_sans_strate_ni_ic(conn: Connection, jeu_strates: str) -> None:
    calculer_et_stocker(conn, D0, D0 + timedelta(days=1) - timedelta(microseconds=1))
    ligne = conn.execute(select(s.metric_aggregates)).one()
    assert (ligne.fenetre, ligne.strate_type, ligne.statut, ligne.n) == (
        "jour",
        "toutes",
        "sans_ic",
        24,
    )


@pytest.mark.db
def test_fenetre_inconnue(conn: Connection) -> None:
    with pytest.raises(ValueError, match="fenêtre inconnue"):
        calculer_et_stocker(conn, fenetre="7j")
    with pytest.raises(ValueError, match="glissante inconnue"):
        calculer_fenetre(lambda: nullcontext(conn), "jour", D0)
    with pytest.raises(ValueError, match="journaliers"):
        calculer_et_stocker(conn, D0, D0 + H, replicats=200)


def _exclure(conn: Connection, ids: dict[str, Any], variable: str, debut: datetime, n: int) -> None:
    """Événement QC excluant sur `n` observations horaires de `variable` à partir de `debut`."""
    vid = ids["variables"][variable]
    obs = conn.execute(
        select(s.observations.c.id, s.observations.c.valid_time).where(
            s.observations.c.variable_id == vid,
            s.observations.c.valid_time >= debut,
            s.observations.c.valid_time < debut + n * H,
        )
    ).all()
    for o in obs:
        conn.execute(
            insert(s.qc_events).values(
                station_id=ids["station"],
                variable_id=vid,
                observation_id=o.id,
                window_start=o.valid_time - H,
                window_end=o.valid_time,
                flag="SAUT",
                algorithm_version=QC_ALGORITHME,
            )
        )


@pytest.mark.db
def test_cumul_purge_strate_obsolete_et_ancien_debut(
    conn: Connection, ids_metriques: dict[str, Any], jeu_strates: str
) -> None:
    ouvrir = lambda: nullcontext(conn)  # noqa: E731
    fin = D0 + timedelta(days=JOURS) - timedelta(microseconds=1)
    premier = calculer_fenetre(ouvrir, "cumul", fin, replicats=200)
    assert (premier.cellules, premier.inserees) == (13, 13)

    # Première heure de température exclue : le cumul commence une heure plus tard.
    # Tout le vent exclu : la strate `vent/fort` disparaît.
    _exclure(conn, ids_metriques, "temperature_2m", D0, 1)
    _exclure(conn, ids_metriques, "wind_speed_10m", D0, JOURS * 24)
    apparier(conn)
    second = calculer_fenetre(ouvrir, "cumul", fin, replicats=200)
    lignes = conn.execute(
        select(s.metric_aggregates).where(s.metric_aggregates.c.fenetre == "cumul")
    ).all()
    assert second.cellules == len(lignes) == 12
    assert second.supprimees == 13  # anciennes lignes au début D0, `vent/fort` compris
    assert {r.period_start for r in lignes} == {D0 + H}
    assert ("vent", "fort") not in {(r.strate_type, r.strate) for r in lignes}


@pytest.mark.db
def test_cumul_purge_quand_plus_aucune_paire(
    conn: Connection, ids_metriques: dict[str, Any], jeu_strates: str
) -> None:
    ouvrir = lambda: nullcontext(conn)  # noqa: E731
    fin = D0 + timedelta(days=JOURS) - timedelta(microseconds=1)
    assert calculer_fenetre(ouvrir, "cumul", fin, replicats=200).inserees == 13
    # Toute la température exclue : plus aucune paire, aucun début de cumul, régimes vides.
    _exclure(conn, ids_metriques, "temperature_2m", D0, JOURS * 24)
    apparier(conn)
    bilan = calculer_fenetre(ouvrir, "cumul", fin, replicats=200)
    assert (bilan.cellules, bilan.supprimees) == (0, 13)
    assert conn.execute(select(s.metric_aggregates)).all() == []


@pytest.mark.db
def test_fenetre_30j_par_source_et_variable(conn: Connection, jeu_strates: str) -> None:
    fin = D0 + timedelta(days=JOURS) - timedelta(microseconds=1)
    bilan = calculer_fenetre(lambda: nullcontext(conn), "30j", fin, replicats=200)
    lignes = conn.execute(select(s.metric_aggregates)).all()
    assert bilan.cellules == len(lignes) == 13
    assert {(r.fenetre, r.period_start, r.period_end) for r in lignes} == {
        ("30j", fin.replace(hour=0, minute=0, second=0, microsecond=0) - timedelta(days=29), fin)
    }
    toutes = next(r for r in lignes if r.strate_type == "toutes")
    assert (toutes.n, toutes.statut) == (JOURS * 24, "ok")


@pytest.mark.db
def test_downgrade_0013_retire_les_lignes_stratifiees(conn: Connection, jeu_strates: str) -> None:
    fin = D0 + timedelta(days=JOURS) - timedelta(microseconds=1)
    calculer_et_stocker(conn, D0, D0 + timedelta(days=1) - timedelta(microseconds=1))
    calculer_et_stocker(conn, None, fin, fenetre="cumul", replicats=200)
    cfg = Config(str(Path(__file__).resolve().parents[1] / "alembic.ini"))
    cfg.attributes["connection"] = conn
    command.downgrade(cfg, "0012")
    restantes = conn.execute(text("SELECT n, ci_low FROM metric_aggregates")).all()
    assert [(r.n, r.ci_low) for r in restantes] == [(24, None)]  # la ligne `jour` seule
    command.upgrade(cfg, "head")
    ligne = conn.execute(select(s.metric_aggregates)).one()
    assert (ligne.fenetre, ligne.strate_type, ligne.statut) == ("jour", "toutes", "sans_ic")
