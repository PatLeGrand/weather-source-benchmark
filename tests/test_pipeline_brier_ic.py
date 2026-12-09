"""IC du BSS et comparaison appariée du Brier entre sources (#233).

Références calculées indépendamment de l'agrégation du code : boucles Python sur les poids de
`bootstrap.poids_bootstrap` (testés à part), ou valeurs exactes à la main.
"""

from datetime import UTC, datetime, timedelta

import numpy as np
import pytest

from wsb.pipeline import bootstrap as bs
from wsb.pipeline import precipitations as pr
from wsb.pipeline.multimodeles import formater

T = datetime(2026, 11, 1, tzinfo=UTC)
H = timedelta(hours=1)
N = 480  # 20 jours horaires : 20 blocs de 24 h au plancher
TEMPS = [T + i * H for i in range(N)]
PROBAS = [(i % 10) / 10 for i in range(N)]
# Pluie quand p >= 0,5 sauf une heure sur trois : ō = 160 / 480 = 1/3.
EVENEMENTS = [p >= 0.5 and i % 3 != 0 for i, p in enumerate(PROBAS)]


def _quantiles(valeurs: list[float]) -> tuple[float, float]:
    bas, haut = np.quantile(np.array(valeurs), [0.025, 0.975])
    return float(bas), float(haut)


def _poids(bloc: int) -> list[list[float]]:
    rng = np.random.default_rng(bs.GRAINE)
    lots = bs.poids_bootstrap(N, bloc, bs.REPLICATS, rng)
    return [list(map(float, w)) for lot in lots for w in lot]


def _brier_bss_naifs(w: list[float], p: list[float], o: list[bool]) -> tuple[float, float]:
    n = sum(w)
    score = sum(wi * (pi - oi) ** 2 for wi, pi, oi in zip(w, p, o, strict=True)) / n
    o_barre = sum(wi * oi for wi, oi in zip(w, o, strict=True)) / n
    return score, 1 - score / (o_barre * (1 - o_barre))


def test_ic_du_bss_reference_independante() -> None:
    s = pr.scorer(TEMPS, PROBAS, EVENEMENTS)
    assert s.statut_ic == "ok" and s.bloc is not None
    assert s.ic_brier is not None and s.ic_bss is not None and s.bss is not None
    scores, bss = zip(
        *(_brier_bss_naifs(w, PROBAS, EVENEMENTS) for w in _poids(s.bloc)), strict=True
    )
    assert (s.ic_brier.bas, s.ic_brier.haut) == pytest.approx(_quantiles(list(scores)))
    assert (s.ic_bss.bas, s.ic_bss.haut) == pytest.approx(_quantiles(list(bss)))
    assert s.ic_bss.bas <= s.bss <= s.ic_bss.haut
    # Même bloc et mêmes poids que l'IC historique du Brier (RMSE de e = p - o, au carré).
    ref = bs.intervalles(TEMPS, [p - o for p, o in zip(PROBAS, EVENEMENTS, strict=True)])
    assert ref.bloc == s.bloc and ref.rmse is not None
    assert s.ic_brier.bas == pytest.approx(ref.rmse.bas**2, rel=1e-3)


def test_bss_sans_ic_si_un_replicat_n_a_pas_de_pluie() -> None:
    # Une seule heure de pluie sur 480 : bien des réplicats n'en tirent aucune (ō = 0), leur BSS
    # n'est pas défini ; l'IC du BSS est refusé plutôt que calculé sur les seuls réplicats pluvieux.
    evenements = [i == 100 for i in range(N)]
    probas = [0.05] * N
    s = pr.scorer(TEMPS, probas, evenements)
    assert s.statut_ic == "ok" and s.ic_brier is not None
    assert s.bss is not None and s.ic_bss is None
    cellule = pr.CelluleBrier("S1", "src", "0-6", 1.0, s)
    (ligne,) = [
        li for li in formater([cellule], [], [], T, T + N * H).splitlines() if li.startswith("S1 ")
    ]
    assert ligne.endswith(" n/d")


