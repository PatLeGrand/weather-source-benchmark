"""Scores catégoriels des précipitations (#125).

Événement « pluie » au seuil `s` : `valeur >= s` (seuil inclusif), sur le cumul horaire
`precipitation_1h`. Les paires viennent de l'appariement #60, qui n'apparie cette variable que
sur des fenêtres `]window_start, window_end]` UTC identiques entre prévision et observation.
Table de contingence par `(station, source, lead_bin, seuil)` sur l'intersection des
`valid_time` des sources d'une même `(station, lead_bin)`. Un score dont le dénominateur est
nul vaut `None` (non défini). Sans intervalle de confiance : aucune conclusion de classement.

Scores probabilistes (#208), pour les sources qui annoncent une probabilité `p` de
l'événement `cumul >= seuil` (le seuil est celui que la source donne à sa probabilité) :
- **Brier** `BS = moyenne((p - o)²)`, `o ∈ {0, 1}` l'événement observé ;
- **Brier skill score** `BSS = 1 - BS / (ō (1 - ō))` contre la climatologie de l'échantillon
  (fréquence observée `ō` de la cellule, la même pour toutes les sources grâce à
  l'intersection) ; non défini (`None`) si `ō ∈ {0, 1}` ;
- **diagramme de fiabilité** : par classe de probabilité, effectif, probabilité moyenne
  annoncée et fréquence observée ;
- **IC 95 %** du Brier et du BSS par bootstrap circulaire par blocs
  (`bootstrap.intervalles_brier`, #233) : chaque réplicat recalcule BS et climatologie. Le BSS
  contre la climatologie de l'échantillon est biaisé à la baisse et instable quand la pluie est
  rare : sans IC (réplicat sans pluie), il est masqué. Sous `bootstrap.N_MIN` paires :
  `insufficient_data`, aucun IC ;
- **comparaison appariée** de deux sources (`comparer_brier`) : IC du `ΔBS = BS_A - BS_B` et
  `P(BS_A < BS_B)` sur les `valid_time` communs au couple (`bootstrap.difference_brier`). Seule base
  d'un classement sur le Brier : des IC par source qui se chevauchent ne concluent rien.
Une source sans probabilité au seuil d'une cellule est listée dans les exclusions, jamais
comptée comme une probabilité nulle.
"""

import itertools
import math
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any, Protocol

from sqlalchemy import Connection, Select, select

from wsb.pipeline import appariement
from wsb.pipeline import bootstrap as bs
from wsb.pipeline.rapport import BANDEAU
from wsb.schema import (
    LEAD_BINS,
    forecast_runs,
    forecasts,
    observations,
    pairs,
    provider_models,
    providers,
    stations,
    variables,
)

VARIABLE = "precipitation_1h"
SEUILS_MM = (0.2, 1.0, 5.0, 10.0)


@dataclass(frozen=True)
class Contingence:
    h: int
    m: int
    fa: int
    cn: int

    @property
    def n(self) -> int:
        return self.h + self.m + self.fa + self.cn

    @property
    def pod(self) -> float | None:
        return _ratio(self.h, self.h + self.m)

    @property
    def far(self) -> float | None:
        return _ratio(self.fa, self.h + self.fa)

    @property
    def csi(self) -> float | None:
        return _ratio(self.h, self.h + self.m + self.fa)

    @property
    def ets(self) -> float | None:
        # (H - He) / (H + M + FA - He) avec He = (H + M)(H + FA) / N, multiplié par N.
        if self.n == 0:
            return None
        hasard = (self.h + self.m) * (self.h + self.fa)
        return _ratio(self.h * self.n - hasard, (self.h + self.m + self.fa) * self.n - hasard)


def _ratio(num: int, den: int) -> float | None:
    return None if den == 0 else num / den


def contingence(paires_fo: Sequence[tuple[float, float]], seuil: float) -> Contingence:
    """Table de contingence de paires `(prévision, observation)` au seuil inclusif `seuil`."""
    h = m = fa = cn = 0
    for f, o in paires_fo:
        prevu, observe = f >= seuil, o >= seuil
        if prevu and observe:
            h += 1
        elif observe:
            m += 1
        elif prevu:
            fa += 1
        else:
            cn += 1
    return Contingence(h, m, fa, cn)


@dataclass(frozen=True)
class Ligne:
    station: str
    source: str
    lead_bin: str
    valid_time: datetime
    prevision: float
    observation: float


@dataclass(frozen=True)
class Cellule:
    station: str
    source: str
    lead_bin: str
    seuil: float
    table: Contingence


