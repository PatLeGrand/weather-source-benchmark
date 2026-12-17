"""Règle de sélection selected / tied / insufficient_data (#199) : cas de référence."""

from dataclasses import replace

import numpy as np
import pytest
from test_pipeline_bootstrap import ar1, horaires

from wsb.pipeline import bootstrap as bs
from wsb.pipeline.rapport import Ligne, construire_incertitude, construire_rapport
from wsb.pipeline.selection import Candidat, decider, entrees_tranche


def c(source: str, mae: float, bas: float, haut: float, n: int = 500) -> Candidat:
    return Candidat(source, n, mae, bs.Intervalle(bas, haut))


def test_gagnant_net() -> None:
    d = decider(
        [c("B", 1.6, 1.5, 1.7), c("A", 1.0, 0.9, 1.1), c("C", 2.0, 1.9, 2.1)],
        {("A", "B"): "a_meilleur", ("A", "C"): "a_meilleur", ("B", "C"): "a_meilleur"},
        plancher=0.2,
    )
    assert d.statut == "selected" and d.retenue == "A"
    assert d.candidats == ("A", "B", "C")
    assert "écart au second (B) 0.6 > plancher 0.2" in d.motif


def test_ic_separes_suffisent_sans_verdict_dm() -> None:
    # Le DM peut manquer (p non calculable) : la séparation des IC suffit à la condition 2.
    d = decider([c("A", 1.0, 0.9, 1.1), c("B", 1.6, 1.5, 1.7)], {}, plancher=0.2)
    assert d.statut == "selected" and d.retenue == "A"


def test_verdict_dm_suffit_si_ic_chevauchants() -> None:
    # Clé dans l'autre sens : (B, A) → b_meilleur désigne A.
    d = decider(
        [c("A", 1.0, 0.8, 1.3), c("B", 1.5, 1.2, 1.8)], {("B", "A"): "b_meilleur"}, plancher=0.2
    )
    assert d.statut == "selected" and d.retenue == "A"


def test_ecart_sous_le_plancher() -> None:
    d = decider(
        [c("A", 1.0, 0.95, 1.05), c("B", 1.3, 1.25, 1.35)], {("A", "B"): "a_meilleur"}, plancher=0.5
    )
    assert d.statut == "tied" and d.retenue is None
    assert d.candidats == ("A", "B")
    assert "B : écart 0.3 ≤ plancher 0.5" in d.motif
    assert "IC chevauchants" not in d.motif


def test_ecart_egal_au_plancher_non_concluant() -> None:
    d = decider([c("A", 1.0, 0.9, 1.1), c("B", 1.5, 1.4, 1.6)], {}, plancher=0.5)
    assert d.statut == "tied"


def test_ic_chevauchants_et_dm_non_significatif() -> None:
    d = decider([c("A", 1.0, 0.7, 1.3), c("B", 1.5, 1.2, 1.8)], {("A", "B"): "tied"}, plancher=0.2)
    assert d.statut == "tied" and d.candidats == ("A", "B")
    assert "B : IC chevauchants et différence non significative (DM HAC, BH)" in d.motif
    assert "plancher" not in d.motif.split("B :")[1]


def test_trois_sources_indiscernables() -> None:
    d = decider(
        [
            c("C", 1.08, 0.95, 1.2),
            c("A", 1.0, 0.9, 1.1),
            c("B", 1.05, 0.92, 1.15),
            c("D", 2.0, 1.9, 2.1),
        ],
        {("A", "B"): "tied", ("A", "C"): "tied", ("A", "D"): "a_meilleur"},
        plancher=0.1,
    )
    assert d.statut == "tied"
    assert d.candidats == ("A", "B", "C")  # D est distinguée, donc absente
    assert d.motif.startswith("3 sources indiscernables de A")
    assert "D :" not in d.motif


def test_n_insuffisant() -> None:
    d = decider(
        [c("A", 1.0, 0.9, 1.1, n=bs.N_MIN - 1), c("B", 2.0, 1.9, 2.1, n=bs.N_MIN - 1)],
        {("A", "B"): "a_meilleur"},
        plancher=0.1,
    )
    assert d.statut == "insufficient_data" and d.retenue is None
    assert d.motif == f"moins de {bs.N_MIN} paires : A, B"


