"""P(meilleur) par bootstrap par blocs (#198) : valeurs de référence, ex æquo, stockage."""

import math
from contextlib import nullcontext
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import numpy as np
import pytest
from conftest import analyser
from sqlalchemy import Connection, insert, select

from wsb import schema as s
from wsb.pipeline import bootstrap as bs
from wsb.pipeline import rapport
from wsb.pipeline.appariement import apparier
from wsb.pipeline.fiabilite import ALGORITHME, calculer_fiabilite, series_cellule
from wsb.referentiel import load_referentiel
from wsb.seed import seed

T0 = datetime(2026, 1, 1, tzinfo=UTC)
H = timedelta(hours=1)
H_US = 3_600_000_000
EPOQUE = datetime(1970, 1, 1, tzinfo=UTC)
T0_US = (T0 - EPOQUE) // timedelta(microseconds=1)


def ar1(n: int, phi: float, sigma: float, rng: np.random.Generator) -> bs.Tableau:
    """AR(1) stationnaire centrée `e_t = φ e_{t-1} + η_t`, `η ~ N(0, σ²)`."""
    e = np.empty(n)
    e[0] = rng.normal(0.0, sigma / math.sqrt(1 - phi**2))
    eta = rng.normal(0.0, sigma, n)
    for t in range(1, n):
        e[t] = phi * e[t - 1] + eta[t]
    return e


def instants(n: int, debut: int = 0, pas: int = 1) -> np.ndarray:
    """`n` instants à `pas` heures d'écart, à partir de l'heure `debut`."""
    return T0_US + (debut + pas * np.arange(n, dtype=np.int64)) * H_US


def test_source_meilleure_a_chaque_instant_vaut_exactement_un() -> None:
    # |e_A| < |e_B| à chaque instant : MAE_A < MAE_B dans tout réplicat, P(A) = 1 exactement.
    rng = np.random.default_rng(1)
    t = instants(24 * 30)
    e_b = ar1(t.size, 0.8, 1.0, rng)
    e_a = 0.5 * e_b
    r = bs.probabilites_meilleur({"a": (t, e_a), "b": (t, e_b)}, replicats=300)
    assert r.statut == "ok"
    assert r.p == {"a": 1.0, "b": 0.0}
    assert r.replicats_valides == 300
    assert r.n == {"a": t.size, "b": t.size} and r.n_instants == t.size
    assert r.mae["a"] == pytest.approx(0.5 * r.mae["b"])


def test_source_nettement_meilleure_proche_de_un() -> None:
    rng = np.random.default_rng(2)
    t = instants(24 * 60)
    series = {
        "a": (t, ar1(t.size, 0.8, 0.6, rng)),
        "b": (t, ar1(t.size, 0.8, 1.2, rng)),
        "c": (t, ar1(t.size, 0.8, 1.0, rng) + 0.5),
    }
    r = bs.probabilites_meilleur(series, replicats=500)
    assert r.statut == "ok" and r.p is not None
    assert r.p["a"] >= 0.99
    assert math.fsum(r.p.values()) == pytest.approx(1.0, abs=1e-12)


def test_deux_sources_identiques_partagent_a_parts_egales() -> None:
    rng = np.random.default_rng(3)
    t = instants(24 * 30)
    e = ar1(t.size, 0.8, 1.0, rng)
    r = bs.probabilites_meilleur({"a": (t, e), "b": (t, e.copy())}, replicats=300)
    assert r.p == {"a": 0.5, "b": 0.5}


def test_ex_aequo_partiel_somme_un() -> None:
    # A et B identiques et meilleures que C : 1/2, 1/2, 0 sur chaque réplicat.
    rng = np.random.default_rng(4)
    t = instants(24 * 30)
    e = ar1(t.size, 0.8, 1.0, rng)
    r = bs.probabilites_meilleur(
        {"a": (t, e), "b": (t, e.copy()), "c": (t, 3.0 * e)}, replicats=300
    )
    assert r.p == {"a": 0.5, "b": 0.5, "c": 0.0}


def test_sources_de_meme_loi_proches_d_un_demi() -> None:
    # Deux sources indépendantes de même loi : P(meilleur) ≈ 0,5 (symétrie), loin de 0 et 1.
    rng = np.random.default_rng(5)
    t = instants(24 * 90)
    p_a = []
    for _ in range(8):
        r = bs.probabilites_meilleur(
            {"a": (t, ar1(t.size, 0.8, 1.0, rng)), "b": (t, ar1(t.size, 0.8, 1.0, rng))},
            replicats=200,
        )
        assert r.p is not None
        p_a.append(r.p["a"])
    assert np.mean(p_a) == pytest.approx(0.5, abs=0.15)


