"""Sélection de la pluie dans le journal (#257) : score `ets`, conversion, lecture, API."""

from collections.abc import Callable
from dataclasses import fields, replace
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from sqlalchemy import Connection
from test_pipeline_selections import ids  # noqa: F401 (fixture)
from test_selection_pluie import INSTANTS, JAMAIS, PARFAITE, REP, _lignes

from wsb.api.lecture import decision_json
from wsb.pipeline import precipitations as pr
from wsb.pipeline import selection_pluie as sp
from wsb.pipeline.selection_hebdo import VALIDITE, convertir_pluie, formater_decisions
from wsb.pipeline.selections import (
    Candidat,
    Decision,
    DecisionJournalisee,
    derniere_decision,
    journaliser,
)

FIN = datetime(2026, 11, 30, tzinfo=UTC)
DEBUT = FIN - timedelta(days=90)
LUNDI = FIN + timedelta(hours=5, minutes=30)
IDS = {"p/parfaite": 1, "p/jamais": 2}


def _selected() -> Decision:
    """Parfaite contre jamais : ETS 1 contre 0, ΔETS = 1, IC [1 ; 1]."""
    lignes = _lignes("sta", "0-6", {"p/parfaite": PARFAITE, "p/jamais": JAMAIS})
    [d] = sp.selectionner(lignes, replicats=REP)
    return convertir_pluie(d, 7, "90j", DEBUT, FIN, IDS, LUNDI)


def _ets(pm: int, ets: float, d_ets: float | None = None, p: float = 0.5) -> Candidat:
    ic = (d_ets - 0.1, d_ets + 0.1) if d_ets is not None else (None, None)
    return Candidat(
        provider_model_id=pm,
        n=400,
        mae=None,
        mae_ci_low=None,
        mae_ci_high=None,
        p_meilleur=p,
        ets=ets,
        d_ets=d_ets,
        d_ets_ci_low=ic[0],
        d_ets_ci_high=ic[1],
        p_bh=0.01 if d_ets is not None else None,
    )


# --- Conversion et validation (sans base) -------------------------------------------------


def test_conversion_selected() -> None:
    d = _selected()
    assert (d.status, d.provider_model_id, d.p_meilleur) == ("selected", 1, 1.0)
    assert (d.score, d.seuil, d.algorithm_version) == ("ets", 0.2, "selection-pluie-ets-2")
    assert (d.variable_id, d.lead_bin, d.fenetre) == (7, "0-6", "90j")
    assert (d.period_start, d.period_end, d.decide_le) == (DEBUT, FIN, LUNDI)
    assert d.valide_jusqu_au == LUNDI + VALIDITE
    jamais, parfaite = d.candidats  # triés par code source
    assert (parfaite.provider_model_id, parfaite.ets, parfaite.d_ets) == (1, 1.0, None)
    assert parfaite.p_meilleur == 1.0 and parfaite.p_bh is None
    assert (jamais.provider_model_id, jamais.ets, jamais.p_meilleur) == (2, 0.0, 0.0)
    assert jamais.d_ets == pytest.approx(1.0)
    assert (jamais.d_ets_ci_low, jamais.d_ets_ci_high) == (1.0, 1.0)
    # Une seule comparaison : p BH = p brute = 2 (0 + 1) / (B + 1).
    assert jamais.p_bh == pytest.approx(2 / (REP + 1))
    assert all(c.mae is None and c.mae_ci_low is None for c in d.candidats)


def test_conversion_insufficient_data() -> None:
    lignes = _lignes("sta", "0-6", {"p/parfaite": PARFAITE})
    [d] = sp.selectionner(lignes, replicats=REP)
    conv = convertir_pluie(d, 7, "cumul", DEBUT, FIN, {"p/parfaite": 1}, LUNDI)
    assert (conv.status, conv.provider_model_id, conv.p_meilleur) == (
        "insufficient_data",
        None,
        None,
    )
    assert conv.motif == "moins de deux sources dans la cellule"


