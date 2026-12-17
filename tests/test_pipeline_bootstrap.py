"""Bootstrap circulaire par blocs (#141) : valeurs de référence AR(1), couverture, cas limites."""

import math
from datetime import UTC, datetime, timedelta

import numpy as np
import pytest
from typer.testing import CliRunner

from wsb.cli import app
from wsb.pipeline import bootstrap as bs
from wsb.pipeline.rapport import (
    NOTE_FDR,
    Ligne,
    construire_incertitude,
    construire_rapport,
    formater,
)

T0 = datetime(2026, 1, 1, tzinfo=UTC)
H = timedelta(hours=1)


def ar1(n: int, phi: float, sigma: float, rng: np.random.Generator, mu: float = 0.0) -> bs.Tableau:
    """AR(1) stationnaire `e_t = φ e_{t-1} + η_t`, `η ~ N(0, σ²)`, décalée de `mu`."""
    eta = rng.normal(0.0, sigma, n)
    e = np.empty(n)
    e[0] = rng.normal(0.0, sigma / math.sqrt(1 - phi**2))
    for t in range(1, n):
        e[t] = phi * e[t - 1] + eta[t]
    return e + mu


def horaires(n: int, pas: timedelta = H) -> list[datetime]:
    return [T0 + i * pas for i in range(n)]


def mae_gaussienne(mu: float, s: float) -> float:
    """`E|e|` pour `e ~ N(mu, s²)` (loi normale repliée)."""
    return s * math.sqrt(2 / math.pi) * math.exp(-(mu**2) / (2 * s**2)) + mu * math.erf(
        mu / (s * math.sqrt(2))
    )


# --- Longueur de bloc -----------------------------------------------------------------------


@pytest.mark.parametrize("phi", [0.5, 0.8])
def test_politis_white_proche_theorie_ar1(phi: float) -> None:
    # Théorie AR(1) : G/g(0) = 2φ/(1-φ²), b_CB = (3/2)^(1/3) (G/g)^(2/3) n^(1/3).
    n = 20_000
    theorie = 1.5 ** (1 / 3) * (2 * phi / (1 - phi**2)) ** (2 / 3) * n ** (1 / 3)
    rng = np.random.default_rng(1)
    moyenne = np.mean([bs.longueur_bloc_politis_white(ar1(n, phi, 1.0, rng)) for _ in range(10)])
    assert moyenne == pytest.approx(theorie, rel=0.10)


def test_politis_white_bruit_blanc_et_constante() -> None:
    rng = np.random.default_rng(2)
    assert bs.longueur_bloc_politis_white(rng.normal(size=5000)) < 5
    assert bs.longueur_bloc_politis_white([3.0] * 100) == 1.0
    with pytest.raises(ValueError):
        bs.longueur_bloc_politis_white([1.0])


def test_plancher_24h_converti_en_instants() -> None:
    rng = np.random.default_rng(3)
    e = rng.normal(size=600)  # bruit blanc : Politis-White ≈ 1, le plancher l'emporte
    assert bs.intervalles(horaires(600), e).bloc == 24
    assert bs.intervalles(horaires(600, 3 * H), e).bloc == 8  # pas tri-horaire


# --- Valeurs de référence AR(1) -------------------------------------------------------------


def test_ic_biais_ar1_variance_connue() -> None:
    # Variance de long terme d'un AR(1) : sigma² / (1 - phi)², donc
    # ET(ME) = sigma / ((1 - phi) sqrt(n)).
    n, phi, sigma = 24 * 365, 0.8, 1.0
    attendu = 2 * 1.959964 * sigma / ((1 - phi) * math.sqrt(n))
    rng = np.random.default_rng(4)
    largeurs = []
    for k in range(8):
        r = bs.intervalles(horaires(n), ar1(n, phi, sigma, rng, mu=0.5), graine=k)
        assert r.statut == "ok" and r.me is not None
        largeurs.append(r.me.haut - r.me.bas)
    assert np.mean(largeurs) == pytest.approx(attendu, rel=0.15)