def test_concorde_avec_la_difference_appariee() -> None:
    # Deux sources sans ex æquo : mêmes poids, même bloc, même graine que `difference_appariee`.
    rng = np.random.default_rng(6)
    t = instants(24 * 30)
    e_a, e_b = ar1(t.size, 0.8, 1.0, rng), ar1(t.size, 0.8, 1.05, rng)
    r = bs.probabilites_meilleur({"a": (t, e_a), "b": (t, e_b)}, replicats=400, graine=7)
    dates = [EPOQUE + timedelta(microseconds=int(u)) for u in t]
    d = bs.difference_appariee(dates, e_a, dates, e_b, replicats=400, graine=7)
    assert r.p is not None and d.p_a_meilleur is not None
    assert r.p["a"] == d.p_a_meilleur
    assert r.bloc == d.bloc


def test_graine_fixee_reproductible() -> None:
    rng = np.random.default_rng(8)
    t = instants(24 * 30)
    series = {"a": (t, ar1(t.size, 0.8, 1.0, rng)), "b": (t, ar1(t.size, 0.8, 1.02, rng))}
    assert bs.probabilites_meilleur(series, replicats=300, graine=11) == (
        bs.probabilites_meilleur(series, replicats=300, graine=11)
    )


def test_intersection_des_valid_time() -> None:
    # Les instants propres à une source n'entrent pas dans le calcul : même résultat que sur
    # les seuls instants communs, avec les mêmes poids.
    rng = np.random.default_rng(9)
    t = instants(24 * 30)
    e_a, e_b = ar1(t.size, 0.8, 1.0, rng), ar1(t.size, 0.8, 1.1, rng)
    t_a = np.concatenate([instants(48, debut=-48), t])
    e_a_large = np.concatenate([np.full(48, 100.0), e_a])
    large = bs.probabilites_meilleur({"a": (t_a, e_a_large), "b": (t, e_b)}, replicats=300)
    commun = bs.probabilites_meilleur({"a": (t, e_a), "b": (t, e_b)}, replicats=300)
    assert large == commun
    assert large.n == {"a": t.size, "b": t.size}


def test_insufficient_data_sous_n_min_paires() -> None:
    rng = np.random.default_rng(10)
    # Pas de 3 h (6 jours) : les blocs suffisent, seul l'effectif manque.
    n = bs.N_MIN - 1
    t = instants(n, pas=3)
    r = bs.probabilites_meilleur(
        {"a": (t, rng.normal(size=n)), "b": (t, rng.normal(size=n))}, replicats=200
    )
    assert r.statut == "insufficient_data" and r.p is None
    assert r.n == {"a": n, "b": n}
    # Témoin : exactement N_MIN paires, même pas → P(meilleur) calculée.
    t = instants(bs.N_MIN, pas=3)
    r = bs.probabilites_meilleur(
        {"a": (t, rng.normal(size=bs.N_MIN)), "b": (t, rng.normal(size=bs.N_MIN))},
        replicats=200,
    )
    assert r.statut == "ok" and r.p is not None


def test_insufficient_data_si_intersection_trop_petite() -> None:
    # 300 paires chacune (pas de 3 h), mais N_MIN - 1 instants seulement en commun.
    rng = np.random.default_rng(11)
    commun = bs.N_MIN - 1
    r = bs.probabilites_meilleur(
        {
            "a": (instants(300, pas=3), rng.normal(size=300)),
            "b": (instants(300, debut=3 * (300 - commun), pas=3), rng.normal(size=300)),
        },
        replicats=200,
    )
    assert r.statut == "insufficient_data" and r.p is None
    assert r.n_instants == commun


def test_source_unique() -> None:
    t = instants(500)
    r = bs.probabilites_meilleur({"a": (t, np.ones(500))}, replicats=200)
    assert r.statut == "source_unique" and r.p is None and r.mae == {"a": 1.0}


def test_validation_des_entrees() -> None:
    with pytest.raises(ValueError, match="au moins une source"):
        bs.probabilites_meilleur({}, replicats=200)
    with pytest.raises(ValueError, match="réplicats"):
        bs.probabilites_meilleur({"a": (instants(10), np.zeros(10))}, replicats=10)


# --- Base : `reliability_scores` --------------------------------------------------------------

D0 = datetime(2026, 11, 2, tzinfo=UTC)  # après la mise en service de sta-test (2026-10-21)
JOURS = 20
FIN = D0 + timedelta(days=JOURS) - timedelta(microseconds=1)


# Paires de la tranche 6-24 h : une toutes les trois heures, sur 6 jours (assez de blocs),
# soit une paire sous le minimum.
PEU = bs.N_MIN - 1


