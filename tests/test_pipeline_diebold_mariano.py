"""Diebold-Mariano HAC et Benjamini-Hochberg (#142) : valeurs de référence, niveau, cas limites."""

import math
from datetime import UTC, datetime, timedelta

import numpy as np
import pytest
import statsmodels.api as sm  # type: ignore[import-untyped]
from statsmodels.stats.multitest import multipletests  # type: ignore[import-untyped]

from wsb.pipeline import bootstrap as bs
from wsb.pipeline import diebold_mariano as dm
from wsb.pipeline.rapport import (
    HORIZON_TRANCHE,
    NOTE_FDR,
    Ligne,
    construire_incertitude,
    formater,
    verdict,
)
from wsb.schema import LEAD_BINS

T0 = datetime(2026, 1, 1, tzinfo=UTC)
H = timedelta(hours=1)


def ar1(n: int, phi: float, rng: np.random.Generator) -> bs.Tableau:
    eta = rng.normal(size=n)
    e = np.empty(n)
    e[0] = rng.normal() / math.sqrt(1 - phi**2)
    for t in range(1, n):
        e[t] = phi * e[t - 1] + eta[t]
    return e


def horaires(n: int) -> list[datetime]:
    return [T0 + i * H for i in range(n)]


# --- Variance HAC ---------------------------------------------------------------------------


@pytest.mark.parametrize("m", [0, 1, 5, 23, 60])
def test_variance_newey_west_identique_a_statsmodels(m: int) -> None:
    d = ar1(1500, 0.7, np.random.default_rng(m)) + 0.1
    ref = sm.OLS(d, np.ones_like(d)).fit(
        cov_type="HAC", cov_kwds={"maxlags": m, "use_correction": False}
    )
    assert dm.variance_newey_west(d, m) == pytest.approx(float(ref.cov_params()[0, 0]), rel=1e-10)


def test_variance_newey_west_creneaux_vides_hors_des_sommes() -> None:
    # d = [1, 2, ·, 4], moyenne 7/3, M = 1 : seule la paire (1, 2) est au retard 1.
    d = [1.0, 2.0, math.nan, 4.0]
    c = np.array([1.0, 2.0, 4.0]) - 7 / 3
    g_0 = float(c @ c) / 3
    g_1 = c[0] * c[1] / 3
    attendu = (g_0 + 2 * 0.5 * g_1) / 3
    assert dm.variance_newey_west(d, 1) == pytest.approx(attendu, rel=1e-12)


def test_statistique_dm_valeur_calculee_a_la_main() -> None:
    # d = 1..5, M = 1 : g_0 = 2, g_1 = 0,8, V = (2 + 2·½·0,8)/5 = 0,56 ; HLN (n=5, h=2) : √0,48.
    stat, p = dm.statistique_dm([1.0, 2.0, 3.0, 4.0, 5.0], 1)
    assert stat == pytest.approx(3 / math.sqrt(0.56) * math.sqrt(0.48), rel=1e-12)
    assert stat == pytest.approx(2.7774602993176543, rel=1e-12)
    assert p == pytest.approx(0.049948092252851836, rel=1e-9)  # 2 P(T_4 > DM*)


def test_facteur_hln() -> None:
    assert dm.facteur_hln(100, 1) == pytest.approx(math.sqrt(99 / 100))  # h = 1 : (n-1)/n
    assert math.isnan(dm.facteur_hln(3, 3))


def test_statistique_dm_variance_nulle() -> None:
    assert dm.statistique_dm([0.0] * 10, 1) == (0.0, 1.0)
    stat, p = dm.statistique_dm([-0.5] * 10, 1)
    assert stat == -math.inf and p == 0.0


# --- Troncature -----------------------------------------------------------------------------


def test_troncature_justifiee_par_echeance_et_plancher() -> None:
    assert dm.troncature(H, 6 * H, 1000) == 23  # plancher 24 h domine
    assert dm.troncature(H, 48 * H, 1000) == 47  # échéance domine
    assert dm.troncature(H, timedelta(days=7), 1000) == 167
    assert dm.troncature(3 * H, 6 * H, 1000) == 7  # pas de 3 h : 24 h = 8 créneaux
    assert dm.troncature(H, 6 * H, 1000, rho=0.95) == dm.troncature_andrews(0.95, 1000)


