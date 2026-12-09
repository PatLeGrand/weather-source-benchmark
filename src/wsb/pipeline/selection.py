"""Règle de sélection `selected` / `tied` / `insufficient_data` (#199, §12.4).

Fonction pure, sans accès base ni LLM. Dans une cellule (variable, tranche, fenêtre), les
sources sont comparées sur l'intersection de leurs échantillons ; la source de plus petit MAE
(le « premier ») n'est retenue que si, contre **chaque** autre source :

1. les deux ont au moins `N_MIN` paires ;
2. la différence est statistiquement significative : IC 95 % du MAE du premier strictement
   sous celui de l'autre, **ou** verdict de `wsb.pipeline.rapport.verdict` en faveur du premier
   (IC bootstrap apparié du ΔMAE et DM HAC après correction BH) ;
3. la différence est physiquement significative : écart de MAE strictement supérieur au
   plancher d'incertitude de la station (#168). Un écart égal au plancher n'est pas concluant,
   alors que `bootstrap.difference_appariee` ne déclare `tied` que sous le plancher : la règle
   est donc ici plus prudente que le verdict de paire.

Sinon `tied` avec la liste des sources indiscernables du premier (premier compris), ou
`insufficient_data` s'il manque des paires, un IC ou le plancher. Le motif dit en clair quelle
condition a manqué, source par source, et distingue un test DM non significatif d'un test
indisponible (paire absente ou blocs insuffisants). L'hystérésis (#201) se fait en aval.
"""

import math
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Literal

from wsb.pipeline import bootstrap as bs
from wsb.pipeline.rapport import Incertitude, LigneRapport

ALGORITHME = "selection-1"
N_MIN = bs.N_MIN

Statut = Literal["selected", "tied", "insufficient_data"]


@dataclass(frozen=True)
class Candidat:
    """Une source dans une cellule : MAE ponctuel et son IC 95 % bootstrap par blocs."""

    source: str
    n: int
    mae: float
    ic_mae: bs.Intervalle | None


@dataclass(frozen=True)
class Decision:
    statut: Statut
    retenue: str | None  # source retenue, seulement si `selected`
    candidats: tuple[str, ...]  # `selected` : toutes ; `tied` : les indiscernables du premier
    motif: str


def _nombre(x: float) -> str:
    return f"{x:.3g}"


def _verdict_premier(
    verdicts: Mapping[tuple[str, str], bs.StatutDifference], premier: str, autre: str
) -> bool | None:
    """Le verdict DM + IC apparié désigne-t-il le premier, dans un sens ou l'autre de la clé ?

    `None` si le test n'a pas pu être fait (paire absente ou `insufficient_data`).
    """
    if (premier, autre) in verdicts:
        verdict, favorable = verdicts[(premier, autre)], "a_meilleur"
    elif (autre, premier) in verdicts:
        verdict, favorable = verdicts[(autre, premier)], "b_meilleur"
    else:
        return None
    if verdict == "insufficient_data":
        return None
    return verdict == favorable


def decider(
    candidats: Sequence[Candidat],
    verdicts: Mapping[tuple[str, str], bs.StatutDifference],
    plancher: float | None,
    *,
    n_min: int = N_MIN,
) -> Decision:
    """Décide une cellule. `verdicts[(A, B)]` : `rapport.verdict` de la paire, A - B."""
    if plancher is not None and plancher < 0:
        raise ValueError("le plancher d'incertitude doit être positif ou nul")
    sources = [c.source for c in candidats]
    if len(set(sources)) != len(sources):
        raise ValueError("source en double parmi les candidats")
    # Les candidats viennent de l'intersection des instants (`entrees_tranche`) : des N
    # différents trahissent des sources comparées sur des instants différents.
    if len({c.n for c in candidats}) > 1:
        raise ValueError("candidats de N différents : comparer sur les mêmes instants")
    for c in candidats:
        bornes = (c.ic_mae.bas, c.ic_mae.haut) if c.ic_mae is not None else ()
        if not all(math.isfinite(x) for x in (c.mae, *bornes)):
            raise ValueError(f"MAE ou IC non fini pour {c.source}")

    def insuffisant(motif: str) -> Decision:
        return Decision("insufficient_data", None, tuple(sorted(sources)), motif)

    if len(candidats) < 2:
        return insuffisant("moins de deux sources comparables dans la cellule")
    trop_peu = sorted(c.source for c in candidats if c.n < n_min)
    if trop_peu:
        return insuffisant(f"moins de {n_min} paires : {', '.join(trop_peu)}")
    sans_ic = sorted(c.source for c in candidats if c.ic_mae is None)
    if sans_ic:
        return insuffisant(f"IC du MAE indisponible : {', '.join(sans_ic)}")
    if plancher is None:
        return insuffisant("plancher d'incertitude de la station non fourni")

    ordre = sorted(candidats, key=lambda c: (c.mae, c.source))
    premier, suivants = ordre[0], ordre[1:]
    assert premier.ic_mae is not None
    indiscernables: list[str] = []
    raisons: list[str] = []
    for c in suivants:
        assert c.ic_mae is not None
        ecart = c.mae - premier.mae
        separes = premier.ic_mae.haut < c.ic_mae.bas
        test = _verdict_premier(verdicts, premier.source, c.source)
        manques = []
        if not (separes or test):
            if test is None:
                manques.append("IC chevauchants et test DM HAC indisponible")
            else:
                manques.append("IC chevauchants et différence non significative (DM HAC, BH)")
        if ecart <= plancher:
            manques.append(f"écart {_nombre(ecart)} ≤ plancher {_nombre(plancher)}")
        if manques:
            indiscernables.append(c.source)
            raisons.append(f"{c.source} : {' ; '.join(manques)}")

    if not indiscernables:
        second = suivants[0]
        return Decision(
            "selected",
            premier.source,
            tuple(c.source for c in ordre),
            f"{premier.source} retenue : significativement meilleure que chaque autre source, "
            f"écart au second ({second.source}) {_nombre(second.mae - premier.mae)} "
            f"> plancher {_nombre(plancher)}",
        )
    return Decision(
        "tied",
        None,
        (premier.source, *indiscernables),
        f"{len(indiscernables) + 1} sources indiscernables de {premier.source} — "
        + " | ".join(raisons),
    )


def entrees_tranche(
    lignes: Sequence[LigneRapport], incertitude: Incertitude, lead_bin: str
) -> tuple[list[Candidat], dict[tuple[str, str], bs.StatutDifference]]:
    """Candidats et verdicts d'une tranche, depuis `construire_rapport` et `construire_incertitude`.

    Les deux doivent porter sur les mêmes lignes (intersection des échantillons).
    """
    candidats = []
    for li in lignes:
        if li.lead_bin != lead_bin:
            continue
        cellule = incertitude.cellules.get((li.source, lead_bin))
        ic = cellule.mae if cellule is not None else None
        candidats.append(Candidat(li.source, li.metriques.n, li.metriques.mae, ic))
    verdicts = {
        (a, b): t.verdict for (lbin, a, b), t in incertitude.tests.items() if lbin == lead_bin
    }
    return candidats, verdicts