def test_bss_sans_ic_si_un_replicat_n_a_que_de_la_pluie() -> None:
    # Pluie à toutes les heures sauf une : des réplicats ont ō = 1, BSS non défini.
    evenements = [i != 100 for i in range(N)]
    s = pr.scorer(TEMPS, [0.95] * N, evenements)
    assert s.statut_ic == "ok" and s.bss is not None and s.ic_bss is None


def test_bss_sans_ic_si_climatologie_parfaite_ou_trop_peu_de_paires() -> None:
    toujours = pr.scorer(TEMPS, [0.9] * N, [True] * N)  # ō = 1 : BSS non défini
    assert toujours.statut_ic == "ok" and toujours.bss is None and toujours.ic_bss is None
    court = pr.scorer(TEMPS[:10], PROBAS[:10], EVENEMENTS[:10])  # sous N_MIN
    assert court.statut_ic == "insufficient_data"
    assert court.bss is not None and court.ic_bss is None and court.ic_brier is None


def test_bss_et_son_ic_affiches() -> None:
    s = pr.scorer(TEMPS, PROBAS, EVENEMENTS)
    assert s.bss is not None and s.ic_bss is not None
    cellule = pr.CelluleBrier("S1", "src", "0-6", 1.0, s)
    texte = formater([cellule], [], [], T, T + N * H)
    attendu = f"{s.bss:.3f} [{s.ic_bss.bas:.3f}, {s.ic_bss.haut:.3f}]"
    assert any(li.startswith("S1 ") and li.endswith(attendu) for li in texte.splitlines())
    texte.encode("cp1252")


# --- Comparaison appariée -------------------------------------------------------------------


def test_difference_exacte_source_parfaite_contre_constante() -> None:
    # A annonce exactement l'événement : BS_A = 0 sur tout réplicat. B annonce 0,5 : BS_B = 0,25
    # sur tout réplicat. ΔBS = -0,25 exactement, IC dégénéré, P(A meilleur) = 1.
    o = EVENEMENTS
    d = bs.difference_brier(TEMPS, [float(x) for x in o], o, TEMPS, [0.5] * N, o)
    assert d.statut == "a_meilleur"
    assert d.d_brier == pytest.approx(-0.25)
    assert d.ic is not None and (d.ic.bas, d.ic.haut) == pytest.approx((-0.25, -0.25))
    assert d.p_a_meilleur == 1.0
    assert (d.n_a, d.n_b, d.n_instants) == (N, N, N)


def test_difference_sources_identiques_tied() -> None:
    d = bs.difference_brier(TEMPS, PROBAS, EVENEMENTS, TEMPS, PROBAS, EVENEMENTS)
    assert d.statut == "tied" and d.d_brier == 0.0
    assert d.ic is not None and d.ic.contient(0.0)
    assert d.p_a_meilleur == 0.5  # ex æquo sur chaque réplicat : point partagé
    parfaite = [float(x) for x in EVENEMENTS]
    deux_parfaites = bs.difference_brier(TEMPS, parfaite, EVENEMENTS, TEMPS, parfaite, EVENEMENTS)
    assert deux_parfaites.p_a_meilleur == 0.5