def test_ic_iid_trop_etroit_par_rapport_aux_blocs() -> None:
    # Un bloc de 1 (i.i.d.) sous-estime fortement l'incertitude d'une série autocorrélée.
    n, phi = 24 * 90, 0.8
    rng = np.random.default_rng(5)
    e = ar1(n, phi, 1.0, rng)
    blocs = bs.intervalles(horaires(n), e)
    assert blocs.me is not None and blocs.bloc is not None and blocs.bloc >= 24
    w = np.concatenate(list(bs.poids_bootstrap(n, 1, 1000, np.random.default_rng(0))))
    me_iid = (w @ e) / n
    largeur_iid = float(np.quantile(me_iid, 0.975) - np.quantile(me_iid, 0.025))
    assert largeur_iid < (blocs.me.haut - blocs.me.bas) / 2


def test_reproductible_et_parametrable() -> None:
    rng = np.random.default_rng(6)
    e = ar1(500, 0.6, 1.0, rng)
    a = bs.intervalles(horaires(500), e, replicats=200, graine=7)
    b = bs.intervalles(horaires(500), e, replicats=200, graine=7)
    c = bs.intervalles(horaires(500), e, replicats=200, graine=8)
    assert a == b and a.replicats == 200 and a.graine == 7
    assert a.mae != c.mae


def test_poids_bootstrap_blocs_circulaires() -> None:
    w = np.concatenate(list(bs.poids_bootstrap(10, 4, 50, np.random.default_rng(0))))
    assert w.shape == (50, 10)
    assert np.all(w.sum(axis=1) == 10)  # chaque réplicat a exactement n instants


# --- Cas limites ----------------------------------------------------------------------------


def test_trop_peu_de_paires_insufficient_data() -> None:
    # Pas de 3 h : assez de blocs de 24 h, seul l'effectif manque.
    n = bs.N_MIN - 1
    r = bs.intervalles(horaires(n, 3 * H), np.ones(n))
    assert r.n_instants == n  # 6 jours : les blocs suffisent, seul l'effectif bloque
    # Témoin : exactement N_MIN paires, même pas de 3 h → IC produit.
    bruit = np.random.default_rng(1).normal(size=bs.N_MIN)
    assert bs.intervalles(horaires(bs.N_MIN, 3 * H), bruit).statut == "ok"
    assert r.statut == "insufficient_data"
    assert (r.me, r.mae, r.rmse) == (None, None, None)


def test_trop_peu_d_instants_insufficient_data() -> None:
    # 300 paires mais 30 instants horaires : moins de 3 blocs de 24 h, aucun IC inventé.
    temps = [T0 + (i % 30) * H for i in range(300)]
    r = bs.intervalles(temps, np.random.default_rng(0).normal(size=300))
    assert (r.statut, r.n, r.n_instants, r.bloc) == ("insufficient_data", 300, 30, 24)
    assert r.mae is None


def test_entrees_invalides() -> None:
    with pytest.raises(ValueError, match="fuseau"):
        bs.intervalles([datetime(2026, 1, 1)] * 300, [0.0] * 300)  # noqa: DTZ001
    with pytest.raises(ValueError, match="finies"):
        bs.intervalles(horaires(300), [math.nan] * 300)
    for trop_peu in (0, 1, bs.REPLICATS_MIN - 1):
        with pytest.raises(ValueError, match="réplicats"):
            bs.intervalles(horaires(300), [0.0] * 300, replicats=trop_peu)
        with pytest.raises(ValueError, match="réplicats"):
            bs.difference_appariee(
                horaires(300), [0.0] * 300, horaires(300), [0.0] * 300, replicats=trop_peu
            )


def test_instants_sous_la_seconde_non_fusionnes() -> None:
    # Deux sources décalées de 0,4 s n'ont aucun valid_time commun : rien n'est apparié.
    decales = [t + timedelta(milliseconds=400) for t in horaires(300)]
    d = bs.difference_appariee(horaires(300), [1.0] * 300, decales, [2.0] * 300)
    assert (d.statut, d.n_instants, d.n_a) == ("insufficient_data", 0, 0)


def test_lacune_traitee_comme_temps_reel() -> None:
    # 200 h, lacune de 20 jours, 200 h : la grille horaire couvre 880 créneaux, dont 480 vides.
    temps = horaires(200) + [T0 + (680 + i) * H for i in range(200)]
    e = ar1(400, 0.5, 1.0, np.random.default_rng(17))
    r = bs.intervalles(temps, e)
    assert (r.statut, r.n_instants, r.bloc) == ("ok", 400, 24)
    assert r.mae is not None and r.mae.contient(float(np.mean(np.abs(e))))
    # 60 instants horaires (5 paires chacun) étalés sur 70 h : moins de 3 blocs de 24 h.
    temps_courts = [T0 + i * H for i in range(30)] + [T0 + (40 + i) * H for i in range(30)]
    temps_courts = [t for t in temps_courts for _ in range(5)]
    r = bs.intervalles(temps_courts, np.zeros(300))
    assert (r.statut, r.bloc) == ("insufficient_data", 24)


