"""Moteur de métriques (#61), stratifié et avec IC 95 % (#143).

Calcule, sur les paires QC-valides (`qc_ok = true`, donc station en service #158, hors
snapshots sans `lead_bin`), les métriques déterministes par
`(provider, model, variable, lead_bin, fenêtre, période, strate)` avec `N` :
- `ME` (biais moyen) : `mean(e)`
- `MAE` (erreur absolue moyenne) : `mean(abs(e))`
- `RMSE` (erreur quadratique moyenne) : `sqrt(mean(e^2))`
- `sigma` (écart-type de l'erreur, `ddof=0`) : `sqrt(mean((e - ME)^2))`
- `MAE débiaisée` : `mean(abs(e - ME))`

Pour la direction du vent (`wind_direction_10m`, circulaire), l'écart élémentaire est ramené
dans `[-180°, 180°[` via `((f - o + 180) % 360) - 180`.

Strates (#143), toutes en UTC et définies sans regarder la prévision :
- `toutes` : aucune stratification ;
- `heure` : tranche de 3 h de l'heure UTC de validité (`00-03` … `21-24`) ;
- `saison` : saison météorologique du mois UTC de validité (`DJF`, `MAM`, `JJA`, `SON`) ;
- `precipitation` : `precipitant` si la station a mesuré au moins `SEUIL_PRECIPITATION_MM`
  sur l'heure de validité, sinon `sec` ;
- `vent` : `fort` si le vent moyen mesuré à l'heure de validité atteint `SEUIL_VENT_FORT_MS`,
  sinon `faible`.
Le régime vient de l'observation QC-valide de la même station au même `valid_time` ; sans
observation exploitable, la paire n'entre dans aucune strate de ce régime. Conditionner sur
l'observé décrit où une source se trompe ; ce n'est pas un critère de sélection a priori.
Pour `precipitation_1h` et `wind_speed_10m`, la strate dépend de la variable vérifiée
elle-même : le biais (ME) de `precipitant` ou `fort` contient un effet de régression vers la
moyenne commun à toutes les sources. Seule la comparaison entre sources d'une même strate a
un sens, pas le biais absolu de la strate.

Intervalles de confiance : bootstrap circulaire par blocs (#141) par cellule et par strate,
mêmes réglages (`bootstrap-cbb-1`, B = 1000, graine 141). Sous l'effectif minimal
(`bootstrap.N_MIN` paires, 3 blocs) : `insufficient_data`, aucun IC. Les agrégats journaliers
(`fenetre = 'jour'`) ne portent pas d'IC (`sans_ic`) : une journée ne suffit jamais.

Volume : les paires sont lues une source, une variable et une tranche d'échéance à la fois, et
rangées dans des tableaux compacts ; chaque fenêtre glissante est écrite par une transaction
par source et variable : le verrou `wsb-metriques` n'est tenu que le temps d'une écriture.
"""

import math
from array import array
from collections.abc import Callable, Sequence
from contextlib import AbstractContextManager
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from itertools import product

import numpy as np
from sqlalchemy import (
    Boolean,
    ColumnElement,
    Connection,
    delete,
    func,
    literal_column,
    or_,
    select,
)
from sqlalchemy.dialects.postgresql import insert

from wsb.pipeline import appariement
from wsb.pipeline import bootstrap as bs
from wsb.schema import (
    LEAD_BINS,
    forecast_runs,
    forecasts,
    metric_aggregates,
    models,
    observations,
    pairs,
    provider_models,
    providers,
    stations,
    variables,
)

ALGORITHME = "metriques-2"

SEUIL_PRECIPITATION_MM = 0.2  # plus petit cumul horaire mesurable (seuil POD/FAR, E12)
SEUIL_VENT_FORT_MS = 5.5  # Beaufort 4 (« jolie brise »), vent moyen 10 min à 10 m
VARIABLE_PRECIPITATION = "precipitation_1h"
VARIABLE_VENT = "wind_speed_10m"
SAISONS = {12: "DJF", 1: "DJF", 2: "DJF", 3: "MAM", 4: "MAM", 5: "MAM"}
SAISONS |= {6: "JJA", 7: "JJA", 8: "JJA", 9: "SON", 10: "SON", 11: "SON"}
TOUTES = ("toutes", "toutes")

