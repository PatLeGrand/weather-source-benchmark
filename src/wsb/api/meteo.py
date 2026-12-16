"""Composition de la météo affichée par l'appli (#266). Fonction pure, sans base ni LLM.

Pour chaque instant futur `t` d'une variable, la valeur affichée suit la décision courante de
la cellule (variable, tranche d'échéance, fenêtre `FENETRE_METEO`) :

1. **Source retenue** : si une source a une prévision à `t` et que la cellule de *sa* tranche
   (`t - emis_le` de sa série) est `selected`, non expirée, avec cette source retenue, on
   affiche sa valeur. Plusieurs (tranches différentes) : la série la plus récente, puis le
   code source.
2. Sinon, la cellule qui gouverne l'instant est celle de la tranche de la série la plus
   récente qui a une valeur à `t` (puis le code source) :
   - `tied` non expirée → **médiane des sources indiscernables** du premier qui ont une
     valeur à `t` (décidé le 2026-12-15) ;
   - tout le reste (`insufficient_data`, décision expirée, tranche sans décision, `selected`
     dont la source retenue n'a pas de prévision à cette échéance, `tied` sans indiscernable
     disponible) → **médiane de toutes les sources comparables** qui ont une valeur à `t`.

La médiane est un choix d'affichage, pas un score : aucune source n'est « meilleure » sans
décision `selected` (IC 95 % et P(meilleur) à l'appui, portés par la décision).

Sources comparables : celles dont l'heure d'émission est connue (`issued_at`). Sans elle
(OpenWeatherMap, WeatherAPI), aucune échéance n'est calculable : elles ne sont jamais
classées, jamais dans une médiane, et l'API les rend à part.

Le journal (`selections`) ne garde pas la liste des sources indiscernables d'une décision
`tied` : elle est relue dans son motif, au format produit par `selection.decider` et
`selection_pluie` (« N sources indiscernables de X — A : … | B : … »). Un motif illisible ou
incohérent avec les candidats donne `None` : on se replie sur la médiane de toutes.
"""

import re
import statistics
from collections.abc import Collection, Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime
from typing import Literal

FENETRE_METEO = "90j"
# Variables composées. Pression et direction du vent exclues tant que la station n'est pas
# corrigée (biais d'environ -17 hPa, girouette mal orientée) ; une direction ne se médiane pas
# linéairement de toute façon.
VARIABLES_METEO = (
    "temperature_2m",
    "dew_point_2m",
    "relative_humidity_2m",
    "wind_speed_10m",
    "wind_gusts_10m",
    "precipitation_1h",
)

Mode = Literal["source_retenue", "mediane_indiscernables", "mediane_toutes"]

REPLI_RETENUE_ABSENTE = "source retenue sans prévision à cette échéance"
REPLI_INDISCERNABLES_ABSENTES = "aucune source indiscernable n'a de prévision à cet instant"
REPLI_MOTIF_ILLISIBLE = "sources indiscernables non lisibles dans la décision"

_TETE_TIED = re.compile(r"^(\d+) sources indiscernables de (\S+) — (.+)$", re.DOTALL)


@dataclass(frozen=True)
class Serie:
    """Dernier run d'une source pour la variable. `emis_le` en UTC."""

    source: str
    emis_le: datetime
    emission_connue: bool
    points: Mapping[datetime, float]


@dataclass(frozen=True)
class Cellule:
    """Décision courante d'une tranche. `indiscernables` : `tied` seulement, premier compris
    (`None` si illisibles)."""

    statut: Literal["selected", "tied", "insufficient_data"]
    source: str | None
    expiree: bool
    indiscernables: tuple[str, ...] | None = None


@dataclass(frozen=True)
class Point:
    t: datetime
    valeur: float
    lead_bin: str
    statut: Literal["selected", "tied", "insufficient_data"] | None  # None : sans décision
    expiree: bool
    mode: Mode
    sources: tuple[str, ...]  # sources dont la valeur entre dans l'affichage, triées
    repli: str | None  # pourquoi la règle de la cellule n'a pas pu s'appliquer


def tranche_echeance(heures: float) -> str:
    """Même découpage que `appariement.tranche` (bornes basses incluses)."""
    if heures < 6:
        return "0-6"
    if heures < 24:
        return "6-24"
    if heures < 48:
        return "24-48"
    if heures < 72:
        return "48-72"
    return "72+"


def indiscernables_du_motif(motif: str, candidats: Collection[str]) -> tuple[str, ...] | None:
    """Sources indiscernables (premier compris) d'un motif `tied`, triées ; `None` si le motif
    n'a pas le format attendu ou ne concorde pas avec les candidats."""
    m = _TETE_TIED.match(motif)
    if m is None:
        return None
    nombre, premier, reste = int(m.group(1)), m.group(2), m.group(3)
    sources = [premier]
    for raison in reste.split(" | "):
        source, sep, _ = raison.partition(" : ")
        if not sep:
            return None
        sources.append(source)
    if len(sources) != nombre or len(set(sources)) != nombre or not set(sources) <= set(candidats):
        return None
    return tuple(sorted(sources))


def _heures(t: datetime, emis_le: datetime) -> float:
    return (t - emis_le).total_seconds() / 3600


def _mediane(series: Sequence[Serie], t: datetime) -> float:
    return float(statistics.median(s.points[t] for s in series))


def composer(series: Sequence[Serie], cellules: Mapping[str, Cellule]) -> list[Point]:
    """Applique la règle du module. `cellules` : tranche → décision courante (fenêtre
    `FENETRE_METEO`). Instants = union des instants des sources comparables, triés."""
    comparables = [s for s in series if s.emission_connue]
    instants = sorted({t for s in comparables for t in s.points})
    resultat = []
    for t in instants:
        presentes = sorted(
            (s for s in comparables if t in s.points),
            key=lambda s: (-s.emis_le.timestamp(), s.source),
        )
        tranches = {s.source: tranche_echeance(_heures(t, s.emis_le)) for s in presentes}
        retenues = [
            s
            for s in presentes
            if (c := cellules.get(tranches[s.source])) is not None
            and c.statut == "selected"
            and not c.expiree
            and c.source == s.source
        ]
        if retenues:
            s = retenues[0]
            resultat.append(
                Point(
                    t,
                    s.points[t],
                    tranches[s.source],
                    "selected",
                    False,
                    "source_retenue",
                    (s.source,),
                    None,
                )
            )
            continue
        tranche = tranches[presentes[0].source]
        cellule = cellules.get(tranche)
        utilisees: list[Serie] = presentes
        mode: Mode = "mediane_toutes"
        repli = None
        if cellule is not None and not cellule.expiree:
            if cellule.statut == "selected":
                repli = REPLI_RETENUE_ABSENTE
            elif cellule.statut == "tied":
                if cellule.indiscernables is None:
                    repli = REPLI_MOTIF_ILLISIBLE
                else:
                    parmi = [s for s in presentes if s.source in cellule.indiscernables]
                    if parmi:
                        utilisees, mode = parmi, "mediane_indiscernables"
                    else:
                        repli = REPLI_INDISCERNABLES_ABSENTES
        resultat.append(
            Point(
                t,
                _mediane(utilisees, t),
                tranche,
                cellule.statut if cellule is not None else None,
                cellule.expiree if cellule is not None else False,
                mode,
                tuple(sorted(s.source for s in utilisees)),
                repli,
            )
        )
    return resultat