def requete_paires(debut: datetime, fin: datetime) -> Select[Any]:
    """Requête des paires QC-valides de `precipitation_1h`, `debut <= valid_time <= fin` (UTC).

    Colonnes : `station`, `provider`, `provider_model`, `lead_bin`, `valid_time`, `prevision`,
    `observation` ; `forecast_runs` et `provider_models` sont joints (colonnes ajoutables).
    """
    if debut.tzinfo is None or fin.tzinfo is None:
        raise ValueError("debut et fin doivent être horodatés avec fuseau (UTC)")
    return (
        select(
            stations.c.code.label("station"),
            providers.c.code.label("provider"),
            provider_models.c.code.label("provider_model"),
            pairs.c.lead_bin,
            pairs.c.valid_time,
            forecasts.c.value.label("prevision"),
            observations.c.value.label("observation"),
        )
        .select_from(pairs)
        .join(variables, variables.c.id == pairs.c.variable_id)
        .join(forecasts, forecasts.c.id == pairs.c.forecast_id)
        .join(observations, observations.c.id == pairs.c.observation_id)
        .join(stations, stations.c.id == observations.c.station_id)
        .join(forecast_runs, forecast_runs.c.id == forecasts.c.run_id)
        .join(provider_models, provider_models.c.id == forecast_runs.c.provider_model_id)
        .join(providers, providers.c.id == provider_models.c.provider_id)
        .where(
            pairs.c.algorithm_version == appariement.ALGORITHME,
            pairs.c.qc_ok.is_(True),
            pairs.c.lead_bin.is_not(None),
            variables.c.code == VARIABLE,
            pairs.c.valid_time >= debut,
            pairs.c.valid_time <= fin,
        )
        .order_by(pairs.c.valid_time, pairs.c.forecast_id, pairs.c.observation_id)
    )


def charger_lignes(conn: Connection, debut: datetime, fin: datetime) -> list[Ligne]:
    """Paires QC-valides de `precipitation_1h` avec `debut <= valid_time <= fin` (UTC)."""
    rows = conn.execute(requete_paires(debut, fin)).all()
    return [
        Ligne(
            str(r.station),
            f"{r.provider}/{r.provider_model}",
            str(r.lead_bin),
            r.valid_time,
            float(r.prevision),
            float(r.observation),
        )
        for r in rows
    ]


class _Situee(Protocol):
    @property
    def station(self) -> str: ...
    @property
    def source(self) -> str: ...
    @property
    def lead_bin(self) -> str: ...
    @property
    def valid_time(self) -> datetime: ...


def intersection[L: _Situee](lignes: Sequence[L]) -> list[L]:
    """Garde les `valid_time` couverts par toutes les sources de leur `(station, lead_bin)`."""
    sources: dict[tuple[str, str], set[str]] = {}
    couverture: dict[tuple[str, str, datetime], set[str]] = {}
    for li in lignes:
        sources.setdefault((li.station, li.lead_bin), set()).add(li.source)
        couverture.setdefault((li.station, li.lead_bin, li.valid_time), set()).add(li.source)
    return [
        li
        for li in lignes
        if couverture[(li.station, li.lead_bin, li.valid_time)]
        == sources[(li.station, li.lead_bin)]
    ]


def construire(lignes: Sequence[Ligne], seuils: Sequence[float] = SEUILS_MM) -> list[Cellule]:
    """Tables de contingence par `(station, lead_bin, source, seuil)`."""
    groupes: dict[tuple[str, str, str], list[tuple[float, float]]] = {}
    for li in intersection(lignes):
        cle = (li.station, li.lead_bin, li.source)
        groupes.setdefault(cle, []).append((li.prevision, li.observation))
    ordre = {b: i for i, b in enumerate(LEAD_BINS)}
    cles = sorted(groupes, key=lambda k: (k[0], ordre.get(k[1], len(ordre)), k[2]))
    return [
        Cellule(sta, src, lbin, s, contingence(groupes[(sta, lbin, src)], s))
        for sta, lbin, src in cles
        for s in seuils
    ]