# Fenêtres glissantes stratifiées, calculées chaque jour sur la période finissant à J-1.
FENETRES_GLISSANTES = {"30j": 30, "90j": 90, "cumul": None}

_EPOQUE = datetime(1970, 1, 1, tzinfo=UTC)
_MICRO = timedelta(microseconds=1)


@dataclass(frozen=True)
class Metriques:
    n: int
    me: float
    mae: float
    rmse: float
    sigma: float
    mae_debiaisee: float
    statut: str = "sans_ic"
    ic_me: bs.Intervalle | None = None
    ic_mae: bs.Intervalle | None = None
    ic_rmse: bs.Intervalle | None = None


@dataclass(frozen=True)
class AgregatCellule:
    provider_model_id: int
    provider: str
    provider_model: str
    model: str | None
    variable_id: int
    variable: str
    lead_bin: str
    period_start: datetime
    period_end: datetime
    metriques: Metriques
    strate_type: str = "toutes"
    strate: str = "toutes"


@dataclass(frozen=True)
class BilanMetriques:
    cellules: int
    inserees: int
    modifiees: int
    supprimees: int

    def __add__(self, autre: "BilanMetriques") -> "BilanMetriques":
        return BilanMetriques(
            self.cellules + autre.cellules,
            self.inserees + autre.inserees,
            self.modifiees + autre.modifiees,
            self.supprimees + autre.supprimees,
        )


def erreur_circulaire(prevision: float, observation: float) -> float:
    """Écart angulaire signé `prévision - observation` ramené dans `[-180°, 180°[`."""
    ecart = ((prevision - observation + 180.0) % 360.0) - 180.0
    return 0.0 if ecart == 0.0 else ecart


def erreur_paire(prevision: float, observation: float, *, circulaire: bool = False) -> float:
    """Erreur orientée `prévision - observation` (circulaire si `circulaire=True`)."""
    if circulaire:
        return erreur_circulaire(prevision, observation)
    ecart = prevision - observation
    return 0.0 if ecart == 0.0 else ecart


def calculer_metriques(erreurs: Sequence[float]) -> Metriques:
    """Calcule `(N, ME, MAE, RMSE, sigma, MAE débiaisée)` sur une séquence non vide d'erreurs."""
    n = len(erreurs)
    if n == 0:
        raise ValueError("impossible de calculer des métriques sur un échantillon vide (N = 0)")
    vals = [float(e) for e in erreurs]
    if not all(math.isfinite(e) for e in vals):
        raise ValueError("les erreurs doivent être finies")
    me = math.fsum(vals) / n
    mae = math.fsum(abs(e) for e in vals) / n
    rmse = math.sqrt(math.fsum(e * e for e in vals) / n)
    ecarts_centres = [e - me for e in vals]
    sigma = math.sqrt(math.fsum(d * d for d in ecarts_centres) / n)
    mae_debiaisee = math.fsum(abs(d) for d in ecarts_centres) / n
    return Metriques(
        n=n,
        me=0.0 if me == 0.0 else me,
        mae=mae,
        rmse=rmse,
        sigma=sigma,
        mae_debiaisee=mae_debiaisee,
    )


def calculer_metriques_paires(
    paires_fo: Sequence[tuple[float, float]], *, circulaire: bool = False
) -> Metriques:
    """Calcule les métriques à partir de paires `(prévision, observation)`."""
    erreurs = [erreur_paire(f, o, circulaire=circulaire) for f, o in paires_fo]
    return calculer_metriques(erreurs)