@pytest.fixture
def jeu(conn: Connection, config_dir: Path) -> dict[str, Any]:
    """20 jours horaires de température, deux sources : erreur +1 (A) et -2 (B) à l'échéance 3 h.

    À l'échéance 12 h, `PEU` paires seulement (sous le minimum) ; pluie appariée, jamais classée.
    """
    seed(conn, load_referentiel(config_dir))
    loc = conn.execute(select(s.locations.c.id)).scalar_one()
    station = conn.execute(select(s.stations.c.id)).scalar_one()
    payload = conn.execute(
        insert(s.raw_payloads)
        .values(
            sha256="e" * 64,
            body_sha256="f" * 64,
            hash_version=1,
            source="station:sta-test",
            fetched_at=D0,
            url="/",
            http_status=200,
            body_bytes=0,
            blob_path="test/fiabilite",
        )
        .returning(s.raw_payloads.c.id)
    ).scalar_one()
    var = dict(conn.execute(select(s.variables.c.code, s.variables.c.id)).all())
    a, b = conn.execute(
        select(s.provider_models.c.id).order_by(s.provider_models.c.id).limit(2)
    ).scalars()

    runs: dict[tuple[int, datetime], int] = {}

    def run(pm: int, issued: datetime) -> int:
        if (pm, issued) not in runs:
            runs[(pm, issued)] = creer_run(pm, issued)
        return runs[(pm, issued)]

    def creer_run(pm: int, issued: datetime) -> int:
        return int(
            conn.execute(
                insert(s.forecast_runs)
                .values(
                    provider_model_id=pm,
                    location_id=loc,
                    issued_at=issued,
                    fetched_at=issued,
                    payload_id=payload,
                )
                .returning(s.forecast_runs.c.id)
            ).scalar_one()
        )

    def prev(run_id: int, code: str, vt: datetime, value: float, fenetre: bool = False) -> None:
        conn.execute(
            insert(s.forecasts).values(
                run_id=run_id,
                variable_id=var[code],
                valid_time=vt,
                window_start=vt - H if fenetre else None,
                window_end=vt if fenetre else None,
                value=value,
                payload_id=payload,
            )
        )

    for i in range(JOURS * 24):
        vt = D0 + i * H
        conn.execute(
            insert(s.observations).values(
                station_id=station,
                variable_id=var["temperature_2m"],
                valid_time=vt,
                value=10.0,
                qc_flags=[],
                payload_id=payload,
            )
        )
        conn.execute(
            insert(s.observations).values(
                station_id=station,
                variable_id=var["precipitation_1h"],
                valid_time=vt,
                window_start=vt - H,
                window_end=vt,
                value=0.0,
                qc_flags=[],
                payload_id=payload,
            )
        )
        for pm, ecart in ((a, 1.0), (b, -2.0)):
            r = run(pm, vt - 3 * H)
            prev(r, "temperature_2m", vt, 10.0 + ecart)
            prev(r, "precipitation_1h", vt, abs(ecart), fenetre=True)
            if i < 3 * PEU and i % 3 == 0:
                prev(run(pm, vt - 12 * H), "temperature_2m", vt, 10.0 + ecart)
        if i < 300:  # vent prévu par A seule : `source_unique`
            conn.execute(
                insert(s.observations).values(
                    station_id=station,
                    variable_id=var["wind_speed_10m"],
                    valid_time=vt,
                    value=3.0,
                    qc_flags=[],
                    payload_id=payload,
                )
            )
            prev(run(a, vt - 3 * H), "wind_speed_10m", vt, 4.5)
    analyser(conn)  # sinon l'appariement peut tourner plusieurs minutes (#241)
    apparier(conn)
    analyser(conn)
    return {
        "a": a,
        "b": b,
        "temperature": var["temperature_2m"],
        "vent": var["wind_speed_10m"],
        "precipitation": var["precipitation_1h"],
    }


def ajouter_source_arretee(conn: Connection, jours: int = 2) -> int:
    """Troisième source, parfaite, sur les `jours` premiers jours seulement (échéance 3 h,
    température) : elle s'est arrêtée bien avant les deux autres. Renvoie son id."""
    loc = conn.execute(select(s.locations.c.id)).scalar_one()
    payload = conn.execute(select(s.raw_payloads.c.id)).scalar_one()
    temperature = conn.execute(
        select(s.variables.c.id).where(s.variables.c.code == "temperature_2m")
    ).scalar_one()
    c = conn.execute(
        select(s.provider_models.c.id).order_by(s.provider_models.c.id).offset(2).limit(1)
    ).scalar_one()
    for i in range(jours * 24):
        vt = D0 + i * H
        run_id = conn.execute(
            insert(s.forecast_runs)
            .values(
                provider_model_id=c,
                location_id=loc,
                issued_at=vt - 3 * H,
                fetched_at=vt - 3 * H,
                payload_id=payload,
            )
            .returning(s.forecast_runs.c.id)
        ).scalar_one()
        conn.execute(
            insert(s.forecasts).values(
                run_id=run_id,
                variable_id=temperature,
                valid_time=vt,
                value=10.0,
                payload_id=payload,
            )
        )
    analyser(conn)
    apparier(conn)
    analyser(conn)
    return int(c)


