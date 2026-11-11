"""Moteur de métriques MVP (#61) : validation sur cas de référence et agrégation en base."""

import json
import math
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
from sqlalchemy import Connection, insert, select

from wsb import schema as s
from wsb.pipeline.appariement import apparier
from wsb.pipeline.metriques import (
    ALGORITHME,
    agreger_periode,
    calculer_et_stocker,
    calculer_metriques,
    calculer_metriques_paires,
    erreur_circulaire,
    erreur_paire,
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
    assert m.ci_low is None
    assert m.ci_high is None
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
        assert c.metriques.ci_low is None
        assert c.metriques.ci_high is None

    en_base = conn.execute(
        select(s.metric_aggregates).where(s.metric_aggregates.c.algorithm_version == ALGORITHME)
    ).all()
    assert len(en_base) == 4
    for row in en_base:
        assert row.ci_low is None
        assert row.ci_high is None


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