def avec_intervalles(
    m: Metriques,
    instants_us: Sequence[int],
    erreurs: Sequence[float],
    *,
    replicats: int = bs.REPLICATS,
    graine: int = bs.GRAINE,
) -> Metriques:
    """`m` complété des IC 95 % bootstrap (statut `ok`) ou marqué `insufficient_data`.

    `instants_us` : `valid_time` en microsecondes UTC depuis l'époque, un par erreur.
    """
    ic = bs.intervalles_microsecondes(
        np.asarray(instants_us, dtype=np.int64),
        np.asarray(erreurs, dtype=np.float64),
        replicats=replicats,
        graine=graine,
    )
    if ic.statut != "ok":
        return Metriques(m.n, m.me, m.mae, m.rmse, m.sigma, m.mae_debiaisee, "insufficient_data")
    return Metriques(
        m.n, m.me, m.mae, m.rmse, m.sigma, m.mae_debiaisee, "ok", ic.me, ic.mae, ic.rmse
    )


def strate_heure(valid_time: datetime) -> str:
    """Tranche de 3 h de l'heure UTC : `00-03` … `21-24`."""
    h = valid_time.astimezone(UTC).hour // 3 * 3
    return f"{h:02d}-{h + 3:02d}"


def strate_saison(valid_time: datetime) -> str:
    """Saison météorologique du mois UTC : `DJF`, `MAM`, `JJA`, `SON`."""
    return SAISONS[valid_time.astimezone(UTC).month]


def strate_precipitation(cumul_mm: float | None) -> str | None:
    if cumul_mm is None:
        return None
    return "precipitant" if cumul_mm >= SEUIL_PRECIPITATION_MM else "sec"


def strate_vent(vitesse_ms: float | None) -> str | None:
    if vitesse_ms is None:
        return None
    return "fort" if vitesse_ms >= SEUIL_VENT_FORT_MS else "faible"


def strates(
    valid_time: datetime, pluie_mm: float | None, vent_ms: float | None
) -> list[tuple[str, str]]:
    """Strates `(type, valeur)` d'une paire, `toutes` comprise ; régime inconnu : omis."""
    res = [TOUTES, ("heure", strate_heure(valid_time)), ("saison", strate_saison(valid_time))]
    pluie = strate_precipitation(pluie_mm)
    if pluie is not None:
        res.append(("precipitation", pluie))
    vent = strate_vent(vent_ms)
    if vent is not None:
        res.append(("vent", vent))
    return res


def _regime(
    conn: Connection, code: str, debut: datetime, fin: datetime
) -> dict[tuple[int, datetime], float]:
    """Observations exploitables de `code` sur `[debut, fin]` : `(station_id, valid_time) → valeur`.

    QC-valides et station en service, comme les paires.
    """
    vid = conn.execute(select(variables.c.id).where(variables.c.code == code)).scalar_one_or_none()
    if vid is None:
        return {}
    lignes = conn.execute(
        select(observations.c.station_id, observations.c.valid_time, observations.c.value)
        .join(stations, stations.c.id == observations.c.station_id)
        .where(
            observations.c.variable_id == vid,
            observations.c.valid_time >= debut,
            observations.c.valid_time <= fin,
            appariement.qc_valide(),
            appariement.en_service(),
        )
    )
    return {(int(r.station_id), r.valid_time): float(r.value) for r in lignes}


Regimes = tuple[dict[tuple[int, datetime], float], dict[tuple[int, datetime], float]]


def lire_regimes(conn: Connection, debut: datetime, fin: datetime) -> Regimes:
    """Pluie et vent mesurés sur `[debut, fin]`, lus une fois pour toutes les sources."""
    pluie = _regime(conn, VARIABLE_PRECIPITATION, debut, fin)
    return pluie, _regime(conn, VARIABLE_VENT, debut, fin)


def _verifier_periode(period_start: datetime | None, period_end: datetime | None) -> None:
    if (period_start is not None and period_start.tzinfo is None) or (
        period_end is not None and period_end.tzinfo is None
    ):
        raise ValueError("period_start et period_end doivent être horodatés avec fuseau (UTC)")
    if period_start is not None and period_end is not None and period_start > period_end:
        raise ValueError("period_start doit être inférieur ou égal à period_end")