@pytest.mark.parametrize(
    ("changes", "message"),
    [
        ({"seuil": None}, "un seuil accompagne le score ets"),
        ({"score": "mae"}, "un seuil accompagne le score ets"),
        ({"seuil": 0.0}, "strictement positif"),
        ({"seuil": float("inf")}, "strictement positif"),
        # Un candidat ETS ne porte pas de MAE.
        (
            {"candidats": (replace(_ets(1, 0.6), mae=1.0), _ets(2, 0.3, 0.3))},
            "champs étrangers au score ets",
        ),
        # Le premier seul est sans ΔETS : deux candidats sans IC, c'est un classement sans IC.
        ({"candidats": (_ets(1, 0.6), _ets(2, 0.3))}, "un seul candidat"),
        ({"candidats": (_ets(1, 0.6, 0.0), _ets(2, 0.3, 0.3))}, "un seul candidat"),
    ],
)
def test_decision_ets_invalide(changes: dict[str, Any], message: str) -> None:
    base = Decision(
        variable_id=7,
        lead_bin="0-6",
        fenetre="90j",
        period_start=DEBUT,
        period_end=FIN,
        status="selected",
        provider_model_id=1,
        p_meilleur=0.9,
        candidats=(_ets(1, 0.6, p=0.9), _ets(2, 0.3, 0.3, p=0.1)),
        motif="m",
        algorithm_version=sp.ALGORITHME,
        decide_le=LUNDI,
        valide_jusqu_au=LUNDI + VALIDITE,
        score="ets",
        seuil=0.2,
    )
    with pytest.raises(ValueError, match=message):
        replace(base, **changes)


def test_decision_mae_refuse_les_champs_ets() -> None:
    mae = Candidat(1, 400, 1.0, 0.9, 1.1, 0.9)
    with pytest.raises(ValueError, match="champs étrangers au score mae"):
        Decision(
            variable_id=1,
            lead_bin="0-6",
            fenetre="90j",
            period_start=DEBUT,
            period_end=FIN,
            status="selected",
            provider_model_id=1,
            p_meilleur=0.9,
            candidats=(mae, replace(Candidat(2, 400, 2.0, 1.9, 2.1, 0.1), ets=0.1)),
            motif="m",
            algorithm_version="v",
            decide_le=LUNDI,
            valide_jusqu_au=LUNDI + VALIDITE,
        )


@pytest.mark.parametrize(
    ("valeurs", "message"),
    [
        ({"ets": 1.2}, "ETS hors"),
        ({"ets": -0.5}, "ETS hors"),
        ({"ets": 0.3, "d_ets": 0.1, "d_ets_ci_low": 0.0}, "IC du ΔETS incomplet"),
        ({"d_ets_ci_low": 0.0, "d_ets_ci_high": 0.1}, "IC du ΔETS sans ΔETS"),
        (
            {"ets": 0.3, "d_ets": 0.1, "d_ets_ci_low": 0.2, "d_ets_ci_high": 0.0},
            "bornes de l'IC du ΔETS inversées",
        ),
        ({"p_bh": 1.5}, "p BH hors"),
        ({"ets": float("nan")}, "ets non fini"),
    ],
)
def test_candidat_ets_invalide(valeurs: dict[str, Any], message: str) -> None:
    with pytest.raises(ValueError, match=message):
        Candidat(1, 400, None, None, None, 0.5, **valeurs)


def test_regrouper_stations_intersecte_par_station() -> None:
    t1, t2 = INSTANTS[0], INSTANTS[1]

    def ligne(sta: str, src: str, t: datetime) -> pr.Ligne:
        return pr.Ligne(sta, src, "0-6", t, 0.0, 0.0)

    lignes = [
        ligne("s1", "a", t1),
        ligne("s1", "b", t1),
        ligne("s1", "a", t2),
        ligne("s1", "b", t2),
        ligne("s2", "a", t1),
        ligne("s2", "b", t1),
        ligne("s2", "a", t2),  # b manque à s2 en t2 : écartée avant le regroupement
    ]
    regroupees = sp.regrouper_stations(lignes)
    assert {li.station for li in regroupees} == {sp.TOUTES}
    assert len(regroupees) == 6
    assert sorted((li.source, li.valid_time) for li in regroupees) == sorted(
        [("a", t1), ("b", t1), ("a", t2), ("b", t2), ("a", t1), ("b", t1)]
    )


