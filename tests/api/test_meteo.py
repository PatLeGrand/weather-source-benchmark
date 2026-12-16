"""Composition de la météo affichée (#266) : valeurs de référence calculées à la main."""

from datetime import UTC, datetime, timedelta

import pytest

from wsb.api.meteo import (
    REPLI_INDISCERNABLES_ABSENTES,
    REPLI_MOTIF_ILLISIBLE,
    REPLI_RETENUE_ABSENTE,
    Cellule,
    Point,
    Serie,
    composer,
    indiscernables_du_motif,
    tranche_echeance,
)
from wsb.pipeline import bootstrap as bs
from wsb.pipeline import selection

H = timedelta(hours=1)
EMIS = datetime(2026, 12, 16, 0, tzinfo=UTC)
T = EMIS + 3 * H  # échéance 3 h → tranche 0-6 pour une série émise à EMIS


def _serie(source: str, valeurs: dict[datetime, float], emis_le: datetime = EMIS) -> Serie:
    return Serie(source, emis_le, True, valeurs)


def _un(series: list[Serie], cellules: dict[str, Cellule]) -> Point:
    points = composer(series, cellules)
    assert len(points) == 1
    return points[0]


TROIS = [_serie("a/x", {T: 1.0}), _serie("b/y", {T: 4.0}), _serie("c/z", {T: 10.0})]
QUATRE = [*TROIS, _serie("d/w", {T: 2.0})]


@pytest.mark.parametrize(
    ("heures", "tranche"),
    [
        (0, "0-6"),
        (5.99, "0-6"),
        (6, "6-24"),
        (23.5, "6-24"),
        (24, "24-48"),
        (48, "48-72"),
        (71.9, "48-72"),
        (72, "72+"),
        (200, "72+"),
        (-1, "0-6"),
    ],
)
def test_tranche_echeance_suit_appariement(heures: float, tranche: str) -> None:
    assert tranche_echeance(heures) == tranche


def test_selected_prend_la_source_retenue() -> None:
    p = _un(TROIS, {"0-6": Cellule("selected", "c/z", False)})
    assert p == Point(T, 10.0, "0-6", "selected", False, "source_retenue", ("c/z",), None)


def test_tied_mediane_impaire() -> None:
    # Indiscernables a, b, c (valeurs 1, 4, 10) : médiane 4 ; d (2) n'entre pas.
    cellule = Cellule("tied", None, False, ("a/x", "b/y", "c/z"))
    p = _un(QUATRE, {"0-6": cellule})
    assert (p.valeur, p.mode, p.sources, p.statut, p.repli) == (
        4.0,
        "mediane_indiscernables",
        ("a/x", "b/y", "c/z"),
        "tied",
        None,
    )


def test_tied_mediane_paire() -> None:
    # Indiscernables a, b, d (1, 4, 2) mais d sans valeur → a, b : (1 + 4) / 2 = 2,5.
    series = [*TROIS, _serie("d/w", {T + H: 2.0})]
    cellule = Cellule("tied", None, False, ("a/x", "b/y", "d/w"))
    points = composer(series, {"0-6": cellule})
    assert (points[0].valeur, points[0].sources) == (2.5, ("a/x", "b/y"))
    # À T + 1 h, seule d a une valeur : médiane d'une seule source.
    assert (points[1].t, points[1].valeur, points[1].sources) == (T + H, 2.0, ("d/w",))


def test_insufficient_data_mediane_de_toutes() -> None:
    # 1, 2, 4, 10 → (2 + 4) / 2 = 3.
    p = _un(QUATRE, {"0-6": Cellule("insufficient_data", None, False)})
    assert (p.valeur, p.mode, p.sources, p.statut, p.repli) == (
        3.0,
        "mediane_toutes",
        ("a/x", "b/y", "c/z", "d/w"),
        "insufficient_data",
        None,
    )


@pytest.mark.parametrize(
    "cellule",
    [
        Cellule("selected", "c/z", True),
        Cellule("tied", None, True, ("a/x", "b/y")),
    ],
)
def test_decision_expiree_mediane_de_toutes(cellule: Cellule) -> None:
    p = _un(TROIS, {"0-6": cellule})
    assert (p.valeur, p.mode, p.statut, p.expiree, p.repli) == (
        4.0,
        "mediane_toutes",
        cellule.statut,
        True,
        None,
    )


