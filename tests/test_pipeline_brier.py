"""Score de Brier, BSS, diagramme de fiabilité et IC de la pluie (#208).

Valeurs de référence calculées à la main dans les commentaires.
"""

from datetime import UTC, datetime, timedelta

import pytest

from wsb.pipeline import bootstrap as bs
from wsb.pipeline.precipitations import (
    CLASSES_FIABILITE,
    MOTIF_AUTRE_SEUIL,
    MOTIF_SANS_INSTANT_COMMUN,
    MOTIF_SANS_PROBABILITE,
    Exclusion,
    Ligne,
    LigneProba,
    brier,
    classe_fiabilite,
    construire_brier,
    diagramme_fiabilite,
    scorer,
    sources_presentes,
)

T = datetime(2026, 11, 1, 12, tzinfo=UTC)
H = timedelta(hours=1)

# Seuil 0,2 mm : cumuls observés [0, 0,5, 0, 1,2, 0,2, 0] → o = [0, 1, 0, 1, 1, 0].
PROBAS = [0.0, 0.1, 0.3, 0.7, 1.0, 0.7]
CUMULS = [0.0, 0.5, 0.0, 1.2, 0.2, 0.0]
EVENEMENTS = [c >= 0.2 for c in CUMULS]
# (p - o)² = 0 ; 0,81 ; 0,09 ; 0,09 ; 0 ; 0,49 → Σ = 1,48 ; BS = 1,48 / 6.
BS_REF = 1.48 / 6
# ō = 3 / 6 = 0,5 ; BS_clim = 0,25 ; BSS = 1 - (1,48 / 6) / 0,25 = 0,02 / 1,5 = 1 / 75.
BSS_REF = 1 / 75


def test_brier_reference() -> None:
    assert brier(PROBAS, EVENEMENTS) == pytest.approx(BS_REF)
    assert brier([1.0, 0.0], [True, False]) == 0.0  # prévision parfaite
    assert brier([0.0, 1.0], [True, False]) == 1.0  # toujours à contre-sens


def test_brier_entrees_invalides() -> None:
    with pytest.raises(ValueError, match="même longueur"):
        brier([0.5], [True, False])
    with pytest.raises(ValueError, match="au moins une paire"):
        brier([], [])
    for p in (-0.1, 1.01, float("nan")):
        with pytest.raises(ValueError, match="hors de"):
            brier([p], [True])


@pytest.mark.parametrize(
    ("p", "k"),
    [
        (0.0, 0),
        (0.049, 0),
        (0.05, 1),
        (0.1, 1),
        (0.3, 3),
        (0.7, 7),
        (0.94, 9),
        (0.95, 10),
        (1.0, 10),
    ],
)
def test_classe_fiabilite(p: float, k: int) -> None:
    assert classe_fiabilite(p) == k


def test_diagramme_fiabilite_reference() -> None:
    classes = diagramme_fiabilite(PROBAS, EVENEMENTS)
    assert len(classes) == CLASSES_FIABILITE
    assert [c.centre for c in classes] == pytest.approx([k / 10 for k in range(11)])
    attendu = {
        0: (1, 0.0, 0.0),
        1: (1, 0.1, 1.0),
        3: (1, 0.3, 0.0),
        7: (2, 0.7, 0.5),  # deux annonces à 70 % : une seule pluie
        10: (1, 1.0, 1.0),
    }
    for k, c in enumerate(classes):
        if k in attendu:
            n, p, f = attendu[k]
            assert (c.n, c.frequence_observee) == (n, f)
            assert c.p_moyenne == pytest.approx(p)
        else:  # classe vide : effectif nul, rien d'inventé
            assert (c.n, c.p_moyenne, c.frequence_observee) == (0, None, None)
    assert sum(c.n for c in classes) == len(PROBAS)


def test_scorer_reference_sans_ic_sous_n_min() -> None:
    temps = [T + i * H for i in range(len(PROBAS))]
    s = scorer(temps, PROBAS, EVENEMENTS)
    assert s.n == 6
    assert s.brier == pytest.approx(BS_REF)
    assert s.frequence_observee == 0.5
    assert s.brier_climatologie == 0.25
    assert s.bss == pytest.approx(BSS_REF)
    assert s.statut_ic == "insufficient_data"
    assert s.ic_brier is None
    assert s.fiabilite == diagramme_fiabilite(PROBAS, EVENEMENTS)


def test_bss_non_defini_si_climatologie_parfaite() -> None:
    temps = [T, T + H]
    assert scorer(temps, [0.2, 0.0], [False, False]).bss is None
    assert scorer(temps, [0.9, 1.0], [True, True]).bss is None


