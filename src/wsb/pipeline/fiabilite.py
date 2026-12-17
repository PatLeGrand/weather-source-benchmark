"""P(meilleur) par cellule, stockée dans `reliability_scores` (#198, §12.2).

Cellule = `(variable, lead_bin, fenêtre, période)` ; fenêtres `90j` et `cumul` finissant à J-1,
mêmes bornes que les agrégats de métriques (`metriques.bornes_fenetre` ; début du `cumul` =
première paire exploitable, toutes sources et variables confondues). Pour chaque cellule :
1. paires QC-valides de toutes les sources présentes dans la tranche, restreintes à
   l'intersection exacte des `(lieu, valid_time)` couverts par chacune (comme le rapport) ;
2. bootstrap circulaire par blocs commun (`bootstrap.probabilites_meilleur`) : à chaque
   réplicat, mêmes instants et mêmes poids pour toutes les sources ; P(meilleur) = fraction des
   réplicats où la source a le plus petit MAE, ex æquo partagés, somme 1 par cellule ;
3. sous `bootstrap.N_MIN` paires communes pour une source : `insufficient_data`, aucune P.

La pluie (`precipitation_1h`) est exclue : le MAE seul récompense la prévision « 0 mm »
(intermittence) ; sa sélection se fait par ETS apparié (`selection_pluie`, #220). Aucun
score composite ni normalisé n'est calculé : la confiance publiée est P(meilleur) seule.
Calcul déterministe (graine fixe), sans LLM, tout en UTC.

Une source **arrêtée** dans la tranche (dernière paire plus de `rapport.RETARD_ARRET` avant
celle de la source la plus récente) en est exclue avant l'intersection : sinon elle la réduit
à sa période d'activité. Limite assumée : une source **nouvelle** réduit encore l'intersection
de toute la cellule, jusqu'à `insufficient_data` : c'est le prix de la comparaison sur les
mêmes instants. Plusieurs runs d'une source peuvent valoir pour un même
instant d'une tranche : les sources partagent alors les instants et les poids, pas
forcément le nombre de paires par instant (chaque MAE pondère ses propres paires).
"""

from collections.abc import Callable, Sequence
from contextlib import AbstractContextManager
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any

import numpy as np
from numpy.typing import NDArray
from sqlalchemy import ColumnElement, Connection, Select, delete, func, insert, select

from wsb.pipeline import appariement, rapport
from wsb.pipeline import bootstrap as bs
from wsb.pipeline.metriques import VARIABLE_PRECIPITATION, bornes_fenetre
from wsb.schema import (
    FENETRES_FIABILITE,
    LEAD_BINS,
    forecast_runs,
    forecasts,
    pairs,
    reliability_scores,
    variables,
)

ALGORITHME = "p-meilleur-1"
VARIABLES_EXCLUES = (VARIABLE_PRECIPITATION,)

_EPOQUE = datetime(1970, 1, 1, tzinfo=UTC)
_MICRO = timedelta(microseconds=1)

Series = dict[int, tuple[NDArray[np.int64], NDArray[np.float64]]]


@dataclass(frozen=True)
class CelluleFiabilite:
    variable_id: int
    lead_bin: str
    resultat: bs.ProbabilitesMeilleur[int]


@dataclass(frozen=True)
class BilanFiabilite:
    cellules: int
    lignes: int
    supprimees: int


def _filtres(debut: datetime | None, fin: datetime, pair_version: str) -> list[ColumnElement[bool]]:
    filtres = [
        pairs.c.algorithm_version == pair_version,
        pairs.c.qc_ok.is_(True),
        pairs.c.lead_bin.is_not(None),
        pairs.c.valid_time <= fin,
    ]
    if debut is not None:
        filtres.append(pairs.c.valid_time >= debut)
    return filtres


def _joindre_runs[T: tuple[Any, ...]](requete: Select[T]) -> Select[T]:
    """Paires jointes à leur run (source et lieu)."""
    return (
        requete.select_from(pairs)
        .join(forecasts, forecasts.c.id == pairs.c.forecast_id)
        .join(forecast_runs, forecast_runs.c.id == forecasts.c.run_id)
    )