def test_troncature_andrews_valeur_de_reference() -> None:
    # rho = 0,95, n = 2000 : alpha = 4·0,9025/(0,05²·1,95²) ≈ 379,7 ;
    # S = 1,1447 (alpha n)^(1/3) ≈ 104,4.
    alpha = 4 * 0.95**2 / (0.05**2 * 1.95**2)
    assert dm.troncature_andrews(0.95, 2000) == math.ceil(1.1447 * (alpha * 2000) ** (1 / 3)) - 1
    assert dm.troncature_andrews(0.0, 2000) == 0
    assert dm.troncature_andrews(0.999, 2000) == dm.troncature_andrews(dm.RHO_MAX, 2000)


# --- Test complet ---------------------------------------------------------------------------


def test_dm_sources_identiques() -> None:
    e = ar1(500, 0.5, np.random.default_rng(3))
    r = dm.diebold_mariano(horaires(500), e, horaires(500), e, horizon=24 * H)
    assert r.statut == "ok" and r.d_moyen == 0.0 and r.statistique == 0.0 and r.p_valeur == 1.0


def test_dm_detecte_une_source_nettement_meilleure() -> None:
    rng = np.random.default_rng(4)
    n = 1500
    commun = ar1(n, 0.8, rng)
    a = 0.5 * commun + 0.3 * ar1(n, 0.8, rng)
    b = commun + ar1(n, 0.8, rng)
    for perte in ("absolue", "quadratique"):
        r = dm.diebold_mariano(horaires(n), a, horaires(n), b, horizon=24 * H, perte=perte)
        assert r.statut == "ok" and r.d_moyen is not None and r.d_moyen < 0
        assert r.statistique is not None and r.statistique < 0
        assert r.p_valeur is not None and r.p_valeur < 1e-3
        assert (r.n_a, r.n_b, r.n_instants) == (n, n, n)


def test_dm_moyenne_par_instant_et_intersection() -> None:
    # A a deux runs par instant, B un seul et un instant de plus : intersection, pertes moyennes.
    n = 400
    rng = np.random.default_rng(5)
    e1, e2, eb = rng.normal(size=n), rng.normal(size=n), rng.normal(size=n + 1)
    t_a = horaires(n) * 2
    r = dm.diebold_mariano(
        t_a, np.concatenate([e1, e2]), horaires(n + 1), eb, horizon=6 * H, n_min=200
    )
    attendu = np.mean((np.abs(e1) + np.abs(e2)) / 2 - np.abs(eb[:n]))
    assert r.statut == "ok" and r.d_moyen == pytest.approx(attendu, rel=1e-12)
    assert (r.n_a, r.n_b, r.n_instants) == (2 * n, n, n)


def test_dm_donnees_insuffisantes() -> None:
    # Sous le minimum d'effectif seul : 150 instants suffisent pour la troncature (M = 24),
    # le minimum est fixé juste au-dessus ; le défaut est bien le seuil du bootstrap.
    assert dm.N_MIN == bs.N_MIN
    rng = np.random.default_rng(5)
    a, b = rng.normal(size=150), rng.normal(size=150) + 1
    r = dm.diebold_mariano(horaires(150), a, horaires(150), b, horizon=24 * H, n_min=151)
    assert r.statut == "insufficient_data" and r.p_valeur is None
    r = dm.diebold_mariano(horaires(150), a, horaires(150), b, horizon=24 * H, n_min=150)
    assert r.statut == "ok" and r.p_valeur is not None
    # 210 instants < 3 x (M + 1) avec M = 167 (tranche 72+)
    e = np.random.default_rng(6).normal(size=210)
    r = dm.diebold_mariano(horaires(210), e, horaires(210), e + 1, horizon=timedelta(days=7))
    assert r.statut == "insufficient_data" and r.troncature == 167


def test_dm_refuse_un_horodatage_naif() -> None:
    naifs = [datetime(2026, 1, 1) + i * H for i in range(300)]  # noqa: DTZ001
    with pytest.raises(ValueError, match="fuseau"):
        dm.diebold_mariano(naifs, [0.0] * 300, naifs, [0.0] * 300, horizon=H)


def test_dm_refuse_des_erreurs_non_finies() -> None:
    e = [0.0] * 299 + [math.nan]
    with pytest.raises(ValueError, match="finies"):
        dm.diebold_mariano(horaires(300), e, horaires(300), [0.0] * 300, horizon=H)


