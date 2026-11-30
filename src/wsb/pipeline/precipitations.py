"""Scores catégoriels des précipitations (#125).

Événement « pluie » au seuil `s` : `valeur >= s` (seuil inclusif), sur le cumul horaire
`precipitation_1h`. Les paires viennent de l'appariement #60, qui n'apparie cette variable que
sur des fenêtres `]window_start, window_end]` UTC identiques entre prévision et observation.
Table de contingence par `(station, source, lead_bin, seuil)` sur l'intersection des
`valid_time` des sources d'une même `(station, lead_bin)`. Un score dont le dénominateur est
nul vaut `None` (non défini). Sans intervalle de confiance : aucune conclusion de classement.
"""

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime

from sqlalchemy import Connection, select

from wsb.pipeline import appariement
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


def charger_lignes(conn: Connection, debut: datetime, fin: datetime) -> list[Ligne]:
    """Paires QC-valides de `precipitation_1h` avec `debut <= valid_time <= fin` (UTC)."""
    if debut.tzinfo is None or fin.tzinfo is None:
        raise ValueError("debut et fin doivent être horodatés avec fuseau (UTC)")
    rows = conn.execute(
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
    ).all()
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


def intersection(lignes: Sequence[Ligne]) -> list[Ligne]:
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
