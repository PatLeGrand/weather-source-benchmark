"""Normalisation des prévisions fournisseurs vers la convention des fenêtres (#57).

`ForecastPoint` (heure étiquetée par le fournisseur, unité source) → valeur prête pour la
table `forecasts` : unité canonique, fenêtre ]début, fin] étiquetée par sa fin en UTC,
`lead_time_hours` mesuré jusqu'à cette fin. Règles : bas de `config/variables.yaml`.

Tout est en UTC : aucun calcul ne passe par une heure locale, donc les changements d'heure
sont sans effet. Une valeur qu'on ne sait pas ramener à la convention est écartée et
comptée, jamais inventée (pas d'interpolation, pas de répartition).
"""

from __future__ import annotations

from collections import Counter
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from itertools import groupby

from wsb.providers.base import ForecastPoint
from wsb.registry import Semantique, Source
from wsb.units import convert

ALGORITHME = "prev-1"
HEURE = timedelta(hours=1)
# Tolérance d'arrondi flottant sur la différence de deux cumuls (mm).
EPSILON_CUMUL = 1e-6

# Fenêtre (début relatif, fin relative) par rapport à l'heure donnée par le fournisseur.
_FENETRES: dict[str, tuple[timedelta, timedelta]] = {
    "somme_heure_precedente": (-HEURE, timedelta(0)),
    "max_heure_precedente": (-HEURE, timedelta(0)),
    "somme_heure_suivante": (timedelta(0), HEURE),
    "somme_3h_precedentes": (-3 * HEURE, timedelta(0)),
    "cumul_depuis_debut_du_run": (-HEURE, timedelta(0)),
}


@dataclass(frozen=True, slots=True)
class PrevisionNormalisee:
    location_id: str
    variable: str
    issued_at: datetime | None
    valid_time: datetime  # = window_end pour une fenêtre
    window_start: datetime | None
    window_end: datetime | None
    value: float  # unité canonique
    lead_time_hours: float | None  # None si issued_at inconnu


@dataclass(slots=True)
class Bilan:
    previsions: list[PrevisionNormalisee] = field(default_factory=list)
    ecartes: Counter[str] = field(default_factory=Counter)


def _lead(issued_at: datetime | None, valid_time: datetime) -> float | None:
    if issued_at is None:
        return None
    return (valid_time - issued_at) / HEURE


def _fenetre(semantique: Semantique, t: datetime) -> tuple[datetime | None, datetime | None]:
    if semantique == "instant":
        return None, None
    debut, fin = _FENETRES[semantique]
    return t + debut, t + fin


def _prevision(p: ForecastPoint, semantique: Semantique, valeur: float) -> PrevisionNormalisee:
    debut, fin = _fenetre(semantique, p.valid_time)
    valid = fin if fin is not None else p.valid_time
    return PrevisionNormalisee(
        location_id=p.location_id,
        variable=p.variable,
        issued_at=p.issued_at,
        valid_time=valid,
        window_start=debut,
        window_end=fin,
        value=valeur,
        lead_time_hours=_lead(p.issued_at, valid),
    )