def test_dm_intersection_vide() -> None:
    e = [1.0] * 300
    decales = [t + timedelta(minutes=30) for t in horaires(300)]
    r = dm.diebold_mariano(horaires(300), e, decales, e, horizon=H)
    assert r.statut == "insufficient_data" and r.n_instants == 0


def test_dm_instants_irreguliers_creneaux_vides() -> None:
    # Pas de 1 h avec un trou de 10 jours : la grille garde les créneaux vides hors des sommes.
    rng = np.random.default_rng(12)
    temps = horaires(600) + [T0 + (840 + i) * H for i in range(600)]
    a, b = ar1(1200, 0.6, rng), ar1(1200, 0.6, rng) * 1.5
    r = dm.diebold_mariano(temps, a, temps, b, horizon=24 * H, perte="quadratique")
    assert r.statut == "ok" and r.n_instants == 1200
    assert r.d_moyen == pytest.approx(float(np.mean(a * a - b * b)), rel=1e-12)
    d = np.full(1440, math.nan)
    d[:600], d[840:] = (a * a - b * b)[:600], (a * a - b * b)[600:]
    assert r.troncature is not None
    assert (r.statistique, r.p_valeur) == pytest.approx(dm.statistique_dm(d, r.troncature))


def test_dm_difference_constante_non_nulle_insuffisante() -> None:
    e = np.zeros(400)
    r = dm.diebold_mariano(horaires(400), e, horaires(400), e + 1.0, horizon=6 * H)
    assert r.statut == "insufficient_data" and r.p_valeur is None


@pytest.mark.slow
@pytest.mark.parametrize("phi", [0.8, 0.95])
def test_dm_niveau_sous_hypothese_nulle(phi: float) -> None:
    # Deux sources de même qualité, erreurs AR(1) horaires corrélées entre elles.
    rng = np.random.default_rng(142)
    n, essais = 2000, 400
    rejets = 0
    for _ in range(essais):
        commun = ar1(n, phi, rng)
        r = dm.diebold_mariano(
            horaires(n),
            commun + ar1(n, phi, rng),
            horaires(n),
            commun + ar1(n, phi, rng),
            horizon=24 * H,
        )
        assert r.p_valeur is not None
        rejets += r.p_valeur < 0.05
    assert 0.02 <= rejets / essais <= 0.085  # 5 % ± ~3 erreurs-types de Monte-Carlo


# --- Benjamini-Hochberg ---------------------------------------------------------------------

# Exemple de Benjamini et Hochberg (1995), 15 hypothèses : 4 rejets à q = 0,05.
P_BH_1995 = [0.0001, 0.0004, 0.0019, 0.0095, 0.0201, 0.0278, 0.0298, 0.0344, 0.0459, 0.3240,
             0.4262, 0.5719, 0.6528, 0.7590, 1.000]  # fmt: skip


def test_bh_exemple_publie_1995() -> None:
    ajustees = dm.benjamini_hochberg(P_BH_1995)
    assert sum(q <= 0.05 for q in ajustees) == 4
    rejet, ref, _, _ = multipletests(P_BH_1995, alpha=0.05, method="fdr_bh")
    assert ajustees == pytest.approx(list(ref), rel=1e-12)
    assert int(rejet.sum()) == 4


def test_bh_ordre_d_entree_et_cas_limites() -> None:
    p = [0.04, 0.01, 0.03, 0.02]
    assert dm.benjamini_hochberg(p) == pytest.approx([0.04, 0.04, 0.04, 0.04])
    assert dm.benjamini_hochberg([]) == []
    assert dm.benjamini_hochberg([0.3]) == [0.3]
    with pytest.raises(ValueError):
        dm.benjamini_hochberg([0.5, 1.2])


# --- Rapport --------------------------------------------------------------------------------


def lignes_sources(n: int, ecarts: dict[str, float], graine: int) -> list[Ligne]:
    rng = np.random.default_rng(graine)
    commun = ar1(n, 0.8, rng)
    return [
        Ligne(src, "0-6", 1, t, float(e))
        for src, k in ecarts.items()
        for t, e in zip(horaires(n), k * commun + ar1(n, 0.8, rng), strict=True)
    ]