def test_difference_reference_independante() -> None:
    # A : PROBAS ; B : climatologie constante 1/3.
    # BS_A par cycle de 10 h (motif uniforme sur 30 h) : p < 0,5 sans pluie → Σp² = 0,30 ;
    # p >= 0,5 pluvieux 2 fois sur 3 → Σ [2/3 (1 - p)² + 1/3 p²] = 2/3 * 0,55 + 1/3 * 2,55.
    # BS_A = (0,30 + 0,55 * 2/3 + 2,55 / 3) / 10 = 91/600.
    # BS_B = ō (1 - ō) + (1/3 - ō)² = 2/9 puisque ō = 160/480 = 1/3. ΔBS = -127/1800.
    b = [1 / 3] * N
    d = bs.difference_brier(TEMPS, PROBAS, EVENEMENTS, TEMPS, b, EVENEMENTS)
    assert d.bloc is not None and d.ic is not None and d.p_a_meilleur is not None
    assert d.d_brier == pytest.approx(-127 / 1800)
    ecarts, a_gagne = [], 0
    for w in _poids(d.bloc):
        ra, _ = _brier_bss_naifs(w, PROBAS, EVENEMENTS)
        rb, _ = _brier_bss_naifs(w, b, EVENEMENTS)
        ecarts.append(ra - rb)
        a_gagne += ra < rb
    assert (d.ic.bas, d.ic.haut) == pytest.approx(_quantiles(ecarts))
    assert d.p_a_meilleur == pytest.approx(a_gagne / bs.REPLICATS)
    assert d.ic.haut < 0 and d.statut == "a_meilleur"


def test_difference_sur_les_instants_communs_et_insuffisante() -> None:
    pairs = TEMPS[::2]
    d = bs.difference_brier(TEMPS, PROBAS, EVENEMENTS, pairs, [0.5] * len(pairs), EVENEMENTS[::2])
    assert (d.n_a, d.n_b, d.n_instants) == (N // 2, N // 2, N // 2)
    petit = bs.difference_brier(
        TEMPS[:10], PROBAS[:10], EVENEMENTS[:10], TEMPS[:10], PROBAS[:10], EVENEMENTS[:10]
    )
    assert petit.statut == "insufficient_data" and petit.ic is None and petit.p_a_meilleur is None


def test_comparer_brier_par_paire_de_sources() -> None:
    def lignes(source: str, probas: list[float], station: str = "S1") -> list[pr.LigneProba]:
        return [
            pr.LigneProba(station, source, "0-6", t, 1.0, p, 2.0 if o else 0.0)
            for t, p, o in zip(TEMPS, probas, EVENEMENTS, strict=True)
        ]

    parfaite = [float(x) for x in EVENEMENTS]
    toutes = (
        lignes("b/const", [0.5] * N)
        + lignes("a/parfaite", parfaite)
        + lignes("c/seule", PROBAS, "S2")
    )
    (k,) = pr.comparer_brier(toutes)
    assert (k.station, k.lead_bin, k.seuil, k.source_a, k.source_b) == (
        "S1",
        "0-6",
        1.0,
        "a/parfaite",
        "b/const",
    )
    assert k.difference.statut == "a_meilleur"
    assert k.difference.d_brier == pytest.approx(-0.25)
    texte = formater([], [], [], T, T + N * H, [k])
    assert "S1 0-6 1 mm : a/parfaite vs b/const : écart -0.2500 [-0.2500, -0.2500], " in texte
    assert "P(A meilleur) 1.00, a_meilleur" in texte
    texte.encode("cp1252")
    assert "aucune : moins de deux sources" in formater([], [], [], T, T + H)


def test_comparer_brier_trois_sources_instants_communs_par_paire() -> None:
    # C ne couvre que les 96 premières heures : A/B sont comparées sur leurs 480 heures communes,
    # A/C et B/C sur 96.
    def lignes(source: str, probas: list[float], n: int = N) -> list[pr.LigneProba]:
        return [
            pr.LigneProba("S1", source, "0-6", t, 1.0, p, 2.0 if o else 0.0)
            for t, p, o in list(zip(TEMPS, probas, EVENEMENTS, strict=True))[:n]
        ]

    toutes = lignes("c", PROBAS, 96) + lignes("b", [0.5] * N) + lignes("a", PROBAS)
    k = pr.comparer_brier(toutes)
    assert [(x.source_a, x.source_b, x.difference.n_instants) for x in k] == [
        ("a", "b", N),
        ("a", "c", 96),
        ("b", "c", 96),
    ]