def formater(cellules: Sequence[Cellule], debut: datetime, fin: datetime) -> str:
    """Tableau texte précédé du bandeau obligatoire ; `n/d` = score non défini."""
    fmt = "%Y-%m-%d %H:%MZ"
    tete = [
        BANDEAU,
        f"Variable {VARIABLE} — fenêtre {debut:{fmt}} → {fin:{fmt}} (UTC), "
        "événement = cumul >= seuil, intersection des valid_time par station et tranche",
    ]
    if not cellules:
        return "\n".join([*tete, "Aucune paire QC-valide commune sur la période."])

    def score(x: float | None) -> str:
        return "n/d" if x is None else f"{x:.3f}"

    entetes = (
        *("station", "fournisseur/modèle", "lead_bin", "seuil mm"),
        *("N", "H", "M", "FA", "CN", "POD", "FAR", "CSI", "ETS"),
    )
    corps = [
        (
            c.station,
            c.source,
            c.lead_bin,
            f"{c.seuil:g}",
            *(str(v) for v in (c.table.n, c.table.h, c.table.m, c.table.fa, c.table.cn)),
            *(score(v) for v in (c.table.pod, c.table.far, c.table.csi, c.table.ets)),
        )
        for c in cellules
    ]
    largeurs = [max(len(r[i]) for r in (entetes, *corps)) for i in range(len(entetes))]

    def ligne(cols: Sequence[str]) -> str:
        return "  ".join(
            c.rjust(w) if i >= 3 else c.ljust(w)
            for i, (c, w) in enumerate(zip(cols, largeurs, strict=True))
        ).rstrip()

    return "\n".join(
        [*tete, "", ligne(entetes), ligne(["-" * w for w in largeurs])] + [ligne(r) for r in corps]
    )


# --- Scores probabilistes (#208) ---

CLASSES_FIABILITE = 11  # classes centrées sur 0 ; 0,1 ; … ; 1 (probabilités annoncées par 10 %)
MOTIF_SANS_PROBABILITE = "sans probabilité de précipitation"
MOTIF_AUTRE_SEUIL = "probabilité fournie pour un autre seuil"
MOTIF_SANS_INSTANT_COMMUN = "aucun valid_time commun avec les autres sources probabilistes"


@dataclass(frozen=True)
class LigneProba:
    """Paire probabiliste : probabilité annoncée de `cumul >= seuil`, cumul observé (mm)."""

    station: str
    source: str
    lead_bin: str
    valid_time: datetime
    seuil: float
    probabilite: float
    observation: float


@dataclass(frozen=True)
class ClasseFiabilite:
    """Classe `k` : `p` dans `[(k - 0,5) / 10, (k + 0,5) / 10[`, bornes 0 et 1 incluses.

    Classe vide : `n = 0`, probabilité moyenne et fréquence observée non définies (`None`).
    """

    centre: float
    n: int
    p_moyenne: float | None
    frequence_observee: float | None


@dataclass(frozen=True)
class ScoreBrier:
    """Brier, BSS, IC et fiabilité d'une cellule ; IC seulement si `statut_ic = ok`.

    `ic_bss` peut manquer même avec `statut_ic = ok` (réplicat sans pluie) : BSS alors masqué.
    Ni le Brier ni le BSS d'une cellule ne classent les sources : voir `comparer_brier`.
    """

    n: int
    brier: float
    frequence_observee: float  # ō, climatologie de l'échantillon
    brier_climatologie: float  # ō (1 - ō)
    bss: float | None  # None si ō vaut 0 ou 1 (référence parfaite)
    statut_ic: bs.Statut
    ic_brier: bs.Intervalle | None
    ic_bss: bs.Intervalle | None
    bloc: int | None
    replicats: int
    graine: int
    fiabilite: tuple[ClasseFiabilite, ...]


@dataclass(frozen=True)
class CelluleBrier:
    station: str
    source: str
    lead_bin: str
    seuil: float
    score: ScoreBrier


@dataclass(frozen=True)
class Exclusion:
    """Source écartée des scores probabilistes ; `seuil = None` : aucun seuil fourni."""

    station: str
    source: str
    lead_bin: str
    seuil: float | None
    motif: str


def _verifier_probabilite(p: float) -> None:
    if not (math.isfinite(p) and 0.0 <= p <= 1.0):
        raise ValueError(f"probabilité hors de [0, 1] : {p}")


def classe_fiabilite(p: float) -> int:
    """Indice de la classe de fiabilité de `p` (0 à `CLASSES_FIABILITE - 1`)."""
    _verifier_probabilite(p)
    return min(int(p * (CLASSES_FIABILITE - 1) + 0.5), CLASSES_FIABILITE - 1)


def brier(probabilites: Sequence[float], evenements: Sequence[bool]) -> float:
    """`BS = moyenne((p - o)²)` avec `o = 1` si l'événement est observé."""
    if len(probabilites) != len(evenements):
        raise ValueError("probabilités et événements doivent avoir la même longueur")
    if not probabilites:
        raise ValueError("au moins une paire est nécessaire")
    for p in probabilites:
        _verifier_probabilite(p)
    carres = ((p - o) ** 2 for p, o in zip(probabilites, evenements, strict=True))
    return math.fsum(carres) / len(probabilites)