def test_n_differents_acceptes() -> None:
    # Mêmes instants, nombre de runs différent par source : N diffère légitimement.
    d = decider([c("A", 1.0, 0.9, 1.1, n=500), c("B", 2.0, 1.9, 2.1, n=250)], {}, plancher=0.1)
    assert d.statut == "selected" and d.retenue == "A"


def test_n_exactement_200_suffit() -> None:
    d = decider([c("A", 1.0, 0.9, 1.1, n=200), c("B", 2.0, 1.9, 2.1, n=200)], {}, plancher=0.1)
    assert d.statut == "selected"


def test_ic_absent_ou_plancher_absent_ou_source_unique() -> None:
    sans_ic = decider([c("A", 1.0, 0.9, 1.1), Candidat("B", 500, 2.0, None)], {}, plancher=0.1)
    assert sans_ic.statut == "insufficient_data" and "IC du MAE indisponible : B" in sans_ic.motif
    sans_plancher = decider([c("A", 1.0, 0.9, 1.1), c("B", 2.0, 1.9, 2.1)], {}, plancher=None)
    assert sans_plancher.statut == "insufficient_data"
    assert "plancher" in sans_plancher.motif
    seule = decider([c("A", 1.0, 0.9, 1.1)], {}, plancher=0.1)
    assert seule.statut == "insufficient_data" and seule.candidats == ("A",)


def test_entrees_invalides() -> None:
    with pytest.raises(ValueError, match="plancher"):
        decider([c("A", 1.0, 0.9, 1.1), c("B", 2.0, 1.9, 2.1)], {}, plancher=-0.1)
    with pytest.raises(ValueError, match="double"):
        decider([c("A", 1.0, 0.9, 1.1), c("A", 2.0, 1.9, 2.1)], {}, plancher=0.1)
    with pytest.raises(ValueError, match="non fini pour B"):
        decider([c("A", 1.0, 0.9, 1.1), c("B", float("nan"), 1.9, 2.1)], {}, plancher=0.1)


@pytest.mark.parametrize(
    ("verdicts", "motif"),
    [
        ({("A", "B"): "b_meilleur"}, "différence non significative (DM HAC, BH)"),
        ({("A", "B"): "tied"}, "différence non significative (DM HAC, BH)"),
        ({("A", "B"): "insufficient_data"}, "test DM HAC indisponible"),
        ({("B", "A"): "insufficient_data"}, "test DM HAC indisponible"),
        ({}, "test DM HAC indisponible"),
    ],
)
def test_verdict_non_favorable_et_ic_chevauchants(
    verdicts: dict[tuple[str, str], bs.StatutDifference], motif: str
) -> None:
    d = decider([c("A", 1.0, 0.7, 1.3), c("B", 1.5, 1.2, 1.8)], verdicts, plancher=0.1)
    assert d.statut == "tied" and d.candidats == ("A", "B")
    assert f"B : IC chevauchants et {motif}" in d.motif


def test_verdict_dm_seul_suffit_dans_le_sens_direct() -> None:
    # IC chevauchants, clé (A, B) → a_meilleur, écart 0.5 > plancher 0.2.
    d = decider(
        [c("A", 1.0, 0.8, 1.3), c("B", 1.5, 1.2, 1.8)], {("A", "B"): "a_meilleur"}, plancher=0.2
    )
    assert d.statut == "selected" and d.retenue == "A"


def test_plancher_nul() -> None:
    net = decider([c("A", 1.0, 0.9, 1.1), c("B", 1.5, 1.4, 1.6)], {}, plancher=0.0)
    assert net.statut == "selected" and net.retenue == "A"
    # Écart nul : jamais concluant, même avec un plancher nul.
    egaux = decider(
        [c("A", 1.0, 0.9, 1.1), c("B", 1.0, 0.9, 1.1)], {("A", "B"): "a_meilleur"}, plancher=0.0
    )
    assert egaux.statut == "tied"
    assert "écart 0 ≤ plancher 0" in egaux.motif