def _filtres_paires(
    period_start: datetime | None,
    period_end: datetime | None,
    pair_version: str,
    provider_model_id: int | None,
    variable_id: int | None,
) -> list[ColumnElement[bool]]:
    filtres = [
        pairs.c.algorithm_version == pair_version,
        pairs.c.qc_ok.is_(True),
        pairs.c.lead_bin.is_not(None),
    ]
    if period_start is not None:
        filtres.append(pairs.c.valid_time >= period_start)
    if period_end is not None:
        filtres.append(pairs.c.valid_time <= period_end)
    if provider_model_id is not None:
        filtres.append(forecast_runs.c.provider_model_id == provider_model_id)
    if variable_id is not None:
        filtres.append(pairs.c.variable_id == variable_id)
    return filtres


def _blocs(
    conn: Connection, filtres: Sequence[ColumnElement[bool]]
) -> list[tuple[int, int, datetime, datetime]]:
    """`(provider_model_id, variable_id)` présents, et bornes de `valid_time` de chacun."""
    return [
        (int(r[0]), int(r[1]), r[2], r[3])
        for r in conn.execute(
            select(
                forecast_runs.c.provider_model_id,
                pairs.c.variable_id,
                func.min(pairs.c.valid_time),
                func.max(pairs.c.valid_time),
            )
            .select_from(pairs)
            .join(forecasts, forecasts.c.id == pairs.c.forecast_id)
            .join(forecast_runs, forecast_runs.c.id == forecasts.c.run_id)
            .where(*filtres)
            .group_by(forecast_runs.c.provider_model_id, pairs.c.variable_id)
            .order_by(forecast_runs.c.provider_model_id, pairs.c.variable_id)
        )
    ]


