"""Sélection de la pluie par ETS apparié (#220), contre des valeurs calculées à la main."""

import math
from collections.abc import Callable
from datetime import UTC, datetime, timedelta

import numpy as np
import pytest
from typer.testing import CliRunner

from wsb.cli import app
from wsb.pipeline import bootstrap as bs
from wsb.pipeline import diebold_mariano as dm
from wsb.pipeline import precipitations as pr
from wsb.pipeline import selection_pluie as sp

T0 = datetime(2026, 11, 1, tzinfo=UTC)
H = timedelta(hours=1)
N = 720  # 30 jours horaires
INSTANTS = [T0 + k * H for k in range(N)]
PLUIE = [k % 7 == 0 for k in range(N)]  # 103 heures de pluie
REP = 400  # réplicats : assez pour les quantiles, test rapide


def _source(prevu: Callable[[int], bool]) -> list[bool]:
    return [prevu(k) for k in range(N)]


PARFAITE = _source(lambda k: PLUIE[k])
JAMAIS = _source(lambda k: False)
# Toutes les pluies prévues, plus 2 fausses alertes sur 7 heures.
BAVARDE = _source(lambda k: PLUIE[k] or k % 7 in (1, 2))


def _lignes(station: str, lead: str, sources: dict[str, list[bool]]) -> list[pr.Ligne]:
    return [
        pr.Ligne(station, src, lead, t, 1.0 if f else 0.0, 1.0 if o else 0.0)
        for src, prevu in sources.items()
        for t, f, o in zip(INSTANTS, prevu, PLUIE, strict=True)
    ]


# --- ETS ---------------------------------------------------------------------------------------


def test_ets_valeur_de_reference() -> None:
    # H = 10, FA = 5, M = 5, CN = 80 : He = 15 * 15 / 100 = 2,25 ; ETS = 7,75 / 17,75.
    sommes = np.array([100.0, 10.0, 5.0, 5.0])
    assert float(bs.ets(sommes)) == pytest.approx(7.75 / 17.75)
    assert float(bs.ets(sommes)) == pytest.approx(pr.Contingence(10, 5, 5, 80).ets)
    # Ni pluie prévue ni observée : non défini ; jamais prévue mais observée : 0.
    assert math.isnan(float(bs.ets(np.array([50.0, 0.0, 0.0, 0.0]))))
    assert float(bs.ets(np.array([50.0, 0.0, 0.0, 7.0]))) == 0.0


def test_jamais_de_pluie_n_est_pas_recompense() -> None:
    # Taux d'erreur : JAMAIS 103/720 < BAVARDE 206/720, mais ETS : 0 contre 58,8 / 264,8.
    h, fa = 103, 206
    hasard = h * (h + fa) / N
    attendu = (h - hasard) / (h + fa - hasard)
    assert attendu == pytest.approx(0.2220, abs=1e-4)
    m = bs.probabilites_meilleur_ets(
        {"bavarde": (INSTANTS, BAVARDE, PLUIE), "jamais": (INSTANTS, JAMAIS, PLUIE)},
        replicats=REP,
    )
    assert m.ets["bavarde"] == pytest.approx(attendu)
    assert m.ets["jamais"] == 0.0
    assert m.p == {"bavarde": 1.0, "jamais": 0.0}


# --- Différence appariée ---------------------------------------------------------------------


def test_difference_parfaite_contre_jamais() -> None:
    d = bs.difference_ets(INSTANTS, PARFAITE, PLUIE, INSTANTS, JAMAIS, PLUIE, replicats=REP)
    assert d.statut == "a_meilleur"
    assert d.d_ets == pytest.approx(1.0)  # ETS 1 contre 0
    assert d.ic == bs.Intervalle(1.0, 1.0)
    # Aucun réplicat Δ* <= 0 : p = 2 (0 + 1) / (B + 1), jamais 0.
    assert d.replicats_valides == REP
    assert (d.p_valeur, d.p_a_meilleur) == (2 / (REP + 1), 1.0)
    # Sens inverse : B meilleur, ΔETS négatif.
    r = bs.difference_ets(INSTANTS, JAMAIS, PLUIE, INSTANTS, PARFAITE, PLUIE, replicats=REP)
    assert (r.statut, r.d_ets, r.p_a_meilleur) == ("b_meilleur", -1.0, 0.0)