def diagramme_fiabilite(
    probabilites: Sequence[float], evenements: Sequence[bool]
) -> tuple[ClasseFiabilite, ...]:
    """Effectif, probabilité moyenne et fréquence observée de chaque classe de probabilité."""
    if len(probabilites) != len(evenements):
        raise ValueError("probabilités et événements doivent avoir la même longueur")
    sommes_p = [0.0] * CLASSES_FIABILITE
    sommes_o = [0] * CLASSES_FIABILITE
    effectifs = [0] * CLASSES_FIABILITE
    for p, o in zip(probabilites, evenements, strict=True):
        k = classe_fiabilite(p)
        effectifs[k] += 1
        sommes_p[k] += p
        sommes_o[k] += int(o)
    return tuple(
        ClasseFiabilite(
            k / (CLASSES_FIABILITE - 1),
            n,
            sommes_p[k] / n if n else None,
            sommes_o[k] / n if n else None,
        )
        for k, n in enumerate(effectifs)
    )


def scorer(
    valid_times: Sequence[datetime],
    probabilites: Sequence[float],
    evenements: Sequence[bool],
    *,
    replicats: int = bs.REPLICATS,
    graine: int = bs.GRAINE,
    n_min: int = bs.N_MIN,
    plancher: timedelta = bs.PLANCHER_BLOC,
) -> ScoreBrier:
    """Brier, BSS contre la climatologie de l'échantillon, IC 95 % et diagramme de fiabilité."""
    if len(valid_times) != len(probabilites):
        raise ValueError("valid_time et probabilités doivent avoir la même longueur")
    score = brier(probabilites, evenements)
    n = len(probabilites)
    o_barre = sum(evenements) / n
    reference = o_barre * (1.0 - o_barre)
    ic = bs.intervalles_brier(
        valid_times,
        probabilites,
        evenements,
        replicats=replicats,
        graine=graine,
        n_min=n_min,
        plancher=plancher,
    )
    return ScoreBrier(
        n=n,
        brier=score,
        frequence_observee=o_barre,
        brier_climatologie=reference,
        bss=None if reference == 0.0 else 1.0 - score / reference,
        statut_ic=ic.statut,
        ic_brier=ic.brier,
        ic_bss=None if reference == 0.0 else ic.bss,
        bloc=ic.bloc,
        replicats=ic.replicats,
        graine=ic.graine,
        fiabilite=diagramme_fiabilite(probabilites, evenements),
    )


def sources_presentes(lignes: Iterable[Ligne]) -> set[tuple[str, str, str]]:
    """`(station, lead_bin, source)` des paires de cumul, probabilité fournie ou non."""
    return {(li.station, li.lead_bin, li.source) for li in lignes}


def _cle_tri(station: str, lead_bin: str, source: str, seuil: float | None) -> tuple[object, ...]:
    rang = LEAD_BINS.index(lead_bin) if lead_bin in LEAD_BINS else len(LEAD_BINS)
    return (station, rang, lead_bin, source, -1.0 if seuil is None else seuil)