def test_ic_bootstrap_par_blocs_sur_le_brier() -> None:
    # 20 jours horaires, motif de 24 h répété : annonces de 0 à 0,9, pluie quand p >= 0,5
    # sauf une heure sur trois.
    n = 480
    temps = [T + i * H for i in range(n)]
    probas = [(i % 10) / 10 for i in range(n)]
    evenements = [p >= 0.5 and i % 3 != 0 for i, p in enumerate(probas)]
    s = scorer(temps, probas, evenements)
    assert s.statut_ic == "ok"
    assert s.ic_brier is not None
    assert s.ic_brier.bas <= s.brier <= s.ic_brier.haut
    # Le BS est le carré moyen de e = p - o : son IC est le carré de l'IC du RMSE de e.
    ref = bs.intervalles(temps, [p - o for p, o in zip(probas, evenements, strict=True)])
    assert ref.rmse is not None
    assert s.ic_brier.bas == pytest.approx(ref.rmse.bas**2)
    assert s.ic_brier.haut == pytest.approx(ref.rmse.haut**2)
    assert (s.bloc, s.replicats, s.graine) == (ref.bloc, bs.REPLICATS, bs.GRAINE)
    assert s.bloc is not None and s.bloc >= 24  # plancher de 24 h : blocs, pas i.i.d.


def _proba(source: str, i: int, seuil: float, p: float, cumul: float) -> LigneProba:
    return LigneProba("S1", source, "0-6", T + i * H, seuil, p, cumul)


def test_construire_brier_intersection_et_exclusions() -> None:
    cumuls = [0.0, 0.4, 2.0, 0.0]  # t0..t3
    lignes = [
        # A : probabilité de >= 0,2 mm, t0..t2.
        *(_proba("a/m", i, 0.2, p, cumuls[i]) for i, p in [(0, 0.1), (1, 0.6), (2, 0.9)]),
        # B : >= 0,2 mm et >= 1 mm, t1..t3.
        *(_proba("b/m", i, 0.2, p, cumuls[i]) for i, p in [(1, 1.0), (2, 0.5), (3, 0.2)]),
        *(_proba("b/m", i, 1.0, p, cumuls[i]) for i, p in [(1, 0.4), (2, 0.4), (3, 0.0)]),
    ]
    paires = [
        Ligne("S1", src, "0-6", T + i * H, 0.0, cumuls[i])
        for src in ("a/m", "b/m", "c/m")
        for i in range(4)
    ]
    cellules, exclusions = construire_brier(lignes, sources_presentes(paires))

    assert [(c.source, c.seuil) for c in cellules] == [("a/m", 0.2), ("b/m", 0.2), ("b/m", 1.0)]
    a, b, b1 = (c.score for c in cellules)
    # Seuil 0,2 : intersection t1, t2 (o = 1, 1). A : (0,6 - 1)² + (0,9 - 1)² = 0,17 → 0,085.
    assert a.n == 2 and a.brier == pytest.approx(0.085)
    # B : (1 - 1)² + (0,5 - 1)² = 0,25 → 0,125. ō = 1 : BSS non défini.
    assert b.n == 2 and b.brier == pytest.approx(0.125)
    assert a.bss is None and b.bss is None
    # Seuil 1 mm, B seule : t1..t3, o = 0, 1, 0 → 0,16 + 0,36 + 0 = 0,52 → 0,52 / 3.
    # ō = 1/3, BS_clim = 2/9 ; BSS = 1 - (0,52 / 3) / (2 / 9) = 1 - 0,78 = 0,22.
    assert b1.n == 3 and b1.brier == pytest.approx(0.52 / 3)
    assert b1.bss == pytest.approx(0.22)
    assert all(c.score.statut_ic == "insufficient_data" for c in cellules)

    assert exclusions == [
        Exclusion("S1", "a/m", "0-6", 1.0, MOTIF_AUTRE_SEUIL),
        Exclusion("S1", "c/m", "0-6", None, MOTIF_SANS_PROBABILITE),
    ]


def test_construire_brier_sans_instant_commun() -> None:
    lignes = [_proba("a/m", 0, 0.2, 0.5, 0.0), _proba("b/m", 1, 0.2, 0.5, 0.0)]
    cellules, exclusions = construire_brier(lignes)
    assert cellules == []
    assert [(e.source, e.seuil, e.motif) for e in exclusions] == [
        ("a/m", 0.2, MOTIF_SANS_INSTANT_COMMUN),
        ("b/m", 0.2, MOTIF_SANS_INSTANT_COMMUN),
    ]


def test_construire_brier_tri_par_tranche_et_aucune_probabilite() -> None:
    lignes = [LigneProba("S1", "a/m", lbin, T, 0.2, 0.5, 1.0) for lbin in ("72+", "0-6", "24-48")]
    cellules, _ = construire_brier(lignes)
    assert [c.lead_bin for c in cellules] == ["0-6", "24-48", "72+"]
    # Aucune source probabiliste : tout est exclu, rien n'est compté comme p = 0.
    cellules, exclusions = construire_brier([], {("S1", "0-6", "c/m")})
    assert cellules == []
    assert exclusions == [Exclusion("S1", "c/m", "0-6", None, MOTIF_SANS_PROBABILITE)]


def test_construire_brier_valide_les_entrees() -> None:
    with pytest.raises(ValueError, match="hors de"):
        construire_brier([_proba("a/m", 0, 0.2, 1.5, 0.0)])
    with pytest.raises(ValueError, match="non finie"):
        construire_brier([_proba("a/m", 0, 0.2, 0.5, float("nan"))])