@pytest.mark.db
def test_source_arretee_exclue_de_la_tranche(conn: Connection, jeu: dict[str, Any]) -> None:
    c = ajouter_source_arretee(conn)
    series = series_cellule(conn, jeu["temperature"], "0-6", D0, FIN, circulaire=False)
    # Sans exclusion, l'intersection se réduirait aux 48 instants de C.
    assert set(series) == {jeu["a"], jeu["b"]}
    assert all(t.size == JOURS * 24 for t, _ in series.values())
    # Fin de période moins de `RETARD_ARRET` après la dernière paire de C (D0 + 47 h) : C est
    # gardée et l'intersection se réduit à ses instants.
    proche = D0 + 46 * H + rapport.RETARD_ARRET
    series = series_cellule(conn, jeu["temperature"], "0-6", D0, proche, circulaire=False)
    assert set(series) == {jeu["a"], jeu["b"], c}
    assert all(t.size == 48 for t, _ in series.values())


@pytest.mark.db
def test_stockage_cumul_et_insufficient_data(conn: Connection, jeu: dict[str, Any]) -> None:
    bilan = calculer_fiabilite(lambda: nullcontext(conn), "cumul", FIN, replicats=200)
    toutes = conn.execute(select(s.reliability_scores)).all()
    assert (bilan.cellules, bilan.lignes, bilan.supprimees) == (3, 5, 0)
    vent = [r for r in toutes if r.variable_id == jeu["vent"]]
    assert [(r.provider_model_id, r.statut, r.p_meilleur, r.n, r.mae) for r in vent] == [
        (jeu["a"], "source_unique", None, 300, 1.5)
    ]
    # Pluie exclue : seules température et vent sont classées.
    assert {r.variable_id for r in toutes} == {jeu["temperature"], jeu["vent"]}
    lignes = {
        (r.lead_bin, r.provider_model_id): r for r in toutes if r.variable_id == jeu["temperature"]
    }

    a, b = lignes[("0-6", jeu["a"])], lignes[("0-6", jeu["b"])]
    assert (a.statut, a.p_meilleur, a.mae, a.n) == ("ok", 1.0, 1.0, JOURS * 24)
    assert (b.statut, b.p_meilleur, b.mae, b.n) == ("ok", 0.0, 2.0, JOURS * 24)
    assert a.n_instants == JOURS * 24 and a.bloc is not None and a.bloc >= 24
    assert (a.algorithm_version, a.fenetre, a.period_start, a.period_end) == (
        ALGORITHME,
        "cumul",
        D0,
        FIN,
    )
    assert (a.replicats, a.graine) == (200, bs.GRAINE)

    peu = lignes[("6-24", jeu["a"])]
    assert (peu.statut, peu.p_meilleur, peu.n, peu.mae) == ("insufficient_data", None, PEU, 1.0)

    # Recalcul identique : les lignes de la fenêtre sont remplacées, pas dupliquées.
    bilan = calculer_fiabilite(lambda: nullcontext(conn), "cumul", FIN, replicats=200)
    assert (bilan.lignes, bilan.supprimees) == (5, 5)
    assert len(conn.execute(select(s.reliability_scores)).all()) == 5


@pytest.mark.db
def test_fenetre_90j_et_fenetre_inconnue(conn: Connection, jeu: dict[str, Any]) -> None:
    calculer_fiabilite(lambda: nullcontext(conn), "90j", FIN, replicats=200)
    debuts = set(conn.execute(select(s.reliability_scores.c.period_start)).scalars())
    assert debuts == {FIN.replace(hour=0, minute=0, second=0, microsecond=0) - timedelta(days=89)}
    with pytest.raises(ValueError, match="fenêtre"):
        calculer_fiabilite(lambda: nullcontext(conn), "30j", FIN, replicats=200)


@pytest.mark.db
def test_sans_paire_rien_n_est_ecrit(conn: Connection, jeu: dict[str, Any]) -> None:
    calculer_fiabilite(lambda: nullcontext(conn), "90j", FIN, replicats=200)
    avant = datetime(2026, 1, 1, tzinfo=UTC)
    bilan = calculer_fiabilite(lambda: nullcontext(conn), "cumul", avant, replicats=200)
    assert (bilan.cellules, bilan.lignes) == (0, 0)
    assert len(conn.execute(select(s.reliability_scores)).all()) == 5  # 90j intact