def test_regrouper_stations_ets_de_reference() -> None:
    """Deux stations ; ETS calculé à la main sur les contingences additionnées.

    s1 : pluie 1 heure sur 3 (100 sur 300). s2 : pluie 1 heure sur 5 (60 sur 300).
    A : parfaite à s1, ne prévoit jamais de pluie à s2 → N 600, H 100, FA 0, M 60 ;
    He = 160 * 100 / 600 = 80/3 ; ETS = (100 - 80/3) / (160 - 80/3) = 0,55.
    B : prévoit toujours la pluie → H 160, FA 440, M 0 ; He = 160 ; ETS = 0.
    C n'existe qu'à s2 : écartée, elle ne serait pas comparée sur les mêmes observations.
    """
    pluie: dict[str, Callable[[int], bool]] = {
        "s1": lambda k: k % 3 == 0,
        "s2": lambda k: k % 5 == 0,
    }
    prevu: dict[tuple[str, str], Callable[[int], bool]] = {
        ("s1", "a"): pluie["s1"],
        ("s2", "a"): lambda k: False,
        ("s1", "b"): lambda k: True,
        ("s2", "b"): lambda k: True,
        ("s2", "c"): pluie["s2"],
    }
    lignes = [
        pr.Ligne(sta, src, "0-6", INSTANTS[k], float(f(k)), float(pluie[sta](k)))
        for (sta, src), f in prevu.items()
        for k in range(300)
    ]
    regroupees = sp.regrouper_stations(lignes)
    assert {li.source for li in regroupees} == {"a", "b"}
    [d] = sp.selectionner(regroupees, replicats=REP)
    ets = {c.source: (c.ets, c.n) for c in d.candidats}
    assert ets["a"][0] == pytest.approx(0.55)
    assert ets["b"][0] == pytest.approx(0.0)
    assert ets["a"][1] == ets["b"][1] == 600


def test_api_expose_l_ets() -> None:
    d = DecisionJournalisee(
        **{f.name: getattr(_selected(), f.name) for f in fields(Decision)}, id=1
    )
    corps = decision_json(d, {7: "precipitation_1h"}, {1: "p/parfaite", 2: "p/jamais"}, LUNDI)
    assert (corps["variable"], corps["score"], corps["seuil"]) == ("precipitation_1h", "ets", 0.2)
    assert (corps["statut"], corps["source"], corps["p_meilleur"]) == (
        "selected",
        "p/parfaite",
        1.0,
    )
    jamais, parfaite = corps["candidats"]
    assert parfaite == {
        "source": "p/parfaite",
        "n": 720,
        "mae": None,
        "mae_ic_bas": None,
        "mae_ic_haut": None,
        "p_meilleur": 1.0,
        "ets": 1.0,
        "d_ets": None,
        "d_ets_ic_bas": None,
        "d_ets_ic_haut": None,
        "p_bh": None,
    }
    assert (jamais["d_ets_ic_bas"], jamais["d_ets_ic_haut"], jamais["p_meilleur"]) == (
        1.0,
        1.0,
        0.0,
    )


def test_api_sans_p_meilleur_si_donnees_insuffisantes() -> None:
    insuffisante = replace(
        _selected(),
        status="insufficient_data",
        provider_model_id=None,
        p_meilleur=None,
        motif="différence appariée indisponible",
    )
    d = DecisionJournalisee(
        **{f.name: getattr(insuffisante, f.name) for f in fields(Decision)}, id=2
    )
    corps = decision_json(d, {7: "precipitation_1h"}, {1: "p/parfaite", 2: "p/jamais"}, LUNDI)
    assert [c["p_meilleur"] for c in corps["candidats"]] == [None, None]
    assert [c["ets"] for c in corps["candidats"]] == [0.0, 1.0]


def test_formater_decision_ets() -> None:
    texte = formater_decisions(
        [_selected()], "precipitation_1h", {1: "p/parfaite", 2: "p/jamais"}, LUNDI
    )
    assert "0-6 h, fenêtre 90j : retenue p/parfaite (ETS, pluie >= 0.2 mm)" in texte
    # ETS décroissant : le premier avant l'autre.
    assert texte.index("* p/parfaite :") < texte.index("- p/jamais :")
    assert "* p/parfaite : ETS = 1.000  P(meilleur) = 100 %  N = 720" in texte
    assert "ΔETS au premier +1.000 IC95 % [+1.000 ; +1.000]" in texte
    assert "plancher" not in texte  # pas de plancher pour un score catégoriel


# --- Base ---------------------------------------------------------------------------------


@pytest.mark.db
def test_ecriture_puis_lecture_ets(conn: Connection, ids: dict[str, int]) -> None:  # noqa: F811
    a, b = ids["a"], ids["b"]
    decision = replace(
        _selected(),
        variable_id=ids["variable"],
        provider_model_id=a,
        candidats=tuple(
            replace(c, provider_model_id=a if c.provider_model_id == 1 else b)
            for c in _selected().candidats
        ),
    )
    ident = journaliser(conn, decision)
    lue = derniere_decision(conn, ids["variable"], "0-6", "90j", algorithm_version=sp.ALGORITHME)
    assert lue is not None and lue.id == ident
    champs = [f.name for f in fields(Decision)]
    assert {c: getattr(lue, c) for c in champs} == {c: getattr(decision, c) for c in champs}
    assert (lue.score, lue.seuil) == ("ets", 0.2)