def agreger_periode(
    conn: Connection,
    period_start: datetime | None = None,
    period_end: datetime | None = None,
    *,
    pair_version: str = appariement.ALGORITHME,
    stratifier: bool = False,
    replicats: int = 0,
    graine: int = bs.GRAINE,
    provider_model_id: int | None = None,
    variable_id: int | None = None,
    regimes: Regimes | None = None,
) -> list[AgregatCellule]:
    """Calcule les agrégats par `(provider, model, variable, lead_bin, période[, strate])`.

    Si `period_start` ou `period_end` sont omis, les bornes prennent respectivement le minimum et
    le maximum de `valid_time` parmi les paires retenues. `stratifier` ajoute les strates heure,
    saison et régime à la strate `toutes` ; `replicats > 0` calcule les IC bootstrap.
    `provider_model_id` / `variable_id` restreignent le calcul à une source et une variable.
    `regimes` : pluie et vent déjà lus (`lire_regimes`) sur une période couvrant celle-ci ;
    sinon ils sont lus ici.
    """
    _verifier_periode(period_start, period_end)
    if 0 < replicats < bs.REPLICATS_MIN:
        raise ValueError(f"au moins {bs.REPLICATS_MIN} réplicats (ou 0 : sans IC)")

    filtres = _filtres_paires(
        period_start, period_end, pair_version, provider_model_id, variable_id
    )
    blocs = _blocs(conn, filtres)
    if not blocs:
        return []
    debut = period_start if period_start is not None else min(b[2] for b in blocs)
    fin = period_end if period_end is not None else max(b[3] for b in blocs)

    colonnes = [
        provider_models.c.id.label("provider_model_id"),
        providers.c.code.label("provider"),
        provider_models.c.code.label("provider_model"),
        models.c.code.label("model"),
        variables.c.id.label("variable_id"),
        variables.c.code.label("variable"),
        variables.c.circular.label("circular"),
        pairs.c.lead_bin,
        pairs.c.valid_time,
        pairs.c.error.label("error"),
    ]
    requete = (
        select(*colonnes)
        .select_from(pairs)
        .join(forecasts, forecasts.c.id == pairs.c.forecast_id)
        .join(forecast_runs, forecast_runs.c.id == forecasts.c.run_id)
        .join(provider_models, provider_models.c.id == forecast_runs.c.provider_model_id)
        .join(providers, providers.c.id == provider_models.c.provider_id)
        .outerjoin(models, models.c.id == provider_models.c.model_id)
        .join(variables, variables.c.id == pairs.c.variable_id)
    )
    pluie: dict[tuple[int, datetime], float] = {}
    vent: dict[tuple[int, datetime], float] = {}
    if stratifier:
        # Régimes lus à part (une valeur par station et par heure) : une jointure sur des
        # sous-requêtes avec le QC donnait des plans en boucles imbriquées sans statistiques.
        requete = requete.join(
            observations, observations.c.id == pairs.c.observation_id
        ).add_columns(observations.c.station_id)
        pluie, vent = regimes if regimes is not None else lire_regimes(conn, debut, fin)

    # Une source, une variable et une tranche d'échéance à la fois : la mémoire reste bornée par
    # ce morceau. Les lignes lues sont aussitôt rangées dans des tableaux compacts.
    cellules: list[AgregatCellule] = []
    for (pmid, vid, _premier, _dernier), lead in product(blocs, LEAD_BINS):
        lignes = conn.execute(
            requete.where(
                *filtres,
                forecast_runs.c.provider_model_id == pmid,
                pairs.c.variable_id == vid,
                pairs.c.lead_bin == lead,
            ).order_by(pairs.c.valid_time, pairs.c.forecast_id, pairs.c.observation_id)
        ).all()
        if not lignes:
            continue
        r0 = lignes[0]
        prov, pmod, mod, var = str(r0.provider), str(r0.provider_model), r0.model, str(r0.variable)
        groupes: dict[tuple[str, str], tuple[array[int], array[float]]] = {}
        for r in lignes:
            # Normalisation défensive de l'erreur circulaire au cas où une paire serait hors
            # [-180, 180[.
            e = float(r.error)
            if r.circular:
                e = ((e + 180.0) % 360.0) - 180.0
                if e == 0.0:
                    e = 0.0
            us = (r.valid_time - _EPOQUE) // _MICRO
            if stratifier:
                cle = (r.station_id, r.valid_time)
                liste = strates(r.valid_time, pluie.get(cle), vent.get(cle))
            else:
                liste = [TOUTES]
            for st in liste:
                instants, erreurs = groupes.setdefault(st, (array("q"), array("d")))
                instants.append(us)
                erreurs.append(e)
        del lignes
        for (stype, sval), (instants, erreurs) in groupes.items():
            lbin = lead
            m = calculer_metriques(erreurs)
            if replicats:
                m = avec_intervalles(m, instants, erreurs, replicats=replicats, graine=graine)
            cellules.append(
                AgregatCellule(
                    provider_model_id=int(pmid),
                    provider=prov,
                    provider_model=pmod,
                    model=str(mod) if mod is not None else None,
                    variable_id=int(vid),
                    variable=var,
                    lead_bin=lbin,
                    period_start=debut,
                    period_end=fin,
                    metriques=m,
                    strate_type=stype,
                    strate=sval,
                )
            )
    return cellules


def _ic(ic: bs.Intervalle | None) -> tuple[float | None, float | None]:
    return (None, None) if ic is None else (ic.bas, ic.haut)


_COLONNES_MAJ = (
    "n",
    "me",
    "mae",
    "rmse",
    "sigma",
    "mae_debiaisee",
    "statut",
    "me_ci_low",
    "me_ci_high",
    "mae_ci_low",
    "mae_ci_high",
    "rmse_ci_low",
    "rmse_ci_high",
)