def _desaccumuler(
    serie: list[tuple[ForecastPoint, float]], bilan: Bilan
) -> list[PrevisionNormalisee]:
    """P(t) = C(t) - C(t-1h) sur une série d'un même run, triée par valid_time.

    Premier point : C(t) seulement si t = issued_at + 1h (cumul depuis le début du run) ;
    sinon, ou si issued_at est inconnu, il sert de base mais n'est pas émis.
    """
    sortie: list[PrevisionNormalisee] = []
    precedent: tuple[ForecastPoint, float] | None = None
    for p, c in serie:
        if c < -EPSILON_CUMUL:
            # Cumul négatif : ni émis ni gardé comme base.
            bilan.ecartes["cumul_negatif"] += 1
            precedent = None
            continue
        if precedent is None:
            if p.issued_at is not None and p.valid_time - p.issued_at == HEURE:
                sortie.append(_prevision(p, "cumul_depuis_debut_du_run", max(c, 0.0)))
            else:
                bilan.ecartes["cumul_sans_base"] += 1
        elif p.valid_time == precedent[0].valid_time:
            raise ValueError(f"{p.source_id} : cumul en doublon à {p.valid_time.isoformat()}")
        elif p.valid_time - precedent[0].valid_time != HEURE:
            bilan.ecartes["cumul_pas_non_horaire"] += 1
        elif c - precedent[1] < -EPSILON_CUMUL:
            # On ne sait pas lequel des deux cumuls est faux : la série repart d'une base neuve.
            bilan.ecartes["cumul_decroissant"] += 1
            precedent = None
            continue
        else:
            sortie.append(_prevision(p, "cumul_depuis_debut_du_run", max(c - precedent[1], 0.0)))
        precedent = (p, c)
    return sortie


def normaliser(points: Sequence[ForecastPoint], source: Source, unites: Mapping[str, str]) -> Bilan:
    """Normalise les points d'une source. `unites` : code variable → unité canonique.

    Lève ValueError pour une incohérence d'adaptateur (source, unité ou variable non
    déclarée, doublon) ; compte dans `ecartes` les valeurs non normalisables.
    """
    bilan = Bilan()
    cumuls: list[tuple[ForecastPoint, float]] = []
    entrees: set[tuple[str, str, datetime | None, datetime]] = set()
    for p in points:
        cle_entree = (p.location_id, p.variable, p.issued_at, p.valid_time)
        if cle_entree in entrees:
            raise ValueError(f"{source.id} : point en doublon {cle_entree}")
        entrees.add(cle_entree)
        if p.source_id != source.id:
            raise ValueError(f"point de {p.source_id} normalisé avec la source {source.id}")
        servie = source.variables_connues.get(p.variable)
        if servie is None:
            raise ValueError(f"{source.id} : variable non déclarée {p.variable}")
        if p.unite_source != servie.unite_source:
            raise ValueError(
                f"{source.id}/{p.variable} : unité {p.unite_source}, registre {servie.unite_source}"
            )
        if servie.semantique == "inconnue":
            bilan.ecartes["semantique_inconnue"] += 1
            continue
        cible = unites.get(p.variable)
        if cible is None:
            raise ValueError(f"{source.id} : unité canonique non déclarée pour {p.variable}")
        valeur = convert(p.value, p.unite_source, cible)
        if servie.semantique == "cumul_depuis_debut_du_run":
            cumuls.append((p, valeur))
        else:
            bilan.previsions.append(_prevision(p, servie.semantique, valeur))

    def cle(e: tuple[ForecastPoint, float]) -> tuple[str, str, str]:
        p = e[0]
        return (p.location_id, p.variable, "" if p.issued_at is None else p.issued_at.isoformat())

    cumuls.sort(key=lambda e: (*cle(e), e[0].valid_time))
    for _, serie in groupby(cumuls, key=cle):
        bilan.previsions.extend(_desaccumuler(list(serie), bilan))

    vues: set[tuple[str, str, datetime | None, datetime]] = set()
    for n in bilan.previsions:
        k = (n.location_id, n.variable, n.issued_at, n.valid_time)
        if k in vues:
            raise ValueError(f"{source.id} : doublon après normalisation {k}")
        vues.add(k)
    return bilan


def ligne_forecast(
    n: PrevisionNormalisee, *, run_id: int, variable_id: int, payload_id: int
) -> dict[str, object]:
    """Ligne de la table `forecasts` (les runs sont insérés par l'appelant)."""
    return {
        "run_id": run_id,
        "variable_id": variable_id,
        "valid_time": n.valid_time,
        "value": n.value,
        "window_start": n.window_start,
        "window_end": n.window_end,
        "lead_time_hours": n.lead_time_hours,
        "probability": None,
        "payload_id": payload_id,
    }