def test_tranche_sans_decision() -> None:
    p = _un(TROIS, {"6-24": Cellule("selected", "c/z", False)})
    assert (p.valeur, p.mode, p.lead_bin, p.statut, p.expiree) == (
        4.0,
        "mediane_toutes",
        "0-6",
        None,
        False,
    )


def test_source_retenue_sans_prevision_a_cet_instant() -> None:
    p = _un(TROIS, {"0-6": Cellule("selected", "d/w", False)})
    assert (p.valeur, p.mode, p.statut, p.repli) == (
        4.0,
        "mediane_toutes",
        "selected",
        REPLI_RETENUE_ABSENTE,
    )


def test_tied_sans_indiscernable_present() -> None:
    p = _un(TROIS, {"0-6": Cellule("tied", None, False, ("d/w", "e/v"))})
    assert (p.valeur, p.mode, p.repli) == (4.0, "mediane_toutes", REPLI_INDISCERNABLES_ABSENTES)


def test_tied_motif_illisible() -> None:
    p = _un(TROIS, {"0-6": Cellule("tied", None, False, None)})
    assert (p.valeur, p.mode, p.repli) == (4.0, "mediane_toutes", REPLI_MOTIF_ILLISIBLE)


def test_tranche_propre_a_chaque_serie() -> None:
    # c émise 10 h avant : échéance 13 h → tranche 6-24 où c est retenue ; la série la plus
    # récente (a, b en 0-6, sans décision) n'empêche pas d'afficher c.
    series = [*TROIS[:2], _serie("c/z", {T: 10.0}, EMIS - 10 * H)]
    p = _un(series, {"6-24": Cellule("selected", "c/z", False)})
    assert (p.valeur, p.lead_bin, p.mode) == (10.0, "6-24", "source_retenue")
    # c retenue en 0-6 seulement : à son échéance (6-24) elle ne l'est pas ; la cellule qui
    # gouverne est celle de la série la plus récente (0-6), d'où le repli.
    p = _un(series, {"0-6": Cellule("selected", "c/z", False)})
    assert (p.valeur, p.lead_bin, p.repli) == (4.0, "0-6", REPLI_RETENUE_ABSENTE)


def test_sources_sans_heure_d_emission_ecartees() -> None:
    wapi = Serie("weatherapi/forecast", EMIS, False, {T: 100.0, T + H: 50.0})
    points = composer([*TROIS, wapi], {"0-6": Cellule("insufficient_data", None, False)})
    assert [(p.t, p.valeur) for p in points] == [(T, 4.0)]
    assert composer([wapi], {}) == []


def test_instants_tries_et_union() -> None:
    series = [_serie("a/x", {T + H: 1.0, T: 2.0}), _serie("b/y", {T + 2 * H: 3.0})]
    assert [p.t for p in composer(series, {})] == [T, T + H, T + 2 * H]


def _candidat(source: str, mae: float) -> selection.Candidat:
    return selection.Candidat(source, 500, mae, bs.Intervalle(mae - 0.3, mae + 0.3), None)


def test_motif_tied_produit_par_la_regle_est_relu() -> None:
    # Les écarts au premier (0,1 et 0,2) sont sous le plancher (0,5) : b et c indiscernables ;
    # d (écart 2) est départagé et ne doit pas entrer dans la médiane.
    candidats = [
        _candidat("a/x", 1.0),
        _candidat("b/y", 1.1),
        _candidat("c/z", 1.2),
        _candidat("d/w", 3.0),
    ]
    decision = selection.decider(candidats, {}, 0.5)
    assert decision.statut == "tied"
    codes = [c.source for c in candidats]
    assert indiscernables_du_motif(decision.motif, codes) == ("a/x", "b/y", "c/z")


@pytest.mark.parametrize(
    "motif",
    [
        "a/x retenue : …",
        "3 sources indiscernables de a/x — b/y : écart",  # compte incohérent
        "2 sources indiscernables de a/x — inconnue/z : écart",  # hors candidats
        "2 sources indiscernables de a/x — b/y sans séparateur",
    ],
)
def test_motif_illisible(motif: str) -> None:
    assert indiscernables_du_motif(motif, ["a/x", "b/y"]) is None