def calculer_et_stocker(
    conn: Connection,
    period_start: datetime | None = None,
    period_end: datetime | None = None,
    *,
    pair_version: str = appariement.ALGORITHME,
    fenetre: str = "jour",
    replicats: int | None = None,
    graine: int = bs.GRAINE,
    provider_model_id: int | None = None,
    variable_id: int | None = None,
    regimes: Regimes | None = None,
) -> BilanMetriques:
    """Calcule et stocke les métriques dans `metric_aggregates` ; l'appelant committe.

    `fenetre = 'jour'` : strate `toutes`, sans IC. Autre fenêtre : stratifiée, avec IC
    (`replicats`, `bootstrap.REPLICATS` par défaut). Les cellules de la même fenêtre et période
    (restreinte à la source / variable demandée) qui n'ont plus de paires sont supprimées ;
    pour `cumul`, la période est identifiée par sa seule fin, car son début suit la première
    paire exploitable (qui change après un rattrapage ou un nouveau QC).
    """
    if fenetre not in ("jour", *FENETRES_GLISSANTES):
        raise ValueError(f"fenêtre inconnue : {fenetre!r}")
    glissante = fenetre != "jour"
    if replicats is None:
        replicats = bs.REPLICATS if glissante else 0
    if not glissante and replicats:
        raise ValueError("les agrégats journaliers ne portent pas d'IC (replicats = 0)")
    # Calcul (lecture seule, long) avant le verrou, qui ne protège que l'écriture.
    cellules = agreger_periode(
        conn,
        period_start=period_start,
        period_end=period_end,
        pair_version=pair_version,
        stratifier=glissante,
        replicats=replicats,
        graine=graine,
        provider_model_id=provider_model_id,
        variable_id=variable_id,
        regimes=regimes,
    )
    conn.execute(select(func.pg_advisory_xact_lock(func.hashtext("wsb-metriques"))))

    debut = cellules[0].period_start if cellules else period_start
    fin = cellules[0].period_end if cellules else period_end
    if fin is None:  # aucune paire et aucune borne : rien à remplacer
        return BilanMetriques(0, 0, 0, 0)
    portee = [
        metric_aggregates.c.algorithm_version == ALGORITHME,
        metric_aggregates.c.fenetre == fenetre,
        metric_aggregates.c.period_end == fin,
    ]
    if fenetre != "cumul":
        if debut is None:
            return BilanMetriques(0, 0, 0, 0)
        portee.append(metric_aggregates.c.period_start == debut)
    if provider_model_id is not None:
        portee.append(metric_aggregates.c.provider_model_id == provider_model_id)
    if variable_id is not None:
        portee.append(metric_aggregates.c.variable_id == variable_id)

    pk = list(metric_aggregates.primary_key.columns)
    actives = {
        (
            ALGORITHME,
            c.provider_model_id,
            c.variable_id,
            c.lead_bin,
            fenetre,
            c.period_start,
            c.period_end,
            c.strate_type,
            c.strate,
        )
        for c in cellules
    }
    # Supprime les cellules de la portée qui n'ont plus de paires (ou un ancien début de cumul).
    supprimees = 0
    for cle in (tuple(r) for r in conn.execute(select(*pk).where(*portee))):
        if cle not in actives:
            supprimees += (
                conn.execute(
                    delete(metric_aggregates).where(
                        *(col == v for col, v in zip(pk, cle, strict=True))
                    )
                ).rowcount
                or 0
            )

    valeurs = []
    for c in cellules:
        m = c.metriques
        (me_lo, me_hi), (mae_lo, mae_hi), (rmse_lo, rmse_hi) = map(
            _ic, (m.ic_me, m.ic_mae, m.ic_rmse)
        )
        valeurs.append(
            {
                "algorithm_version": ALGORITHME,
                "provider_model_id": c.provider_model_id,
                "variable_id": c.variable_id,
                "lead_bin": c.lead_bin,
                "fenetre": fenetre,
                "period_start": c.period_start,
                "period_end": c.period_end,
                "strate_type": c.strate_type,
                "strate": c.strate,
                "n": m.n,
                "me": m.me,
                "mae": m.mae,
                "rmse": m.rmse,
                "sigma": m.sigma,
                "mae_debiaisee": m.mae_debiaisee,
                "statut": m.statut,
                "me_ci_low": me_lo,
                "me_ci_high": me_hi,
                "mae_ci_low": mae_lo,
                "mae_ci_high": mae_hi,
                "rmse_ci_low": rmse_lo,
                "rmse_ci_high": rmse_hi,
            }
        )
    inserees = 0
    modifiees = 0
    # Lots : une fenêtre stratifiée compte des milliers de cellules (limite de paramètres).
    for i in range(0, len(valeurs), 1000):
        ins = insert(metric_aggregates).values(valeurs[i : i + 1000])
        stmt = ins.on_conflict_do_update(
            index_elements=pk,
            set_={col: getattr(ins.excluded, col) for col in _COLONNES_MAJ},
            where=or_(
                *(
                    getattr(metric_aggregates.c, col).is_distinct_from(getattr(ins.excluded, col))
                    for col in _COLONNES_MAJ
                )
            ),
        ).returning(literal_column("xmax = 0", Boolean))
        retours = conn.execute(stmt).scalars().all()
        inserees += sum(retours)
        modifiees += len(retours) - sum(retours)
    return BilanMetriques(
        cellules=len(cellules),
        inserees=inserees,
        modifiees=modifiees,
        supprimees=supprimees,
    )