def test_difference_sources_identiques_tied() -> None:
    d = bs.difference_ets(INSTANTS, BAVARDE, PLUIE, INSTANTS, BAVARDE, PLUIE, replicats=REP)
    assert (d.statut, d.d_ets, d.ic) == ("tied", 0.0, bs.Intervalle(0.0, 0.0))
    assert (d.p_valeur, d.p_a_meilleur) == (1.0, 0.5)


def test_difference_sur_les_instants_communs_et_seuil_n_min() -> None:
    # B n'a que la seconde moitié : la comparaison porte sur ces 360 heures.
    moitie = slice(N // 2, None)
    d = bs.difference_ets(
        INSTANTS, PARFAITE, PLUIE, INSTANTS[moitie], JAMAIS[moitie], PLUIE[moitie], replicats=REP
    )
    assert (d.n_a, d.n_b, d.n_instants) == (360, 360, 360)
    court = slice(0, bs.N_MIN - 1)
    d = bs.difference_ets(
        INSTANTS[court], PARFAITE[court], PLUIE[court], INSTANTS, JAMAIS, PLUIE, replicats=REP
    )
    assert d.statut == "insufficient_data" and d.ic is None and d.p_valeur is None


def test_p_meilleur_ex_aequo_partages() -> None:
    m = bs.probabilites_meilleur_ets(
        {
            "a": (INSTANTS, PARFAITE, PLUIE),
            "b": (INSTANTS, PARFAITE, PLUIE),
            "c": (INSTANTS, JAMAIS, PLUIE),
        },
        replicats=REP,
    )
    assert m.statut == "ok"
    assert m.p == {"a": 0.5, "b": 0.5, "c": 0.0}
    assert bs.probabilites_meilleur_ets(
        {"a": (INSTANTS, PARFAITE, PLUIE)}, replicats=REP
    ).statut == ("source_unique")


# --- Règle de décision ---------------------------------------------------------------------


def test_selection_retient_la_meilleure() -> None:
    lignes = _lignes("sta", "0-6", {"x/a": BAVARDE, "y/b": JAMAIS, "z/c": PARFAITE})
    (d,) = sp.selectionner(lignes, replicats=REP)
    assert (d.statut, d.retenue, d.seuil) == ("selected", "z/c", 0.2)
    assert [c.source for c in d.candidats] == ["z/c", "x/a", "y/b"]
    assert [c.p_meilleur for c in d.candidats] == [1.0, 0.0, 0.0]
    assert {x.autre for x in d.comparaisons} == {"x/a", "y/b"}
    assert "ETS significativement plus grand" in d.motif


def test_selection_ex_aequo_sans_modele_et_regle_des_jumelles() -> None:
    sources = {"p1/gfs": PARFAITE, "p2/gfs": PARFAITE, "z/c": JAMAIS}
    (d,) = sp.selectionner(_lignes("sta", "0-6", sources), replicats=REP)
    assert (d.statut, d.retenue) == ("tied", None)
    assert "p2/gfs" in d.motif
    # Même modèle numérique : la jumelle n'empêche pas de retenir le modèle.
    modeles = {"p1/gfs": "gfs", "p2/gfs": "gfs", "z/c": "c"}
    (d,) = sp.selectionner(_lignes("sta", "0-6", sources), modeles, replicats=REP)
    assert (d.statut, d.retenue) == ("selected", "p1/gfs")
    assert "modèle gfs" in d.motif


def test_selection_insuffisante_et_source_unique() -> None:
    tout = _lignes("sta", "0-6", {"a/a": PARFAITE, "b/b": JAMAIS})
    lignes = [li for li in tout if li.valid_time < T0 + (bs.N_MIN - 1) * H]
    (d,) = sp.selectionner(lignes, replicats=REP)
    assert d.statut == "insufficient_data"
    assert f"moins de {bs.N_MIN} paires" in d.motif
    (d,) = sp.selectionner(_lignes("sta", "0-6", {"a/a": PARFAITE}), replicats=REP)
    assert (d.statut, d.motif) == ("insufficient_data", "moins de deux sources dans la cellule")


def test_benjamini_hochberg_sur_toutes_les_cellules() -> None:
    lignes = [
        *_lignes("sta", "0-6", {"a/a": PARFAITE, "b/b": BAVARDE}),
        *_lignes("sta", "6-24", {"a/a": BAVARDE, "b/b": BAVARDE}),
    ]
    decisions = sp.selectionner(lignes, replicats=REP)
    assert [(d.lead_bin, d.statut) for d in decisions] == [("0-6", "selected"), ("6-24", "tied")]
    brutes = [d.comparaisons[0].difference.p_valeur for d in decisions]
    assert all(p is not None for p in brutes)
    attendues = dm.benjamini_hochberg([p for p in brutes if p is not None])
    assert [d.comparaisons[0].p_bh for d in decisions] == attendues


def test_seuil_inclusif_et_formatage() -> None:
    # Cumul exactement 0,2 mm : pluie (seuil inclusif, comme #125).
    lignes = [
        pr.Ligne("sta", src, "0-6", t, 0.2 if f else 0.0, 0.2 if o else 0.0)
        for src, prevu in {"a/a": PARFAITE, "b/b": JAMAIS}.items()
        for t, f, o in zip(INSTANTS, prevu, PLUIE, strict=True)
    ]
    decisions = sp.selectionner(lignes, replicats=REP)
    assert decisions[0].retenue == "a/a"
    texte = sp.formater(decisions, T0, T0 + N * H)
    assert texte.startswith("Sans intervalle de confiance")
    assert "retenue a/a" in texte and "ΔETS = +1.000" in texte
    with pytest.raises(ValueError, match="strictement positif"):
        sp.selectionner(lignes, seuil=0.0)


def test_cli_options_exclusives() -> None:
    res = CliRunner().invoke(app, ["precip", "--since", "30d", "--brier", "--selection"])
    assert res.exit_code == 2
    assert "s'excluent" in res.output


def test_ets_non_defini_donnees_insuffisantes() -> None:
    sec = [False] * N  # ni pluie prévue ni observée
    lignes = [pr.Ligne("sta", src, "0-6", t, 0.0, 0.0) for src in ("a/a", "b/b") for t in INSTANTS]
    assert sec == JAMAIS
    (d,) = sp.selectionner(lignes, replicats=REP)
    assert d.statut == "insufficient_data"
    assert "ETS non défini" in d.motif


def _bruitee(graine: int, taux: float) -> list[bool]:
    rng = np.random.default_rng(graine)
    return [p != bool(rng.random() < taux) for p in PLUIE]  # PLUIE inversée au taux donné


def test_sources_bruitees_proches_tied_et_deterministe() -> None:
    sources = {"a/a": _bruitee(1, 0.05), "b/b": _bruitee(2, 0.05)}
    d1 = sp.selectionner(_lignes("sta", "0-6", sources), replicats=REP)
    d2 = sp.selectionner(_lignes("sta", "0-6", sources), replicats=REP)
    assert d1 == d2  # graine fixe
    (d,) = d1
    assert d.statut == "tied"
    (c,) = d.comparaisons
    assert c.difference.ic is not None and c.difference.ic.bas < 0 < c.difference.ic.haut
    assert c.p_bh is not None and c.p_bh >= sp.ALPHA


def test_plusieurs_runs_par_instant_comptent_chacun() -> None:
    # Deux runs de a/a identiques au même instant : N double, ETS inchangé.
    simple = _lignes("sta", "0-6", {"a/a": BAVARDE, "b/b": JAMAIS})
    double = [*simple, *(li for li in simple if li.source == "a/a")]
    (d,) = sp.selectionner(double, replicats=REP)
    a = next(c for c in d.candidats if c.source == "a/a")
    assert a.n == 2 * N
    assert a.ets == pytest.approx(0.2220, abs=1e-4)
    assert d.retenue == "a/a"