def test_n_min_surcharge() -> None:
    candidats = [c("A", 1.0, 0.9, 1.1, n=50), c("B", 2.0, 1.9, 2.1, n=50)]
    assert decider(candidats, {}, plancher=0.1, n_min=50).statut == "selected"
    d = decider(candidats, {}, plancher=0.1, n_min=51)
    assert d.statut == "insufficient_data" and d.motif == "moins de 51 paires : A, B"


def test_mae_egaux_departage_par_nom() -> None:
    d = decider([c("B", 1.0, 0.9, 1.1), c("A", 1.0, 0.9, 1.1)], {}, plancher=0.1)
    assert d.statut == "tied" and d.candidats == ("A", "B")
    assert "indiscernables de A" in d.motif


def test_tied_partiel_motifs_combines() -> None:
    d = decider(
        [c("A", 1.0, 0.9, 1.1), c("B", 1.05, 0.95, 1.15), c("C", 1.3, 1.25, 1.35)],
        {("A", "C"): "a_meilleur"},
        plancher=0.5,
    )
    assert d.candidats == ("A", "B", "C")
    assert "B : IC chevauchants et test DM HAC indisponible ; écart" in d.motif
    assert "C : écart 0.3 ≤ plancher 0.5" in d.motif


def test_bout_en_bout_depuis_rapport() -> None:
    """Chaîne réelle : bootstrap + DM/BH de `rapport`, puis décision."""
    rng = np.random.default_rng(16)
    n = 24 * 20
    t = horaires(n)
    ea, eb = ar1(n, 0.6, 1.0, rng), 2.0 * ar1(n, 0.6, 1.0, rng)
    lignes = [Ligne("A", "0-6", 1, ti, float(x)) for ti, x in zip(t, ea, strict=True)]
    lignes += [Ligne("B", "0-6", 1, ti, float(x)) for ti, x in zip(t, eb, strict=True)]
    inc = construire_incertitude(lignes, replicats=200, graine=1)
    candidats, verdicts = entrees_tranche(construire_rapport(lignes), inc, "0-6")
    assert {x.source for x in candidats} == {"A", "B"} and set(verdicts) == {("A", "B")}

    d = decider(candidats, verdicts, plancher=0.1)
    assert d.statut == "selected" and d.retenue == "A"
    # Même données, plancher plus grand que l'écart (≈ 0,8) : pas de conclusion.
    assert decider(candidats, verdicts, plancher=5.0).statut == "tied"
    assert entrees_tranche(construire_rapport(lignes), inc, "6-24") == ([], {})

    # Cellule d'IC absente pour B : candidat sans IC, donc aucune conclusion.
    sans_b = replace(inc, cellules={k: v for k, v in inc.cellules.items() if k[0] != "B"})
    candidats, verdicts = entrees_tranche(construire_rapport(lignes), sans_b, "0-6")
    assert next(x for x in candidats if x.source == "B").ic_mae is None
    d = decider(candidats, verdicts, plancher=0.1)
    assert d.statut == "insufficient_data" and "IC du MAE indisponible : B" in d.motif


# --- Sources jumelles : même modèle sous-jacent (#210) ------------------------------------------


def m(source: str, modele: str | None, mae: float, bas: float, haut: float) -> Candidat:
    return replace(c(source, mae, bas, haut), modele=modele)


# Deux redistributeurs du HRDPS indiscernables, GFS nettement derrière.
JUMELLES = [
    m("ec/hrdps", "hrdps", 1.05, 0.95, 1.15),
    m("om/hrdps", "hrdps", 1.0, 0.9, 1.1),
    m("om/gfs", "gfs", 1.6, 1.5, 1.7),
]