def construire_brier(
    lignes: Sequence[LigneProba],
    sources: Iterable[tuple[str, str, str]] = (),
    *,
    replicats: int = bs.REPLICATS,
    graine: int = bs.GRAINE,
    n_min: int = bs.N_MIN,
    plancher: timedelta = bs.PLANCHER_BLOC,
) -> tuple[list[CelluleBrier], list[Exclusion]]:
    """Scores de Brier par `(station, source, lead_bin, seuil)` et sources exclues.

    `sources` : `(station, lead_bin, source)` présentes dans les paires de cumul (voir
    `sources_presentes`) ; celles sans aucune probabilité sont exclues explicitement. Une
    cellule existe pour chaque seuil auquel une source annonce une probabilité ; les autres
    sources probabilistes de la même `(station, lead_bin)` sans probabilité à ce seuil sont
    exclues. Comparaison sur l'intersection des `valid_time` des sources probabilistes d'un
    même `(station, lead_bin, seuil)`.
    """
    for li in lignes:
        _verifier_probabilite(li.probabilite)
        if not math.isfinite(li.observation):
            raise ValueError(f"observation non finie : {li.observation}")
    seuils_fournis: dict[tuple[str, str, str], set[float]] = {}
    par_seuil: dict[float, list[LigneProba]] = {}
    for li in lignes:
        seuils_fournis.setdefault((li.station, li.lead_bin, li.source), set()).add(li.seuil)
        par_seuil.setdefault(li.seuil, []).append(li)
    seuils_groupe: dict[tuple[str, str], set[float]] = {}
    for (sta, lbin, _), fournis in seuils_fournis.items():
        seuils_groupe.setdefault((sta, lbin), set()).update(fournis)

    exclusions: list[Exclusion] = []
    for sta, lbin, src in set(sources) | set(seuils_fournis):
        fournis = seuils_fournis.get((sta, lbin, src), set())
        if not fournis:
            exclusions.append(Exclusion(sta, src, lbin, None, MOTIF_SANS_PROBABILITE))
            continue
        for s in seuils_groupe[(sta, lbin)] - fournis:
            exclusions.append(Exclusion(sta, src, lbin, s, MOTIF_AUTRE_SEUIL))

    cellules: list[CelluleBrier] = []
    for s, lignes_s in par_seuil.items():
        groupes: dict[tuple[str, str, str], list[LigneProba]] = {}
        for li in intersection(lignes_s):
            groupes.setdefault((li.station, li.lead_bin, li.source), []).append(li)
        for sta, lbin, src in {(li.station, li.lead_bin, li.source) for li in lignes_s}:
            g = groupes.get((sta, lbin, src))
            if not g:
                exclusions.append(Exclusion(sta, src, lbin, s, MOTIF_SANS_INSTANT_COMMUN))
                continue
            score = scorer(
                [li.valid_time for li in g],
                [li.probabilite for li in g],
                [li.observation >= s for li in g],
                replicats=replicats,
                graine=graine,
                n_min=n_min,
                plancher=plancher,
            )
            cellules.append(CelluleBrier(sta, src, lbin, s, score))
    cellules.sort(key=lambda c: _cle_tri(c.station, c.lead_bin, c.source, c.seuil))
    exclusions.sort(key=lambda e: _cle_tri(e.station, e.lead_bin, e.source, e.seuil))
    return cellules, exclusions


@dataclass(frozen=True)
class ComparaisonBrier:
    """`BS_A - BS_B` d'une `(station, lead_bin, seuil)`, sources dans l'ordre alphabétique."""

    station: str
    lead_bin: str
    seuil: float
    source_a: str
    source_b: str
    difference: bs.DifferenceBrier


def comparer_brier(
    lignes: Sequence[LigneProba],
    *,
    replicats: int = bs.REPLICATS,
    graine: int = bs.GRAINE,
    n_min: int = bs.N_MIN,
    plancher: timedelta = bs.PLANCHER_BLOC,
) -> list[ComparaisonBrier]:
    """Comparaisons appariées du Brier, par paire de sources d'une même cellule (#233).

    Mêmes cellules que `construire_brier`, une comparaison par couple de sources probabilistes ;
    chaque couple est comparé sur **ses** `valid_time` communs (`bootstrap.difference_brier`),
    pas sur l'intersection de toutes les sources : une source peu présente ne prive pas les
    autres de leurs instants. Les N d'une comparaison peuvent donc dépasser ceux du tableau des
    scores. Rien sous deux sources.
    """
    for li in lignes:
        _verifier_probabilite(li.probabilite)
        if not math.isfinite(li.observation):
            raise ValueError(f"observation non finie : {li.observation}")
    par_seuil: dict[float, list[LigneProba]] = {}
    for li in lignes:
        par_seuil.setdefault(li.seuil, []).append(li)
    comparaisons: list[ComparaisonBrier] = []
    for s, lignes_s in par_seuil.items():
        cellules: dict[tuple[str, str], dict[str, list[LigneProba]]] = {}
        for li in lignes_s:
            cellules.setdefault((li.station, li.lead_bin), {}).setdefault(li.source, []).append(li)
        for (sta, lbin), par_source in cellules.items():
            for a, b in itertools.combinations(sorted(par_source), 2):
                la, lb = par_source[a], par_source[b]
                d = bs.difference_brier(
                    [li.valid_time for li in la],
                    [li.probabilite for li in la],
                    [li.observation >= s for li in la],
                    [li.valid_time for li in lb],
                    [li.probabilite for li in lb],
                    [li.observation >= s for li in lb],
                    replicats=replicats,
                    graine=graine,
                    n_min=n_min,
                    plancher=plancher,
                )
                comparaisons.append(ComparaisonBrier(sta, lbin, s, a, b, d))
    comparaisons.sort(
        key=lambda c: (*_cle_tri(c.station, c.lead_bin, c.source_a, c.seuil), c.source_b)
    )
    return comparaisons