def bornes_fenetre(fenetre: str, fin_jour: datetime) -> tuple[datetime | None, datetime]:
    """Bornes inclusives d'une fenêtre glissante finissant à `fin_jour` (fin de J-1).

    `30j` / `90j` : les N journées UTC complètes jusqu'à `fin_jour` ; `cumul` : début `None`
    (première paire exploitable, donc après la mise en service de la station).
    """
    if fin_jour.utcoffset() is None:
        raise ValueError("fin_jour doit être horodaté avec fuseau (UTC)")
    jours = FENETRES_GLISSANTES[fenetre]
    if jours is None:
        return None, fin_jour
    debut_dernier_jour = fin_jour.astimezone(UTC).replace(hour=0, minute=0, second=0, microsecond=0)
    return debut_dernier_jour - timedelta(days=jours - 1), fin_jour


def calculer_fenetre(
    ouvrir: Callable[[], AbstractContextManager[Connection]],
    fenetre: str,
    fin_jour: datetime,
    *,
    pair_version: str = appariement.ALGORITHME,
    replicats: int = bs.REPLICATS,
    graine: int = bs.GRAINE,
) -> BilanMetriques:
    """Fenêtre glissante stratifiée finissant à `fin_jour`, une transaction par source et variable.

    `ouvrir` fournit une connexion dans une transaction qui committe à la sortie
    (`engine.begin` en production). Le début du `cumul` est fixé une fois pour toutes les
    sources : la première paire exploitable, toutes sources confondues.
    """
    if fenetre not in FENETRES_GLISSANTES:
        raise ValueError(f"fenêtre glissante inconnue : {fenetre!r}")
    debut, fin = bornes_fenetre(fenetre, fin_jour)
    with ouvrir() as conn:
        blocs = _blocs(conn, _filtres_paires(debut, fin, pair_version, None, None))
        existants = conn.execute(
            select(metric_aggregates.c.provider_model_id, metric_aggregates.c.variable_id)
            .where(
                metric_aggregates.c.algorithm_version == ALGORITHME,
                metric_aggregates.c.fenetre == fenetre,
                metric_aggregates.c.period_end == fin,
            )
            .distinct()
        ).all()
    if debut is None and blocs:
        debut = min(b[2] for b in blocs)
    if debut is None and not existants:
        return BilanMetriques(0, 0, 0, 0)
    # Régimes lus une fois par fenêtre, pas une fois par source et variable.
    regimes: Regimes = ({}, {})
    if debut is not None:
        with ouvrir() as conn:
            regimes = lire_regimes(conn, debut, fin)
    bilan = BilanMetriques(0, 0, 0, 0)
    for pmid, vid in sorted({(b[0], b[1]) for b in blocs} | {(e[0], e[1]) for e in existants}):
        with ouvrir() as conn:
            bilan += calculer_et_stocker(
                conn,
                debut,
                fin,
                pair_version=pair_version,
                fenetre=fenetre,
                replicats=replicats,
                graine=graine,
                provider_model_id=pmid,
                variable_id=vid,
                regimes=regimes,
            )
    return bilan