def test_etendue_sans_observations_ou_grille_demesuree() -> None:
    # 40 h observées (5 paires/h) puis un instant 30 jours plus tard : l'étendue dépasse 3 blocs
    # mais seuls 41 créneaux sont observés, aucun IC.
    temps = [T0 + (i // 5) * H for i in range(200)] + [T0 + 720 * H]
    r = bs.intervalles(temps, np.random.default_rng(18).normal(size=201))
    assert (r.statut, r.bloc, r.mae) == ("insufficient_data", 24, None)
    # Pas médian d'une seconde et lacune de 30 jours : grille refusée sans allocation.
    sec = timedelta(seconds=1)
    temps = [T0 + i * sec for i in range(300)] + [T0 + timedelta(days=30)]
    r = bs.intervalles(temps, np.zeros(301))
    assert (r.statut, r.bloc) == ("insufficient_data", None)


def test_plusieurs_paires_par_instant_regroupees() -> None:
    # Deux runs par instant : l'unité rééchantillonnée est le valid_time (n_instants = n / 2).
    rng = np.random.default_rng(9)
    e = ar1(600, 0.5, 1.0, rng)
    temps = [T0 + (i // 2) * H for i in range(600)]
    r = bs.intervalles(temps, e)
    assert (r.statut, r.n, r.n_instants) == ("ok", 600, 300)
    assert r.mae is not None and r.mae.contient(float(np.mean(np.abs(e))))


# --- Différence appariée --------------------------------------------------------------------


def test_difference_sources_identiques_tied() -> None:
    e = ar1(500, 0.7, 1.0, np.random.default_rng(10))
    d = bs.difference_appariee(horaires(500), e, horaires(500), e)
    assert d.statut == "tied" and d.d_mae == 0.0
    assert d.ic_mae == bs.Intervalle(0.0, 0.0)


def test_difference_appariee_detecte_meilleur_et_intersecte() -> None:
    rng = np.random.default_rng(11)
    e = ar1(800, 0.7, 1.0, rng)
    # B = 1,3 A : MAE_B > MAE_A partout ; B a 100 instants en plus, ignorés (intersection).
    d = bs.difference_appariee(
        horaires(800), e, horaires(900), np.concatenate([1.3 * e, rng.normal(size=100)])
    )
    assert d.statut == "a_meilleur" and d.n_instants == 800 and (d.n_a, d.n_b) == (800, 800)
    assert d.ic_mae is not None and d.ic_mae.haut < 0
    assert d.p_a_meilleur == 1.0
    inverse = bs.difference_appariee(horaires(800), 1.3 * e, horaires(800), e)
    assert inverse.statut == "b_meilleur"


def test_difference_plancher_incertitude_et_donnees_insuffisantes() -> None:
    e = ar1(800, 0.7, 1.0, np.random.default_rng(12))
    d = bs.difference_appariee(horaires(800), e, horaires(800), 1.05 * e, plancher_incertitude=10.0)
    assert d.statut == "tied"  # écart réel mais inférieur au plancher de la station
    # N_MIN - 1 instants communs espacés de 3 h (6 jours) : seul l'effectif manque.
    n = bs.N_MIN - 1
    court = bs.difference_appariee(horaires(800), e, horaires(n, 3 * H), e[: 3 * n : 3])
    assert court.statut == "insufficient_data" and court.ic_mae is None


def test_difference_appariee_plus_etroite_que_non_appariee() -> None:
    # Erreurs fortement corrélées entre A et B : l'appariement retire la variance commune.
    rng = np.random.default_rng(13)
    commun = ar1(24 * 60, 0.8, 1.0, rng, mu=0.3)
    a = commun + rng.normal(0, 0.2, commun.size)
    b = commun + rng.normal(0, 0.2, commun.size)
    d = bs.difference_appariee(horaires(a.size), a, horaires(b.size), b)
    ia, ib = bs.intervalles(horaires(a.size), a), bs.intervalles(horaires(b.size), b)
    assert d.ic_mae is not None and ia.mae is not None and ib.mae is not None
    largeur_non_appariee = math.hypot(ia.mae.haut - ia.mae.bas, ib.mae.haut - ib.mae.bas)
    assert d.ic_mae.haut - d.ic_mae.bas < largeur_non_appariee / 3


# --- Couverture empirique (simulation) ------------------------------------------------------


@pytest.mark.slow
def test_couverture_empirique_ic95_ar1() -> None:
    mu, phi, sigma, n, simulations = 0.5, 0.7, 1.0, 24 * 60, 200
    s = sigma / math.sqrt(1 - phi**2)
    vrais = (mu, mae_gaussienne(mu, s), math.sqrt(mu**2 + s**2))
    rng = np.random.default_rng(14)
    couvert = np.zeros(3)
    for k in range(simulations):
        r = bs.intervalles(horaires(n), ar1(n, phi, sigma, rng, mu), replicats=499, graine=k)
        assert r.me is not None and r.mae is not None and r.rmse is not None
        couvert += [r.me.contient(vrais[0]), r.mae.contient(vrais[1]), r.rmse.contient(vrais[2])]
    taux = couvert / simulations
    # Percentile + blocs : légère sous-couverture connue ; ET Monte-Carlo ≈ 1,5 point.
    assert np.all(taux >= 0.88) and np.all(taux <= 0.99), taux


@pytest.mark.slow
def test_couverture_empirique_difference_appariee() -> None:
    # A et B indépendants de même loi : ΔMAE vrai = 0.
    n, simulations = 24 * 60, 150
    rng = np.random.default_rng(15)
    couvert = 0
    for k in range(simulations):
        a, b = ar1(n, 0.7, 1.0, rng, 0.3), ar1(n, 0.7, 1.0, rng, 0.3)
        d = bs.difference_appariee(horaires(n), a, horaires(n), b, replicats=499, graine=k)
        assert d.ic_mae is not None
        couvert += d.ic_mae.contient(0.0)
    assert 0.88 <= couvert / simulations <= 0.99


# --- Rapport CLI ----------------------------------------------------------------------------


def test_rapport_avec_incertitude() -> None:
    rng = np.random.default_rng(16)
    n = 24 * 20
    ea, eb = ar1(n, 0.6, 1.0, rng), 2.0 * ar1(n, 0.6, 1.0, rng)
    lignes = [Ligne("A", "0-6", 1, t, float(x)) for t, x in zip(horaires(n), ea, strict=True)]
    lignes += [Ligne("B", "0-6", 1, t, float(x)) for t, x in zip(horaires(n), eb, strict=True)]
    lignes += [Ligne("A", "6-24", 1, T0, 1.0)]  # cellule trop petite
    inc = construire_incertitude(lignes, replicats=200, graine=1)
    assert inc.cellules[("A", "0-6")].statut == "ok"
    assert inc.cellules[("A", "6-24")].statut == "insufficient_data"
    assert [(lb, a, b) for lb, a, b, _ in inc.comparaisons] == [("0-6", "A", "B")]
    assert inc.comparaisons[0][3].statut == "a_meilleur"

    texte = formater(construire_rapport(lignes), "temperature_2m", T0, T0 + n * H, inc)
    assert texte.splitlines()[0].startswith("IC 95 % : bootstrap circulaire par blocs")
    assert "B = 200, graine = 1" in texte.splitlines()[0]
    assert NOTE_FDR in texte and "Plancher d'incertitude de la station non fourni" in texte
    assert "insufficient_data" in texte and "a_meilleur" in texte

    # Un plancher supérieur à l'écart observé rend la comparaison indiscernable.
    avec_plancher = construire_incertitude(lignes, replicats=200, graine=1, plancher=5.0)
    assert avec_plancher.comparaisons[0][3].statut == "tied"
    texte = formater(construire_rapport(lignes), "temperature_2m", T0, T0 + n * H, avec_plancher)
    assert "Plancher d'incertitude de la station : 5" in texte


def test_cli_replicats_insuffisants() -> None:
    res = CliRunner().invoke(
        app, ["report", "--variable", "temperature", "--since", "30d", "--replicats", "10"]
    )
    assert res.exit_code == 2