def test_jumelles_le_modele_gagne() -> None:
    d = decider(JUMELLES, {}, plancher=0.1)
    assert d.statut == "selected" and d.retenue == "om/hrdps"
    assert d.candidats == ("om/hrdps", "ec/hrdps", "om/gfs")
    assert "modèle hrdps significativement meilleur que chaque autre modèle" in d.motif
    assert "écart au second (om/gfs) 0.6 > plancher 0.1" in d.motif
    assert "jumelle(s) du même modèle, indiscernable(s) : ec/hrdps : IC chevauchants" in d.motif


def test_sans_modele_les_jumelles_restent_ex_aequo() -> None:
    # Comportement de selection-1 : sans modèle connu, aucune règle des jumelles.
    d = decider([replace(x, modele=None) for x in JUMELLES], {}, plancher=0.1)
    assert d.statut == "tied" and d.candidats == ("om/hrdps", "ec/hrdps")


def test_jumelles_et_autre_modele_indiscernable() -> None:
    icon = m("om/icon", "icon", 1.08, 0.98, 1.18)
    d = decider([*JUMELLES, icon], {}, plancher=0.1)
    assert d.statut == "tied" and d.candidats == ("om/hrdps", "ec/hrdps", "om/icon")


def test_trois_jumelles_et_autre_modele_inconnu_departage() -> None:
    # L'« autre modèle » départagé peut être inconnu : il reste un autre avis.
    d = decider(
        [*JUMELLES[:2], m("x/hrdps", "hrdps", 1.02, 0.92, 1.12), m("owm/f5", None, 1.6, 1.5, 1.7)],
        {},
        plancher=0.1,
    )
    assert d.statut == "selected" and d.retenue == "om/hrdps"
    assert d.candidats == ("om/hrdps", "x/hrdps", "ec/hrdps", "owm/f5")
    assert "écart au second (owm/f5)" in d.motif


def test_jumelles_seules_sans_autre_modele() -> None:
    # Rien ne montre que le modèle bat un autre modèle : pas de conclusion.
    d = decider(JUMELLES[:2], {}, plancher=0.1)
    assert d.statut == "tied"


def test_modele_inconnu_jamais_partage() -> None:
    inconnus = [replace(x, modele=None) for x in JUMELLES[:2]] + [JUMELLES[2]]
    assert decider(inconnus, {}, plancher=0.1).statut == "tied"


def test_jumelle_departagee_ne_bloque_pas() -> None:
    # Une jumelle nettement moins bonne n'empêche pas la règle ; motif classique sans jumelle.
    d = decider(
        [m("om/hrdps", "hrdps", 1.0, 0.9, 1.1), m("ec/hrdps", "hrdps", 1.6, 1.5, 1.7), JUMELLES[2]],
        {},
        plancher=0.1,
    )
    assert d.statut == "selected" and d.retenue == "om/hrdps"
    assert "jumelle" not in d.motif


def test_bout_en_bout_jumelles() -> None:
    """Erreurs quasi identiques pour deux sources du même modèle : chaîne réelle."""
    rng = np.random.default_rng(210)
    n = 24 * 20
    t = horaires(n)
    ea = ar1(n, 0.6, 1.0, rng)
    jumelle = ea + 0.01 * rng.standard_normal(n)
    eb = 2.0 * ar1(n, 0.6, 1.0, rng)
    lignes = []
    for source, erreurs in [("A", ea), ("A2", jumelle), ("B", eb)]:
        lignes += [Ligne(source, "0-6", 1, ti, float(x)) for ti, x in zip(t, erreurs, strict=True)]
    inc = construire_incertitude(lignes, replicats=200, graine=1)
    rapport = construire_rapport(lignes)

    candidats, verdicts = entrees_tranche(rapport, inc, "0-6")
    assert decider(candidats, verdicts, plancher=0.1).statut == "tied"

    modeles = {"A": "modele-a", "A2": "modele-a", "B": "modele-b"}
    candidats, verdicts = entrees_tranche(rapport, inc, "0-6", modeles)
    assert {x.source: x.modele for x in candidats} == modeles
    d = decider(candidats, verdicts, plancher=0.1)
    assert d.statut == "selected" and d.retenue in {"A", "A2"}
    assert "modèle modele-a" in d.motif