def test_rapport_dm_et_bh_par_tranche_et_par_perte() -> None:
    # Deux tranches de trois sources : BH doit s'appliquer à chaque (tranche, perte) séparément.
    lignes = lignes_sources(1500, {"A": 0.3, "B": 1.0, "C": 1.0}, 7)
    lignes += [
        Ligne(li.source, "6-24", li.location_id, li.valid_time, li.error)
        for li in lignes_sources(1500, {"A": 1.0, "B": 0.9, "C": 1.0}, 9)
    ]
    inc = construire_incertitude(lignes, replicats=200)
    assert {k[0] for k in inc.tests} == {"0-6", "6-24"} and len(inc.tests) == 6
    for lbin in ("0-6", "6-24"):
        cles = sorted(k for k in inc.tests if k[0] == lbin)
        for perte in ("absolue", "quadratique"):
            bruts = [getattr(inc.tests[k], perte).p_valeur for k in cles]
            assert all(p is not None for p in bruts)
            attendu = dm.benjamini_hochberg([p for p in bruts if p is not None])
            obtenu = [getattr(inc.tests[k], f"p_bh_{perte}") for k in cles]
            assert obtenu == pytest.approx(attendu, rel=1e-12)
    assert inc.tests[("0-6", "A", "B")].verdict == "a_meilleur"


def test_rapport_paire_non_testable_hors_famille_bh() -> None:
    # Tranche 72+ (M = 167) avec 300 instants : DM insuffisant, aucune p ajustée.
    lignes = [
        Ligne(li.source, "72+", li.location_id, li.valid_time, li.error)
        for li in lignes_sources(300, {"A": 0.3, "B": 1.0}, 10)
    ]
    t = construire_incertitude(lignes, replicats=200).tests[("72+", "A", "B")]
    assert t.absolue.statut == "insufficient_data" and t.p_bh_absolue is None
    assert t.verdict == "insufficient_data"


def test_horizons_couvrent_toutes_les_tranches() -> None:
    assert set(HORIZON_TRANCHE) == set(LEAD_BINS)


def test_rapport_affiche_les_colonnes_dm() -> None:
    from wsb.pipeline.rapport import construire_rapport

    lignes = lignes_sources(1500, {"A": 0.3, "B": 1.0}, 8)
    inc = construire_incertitude(lignes, replicats=200)
    texte = formater(construire_rapport(lignes), "air_temperature_2m", T0, T0, inc)
    assert NOTE_FDR in texte
    for colonne in ("verdict", "DM |e|", "p BH |e|", "p BH e²"):
        assert colonne in texte


def test_verdict_exige_ic_bh_et_meme_sens() -> None:
    gagnant = bs.Difference("a_meilleur", 300, 300, 300, 24, 200, 1)
    assert verdict(gagnant, 0.01, -0.2) == "a_meilleur"
    assert verdict(gagnant, 0.20, -0.2) == "tied"
    assert verdict(gagnant, 0.01, +0.2) == "tied"  # DM significatif dans l'autre sens
    assert verdict(gagnant, None, None) == "insufficient_data"
    perdant = bs.Difference("b_meilleur", 300, 300, 300, 24, 200, 1)
    assert verdict(perdant, 0.01, +0.2) == "b_meilleur"
    assert verdict(perdant, 0.01, -0.2) == "tied"
    ex_aequo = bs.Difference("tied", 300, 300, 300, 24, 200, 1)
    assert verdict(ex_aequo, 0.001, -0.2) == "tied"


def test_rapport_effectifs_inegaux_signes_opposes_donne_tied() -> None:
    # Instants pairs : 9 stations où A gagne ; impairs : 1 station où B gagne plus fort.
    # Pondéré par paires (bootstrap) A gagne ; moyenne par instant (DM) B gagne.
    rng = np.random.default_rng(11)
    lignes = []
    for i, instant in enumerate(horaires(1200)):
        stations, ea, eb = (range(9), 0.2, 1.0) if i % 2 == 0 else (range(1), 3.0, 0.2)
        for station in stations:
            lignes.append(Ligne("A", "0-6", station, instant, ea + 0.05 * rng.normal()))
            lignes.append(Ligne("B", "0-6", station, instant, eb + 0.05 * rng.normal()))
    inc = construire_incertitude(lignes, replicats=200)
    d = inc.comparaisons[0][3]
    t = inc.tests[("0-6", "A", "B")]
    assert d.statut == "a_meilleur"
    assert t.absolue.d_moyen is not None and t.absolue.d_moyen > 0
    assert t.verdict == "tied"