def series_cellule(
    conn: Connection,
    variable_id: int,
    lead_bin: str,
    debut: datetime,
    fin: datetime,
    *,
    circulaire: bool,
    pair_version: str = appariement.ALGORITHME,
) -> Series:
    """Par `provider_model_id` : `(valid_time en µs UTC, erreurs)` sur les `(lieu, valid_time)`
    couverts par toutes les sources présentes dans la tranche."""
    lignes: Sequence[Any] = conn.execute(
        _joindre_runs(
            select(
                forecast_runs.c.provider_model_id,
                forecast_runs.c.location_id,
                pairs.c.valid_time,
                pairs.c.error,
            )
        )
        .where(
            *_filtres(debut, fin, pair_version),
            pairs.c.variable_id == variable_id,
            pairs.c.lead_bin == lead_bin,
        )
        .order_by(pairs.c.valid_time, pairs.c.forecast_id, pairs.c.observation_id)
    ).all()
    brutes: dict[int, list[tuple[int, int, float]]] = {}
    for r in lignes:
        e = float(r.error)
        if circulaire:  # normalisation défensive dans [-180°, 180°[
            e = ((e + 180.0) % 360.0) - 180.0
        brutes.setdefault(int(r.provider_model_id), []).append(
            (int(r.location_id), (r.valid_time - _EPOQUE) // _MICRO, e)
        )
    if not brutes:
        return {}
    # Sources arrêtées dans la tranche : exclues avant l'intersection, même règle que la
    # sélection (`rapport.exclure_arretees`) pour que les candidats concordent.
    dernieres = {
        pmid: _EPOQUE + timedelta(microseconds=max(us for _, us, _ in v))
        for pmid, v in brutes.items()
    }
    for pmid in rapport.sources_arretees(dernieres):
        del brutes[pmid]
    couverts = [{(loc, us) for loc, us, _ in v} for v in brutes.values()]
    communs = set.intersection(*couverts)
    series: Series = {}
    for pmid, v in sorted(brutes.items()):
        gardees = [(us, e) for loc, us, e in v if (loc, us) in communs]
        series[pmid] = (
            np.array([us for us, _ in gardees], dtype=np.int64),
            np.array([e for _, e in gardees], dtype=np.float64),
        )
    return series


def calculer_cellules(
    conn: Connection,
    debut: datetime,
    fin: datetime,
    *,
    pair_version: str = appariement.ALGORITHME,
    replicats: int = bs.REPLICATS,
    graine: int = bs.GRAINE,
) -> list[CelluleFiabilite]:
    """P(meilleur) de chaque `(variable, lead_bin)` ayant des paires sur `[debut, fin]`."""
    if debut.utcoffset() is None or fin.utcoffset() is None:
        raise ValueError("debut et fin doivent être horodatés avec fuseau (UTC)")
    presentes = conn.execute(
        _joindre_runs(select(pairs.c.variable_id, pairs.c.lead_bin))
        .join(variables, variables.c.id == pairs.c.variable_id)
        .add_columns(variables.c.code, variables.c.circular)
        .where(*_filtres(debut, fin, pair_version), variables.c.code.not_in(VARIABLES_EXCLUES))
        .distinct()
    ).all()
    ordre = {b: i for i, b in enumerate(LEAD_BINS)}
    cellules = []
    for r in sorted(presentes, key=lambda r: (r.variable_id, ordre[r.lead_bin])):
        series = series_cellule(
            conn,
            int(r.variable_id),
            str(r.lead_bin),
            debut,
            fin,
            circulaire=bool(r.circular),
            pair_version=pair_version,
        )
        if series:
            resultat = bs.probabilites_meilleur(series, replicats=replicats, graine=graine)
            cellules.append(CelluleFiabilite(int(r.variable_id), str(r.lead_bin), resultat))
    return cellules


def _lignes(
    cellules: Sequence[CelluleFiabilite], fenetre: str, debut: datetime, fin: datetime
) -> list[dict[str, object]]:
    valeurs: list[dict[str, object]] = []
    for c in cellules:
        r = c.resultat
        for pmid, n in r.n.items():
            valeurs.append(
                {
                    "algorithm_version": ALGORITHME,
                    "variable_id": c.variable_id,
                    "lead_bin": c.lead_bin,
                    "fenetre": fenetre,
                    "period_start": debut,
                    "period_end": fin,
                    "provider_model_id": pmid,
                    "statut": r.statut,
                    "n": n,
                    "n_instants": r.n_instants,
                    "mae": r.mae.get(pmid),
                    "p_meilleur": None if r.p is None else r.p[pmid],
                    "bloc": r.bloc,
                    "replicats": r.replicats,
                    "graine": r.graine,
                }
            )
    return valeurs


def calculer_fiabilite(
    ouvrir: Callable[[], AbstractContextManager[Connection]],
    fenetre: str,
    fin_jour: datetime,
    *,
    pair_version: str = appariement.ALGORITHME,
    replicats: int = bs.REPLICATS,
    graine: int = bs.GRAINE,
) -> BilanFiabilite:
    """Calcule P(meilleur) d'une fenêtre finissant à `fin_jour` et remplace ses lignes.

    `ouvrir` fournit une connexion dans une transaction qui committe à la sortie
    (`engine.begin` en production) : une pour le calcul (lecture seule, long), une pour
    l'écriture sous le verrou `wsb-fiabilite`. Les lignes de la même fenêtre et fin de période
    sont remplacées en bloc (table dérivée, recalculable).
    """
    if fenetre not in FENETRES_FIABILITE:
        raise ValueError(f"fenêtre de fiabilité inconnue : {fenetre!r}")
    debut, fin = bornes_fenetre(fenetre, fin_jour)
    cellules: list[CelluleFiabilite] = []
    with ouvrir() as conn:
        if debut is None:
            debut = conn.execute(
                _joindre_runs(select(func.min(pairs.c.valid_time))).where(
                    *_filtres(None, fin, pair_version)
                )
            ).scalar_one()
        if debut is not None:
            cellules = calculer_cellules(
                conn, debut, fin, pair_version=pair_version, replicats=replicats, graine=graine
            )
    valeurs = _lignes(cellules, fenetre, debut, fin) if debut is not None else []
    with ouvrir() as conn:
        conn.execute(select(func.pg_advisory_xact_lock(func.hashtext("wsb-fiabilite"))))
        supprimees = (
            conn.execute(
                delete(reliability_scores).where(
                    reliability_scores.c.algorithm_version == ALGORITHME,
                    reliability_scores.c.fenetre == fenetre,
                    reliability_scores.c.period_end == fin,
                )
            ).rowcount
            or 0
        )
        for i in range(0, len(valeurs), 1000):
            conn.execute(insert(reliability_scores), valeurs[i : i + 1000])
    return BilanFiabilite(len(cellules), len(valeurs), supprimees)
