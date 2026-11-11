"""Moteur de métriques MVP (#61).

Calcule, sur les paires QC-valides (`qc_ok = true`, hors snapshots sans `lead_bin`), les
métriques déterministes par `(provider, model, variable, lead_bin, période)` avec `N` :
- `ME` (biais moyen) : `mean(e)`
- `MAE` (erreur absolue moyenne) : `mean(abs(e))`
- `RMSE` (erreur quadratique moyenne) : `sqrt(mean(e^2))`
- `sigma` (écart-type de l'erreur, `ddof=0`) : `sqrt(mean((e - ME)^2))`
- `MAE débiaisée` : `mean(abs(e - ME))`

Pour la direction du vent (`wind_direction_10m`, circulaire), l'écart élémentaire est ramené
dans `[-180°, 180°[` via `((f - o + 180) % 360) - 180`. En Phase 1, aucun intervalle de
confiance n'est calculé (`ci_low` et `ci_high` restent `NULL`) : aucune conclusion de
classement ne peut en être tirée.
"""

import math
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime

from sqlalchemy import (
    Boolean,
    Connection,
    delete,
    func,
    literal_column,
    or_,
    select,
)
from sqlalchemy.dialects.postgresql import insert

from wsb.pipeline import appariement
from wsb.schema import (
    forecast_runs,
    forecasts,
    metric_aggregates,
    models,
    pairs,
    provider_models,
    providers,
    variables,
)

ALGORITHME = "metriques-1"


@dataclass(frozen=True)
class Metriques:
    n: int
    me: float
    mae: float
    rmse: float
    sigma: float
    mae_debiaisee: float
    ci_low: float | None = None
    ci_high: float | None = None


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


@dataclass(frozen=True)
class BilanMetriques:
    cellules: int
    inserees: int
    modifiees: int
    supprimees: int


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


def agreger_periode(
    conn: Connection,
    period_start: datetime | None = None,
    period_end: datetime | None = None,
    *,
    pair_version: str = appariement.ALGORITHME,
) -> list[AgregatCellule]:
    """Calcule les agrégats par `(provider, model, variable, lead_bin, période)` depuis `pairs`.

    Si `period_start` ou `period_end` sont omis, les bornes prennent respectivement le minimum et
    le maximum de `valid_time` parmi les paires retenues.
    """
    if (period_start is not None and period_start.tzinfo is None) or (
        period_end is not None and period_end.tzinfo is None
    ):
        raise ValueError("period_start et period_end doivent être horodatés avec fuseau (UTC)")
    if period_start is not None and period_end is not None and period_start > period_end:
        raise ValueError("period_start doit être inférieur ou égal à period_end")

    filtres = [
        pairs.c.algorithm_version == pair_version,
        pairs.c.qc_ok.is_(True),
        pairs.c.lead_bin.is_not(None),
    ]
    if period_start is not None:
        filtres.append(pairs.c.valid_time >= period_start)
    if period_end is not None:
        filtres.append(pairs.c.valid_time <= period_end)

    # Normalisation défensive de l'erreur circulaire au cas où une paire serait hors [-180, 180[.
    err_col = pairs.c.error
    rows = conn.execute(
        select(
            provider_models.c.id.label("provider_model_id"),
            providers.c.code.label("provider"),
            provider_models.c.code.label("provider_model"),
            models.c.code.label("model"),
            variables.c.id.label("variable_id"),
            variables.c.code.label("variable"),
            variables.c.circular.label("circular"),
            pairs.c.lead_bin,
            pairs.c.valid_time,
            err_col.label("error"),
        )
        .select_from(pairs)
        .join(forecasts, forecasts.c.id == pairs.c.forecast_id)
        .join(forecast_runs, forecast_runs.c.id == forecasts.c.run_id)
        .join(provider_models, provider_models.c.id == forecast_runs.c.provider_model_id)
        .join(providers, providers.c.id == provider_models.c.provider_id)
        .outerjoin(models, models.c.id == provider_models.c.model_id)
        .join(variables, variables.c.id == pairs.c.variable_id)
        .where(*filtres)
        .order_by(
            providers.c.code,
            provider_models.c.code,
            variables.c.code,
            pairs.c.lead_bin,
            pairs.c.valid_time,
            pairs.c.forecast_id,
            pairs.c.observation_id,
        )
    ).all()

    if not rows:
        return []

    debut = period_start if period_start is not None else min(r.valid_time for r in rows)
    fin = period_end if period_end is not None else max(r.valid_time for r in rows)

    groupes: dict[tuple[int, str, str, str | None, int, str, str], list[float]] = {}
    for r in rows:
        cle = (
            int(r.provider_model_id),
            str(r.provider),
            str(r.provider_model),
            str(r.model) if r.model is not None else None,
            int(r.variable_id),
            str(r.variable),
            str(r.lead_bin),
        )
        e = float(r.error)
        if r.circular:
            e = ((e + 180.0) % 360.0) - 180.0
            if e == 0.0:
                e = 0.0
        groupes.setdefault(cle, []).append(e)

    cellules: list[AgregatCellule] = []
    for (pmid, prov, pmod, mod, vid, var, lbin), errs in groupes.items():
        cellules.append(
            AgregatCellule(
                provider_model_id=pmid,
                provider=prov,
                provider_model=pmod,
                model=mod,
                variable_id=vid,
                variable=var,
                lead_bin=lbin,
                period_start=debut,
                period_end=fin,
                metriques=calculer_metriques(errs),
            )
        )
    return cellules


def calculer_et_stocker(
    conn: Connection,
    period_start: datetime | None = None,
    period_end: datetime | None = None,
    *,
    pair_version: str = appariement.ALGORITHME,
) -> BilanMetriques:
    """Calcule et stocke les métriques dans `metric_aggregates` ; l'appelant committe."""
    conn.execute(select(func.pg_advisory_xact_lock(func.hashtext("wsb-metriques"))))
    cellules = agreger_periode(
        conn, period_start=period_start, period_end=period_end, pair_version=pair_version
    )
    if not cellules:
        supprimees = 0
        if period_start is not None and period_end is not None:
            supprimees = (
                conn.execute(
                    delete(metric_aggregates).where(
                        metric_aggregates.c.algorithm_version == ALGORITHME,
                        metric_aggregates.c.period_start == period_start,
                        metric_aggregates.c.period_end == period_end,
                    )
                ).rowcount
                or 0
            )
        return BilanMetriques(cellules=0, inserees=0, modifiees=0, supprimees=supprimees)

    debut = cellules[0].period_start
    fin = cellules[0].period_end
    cles_actives = {(c.provider_model_id, c.variable_id, c.lead_bin) for c in cellules}

    # Supprime les cellules de cette même période qui n'ont plus de paires QC-valides.
    existantes = conn.execute(
        select(
            metric_aggregates.c.provider_model_id,
            metric_aggregates.c.variable_id,
            metric_aggregates.c.lead_bin,
        ).where(
            metric_aggregates.c.algorithm_version == ALGORITHME,
            metric_aggregates.c.period_start == debut,
            metric_aggregates.c.period_end == fin,
        )
    ).all()
    obsoletes = [
        (r.provider_model_id, r.variable_id, r.lead_bin)
        for r in existantes
        if (r.provider_model_id, r.variable_id, r.lead_bin) not in cles_actives
    ]
    supprimees = 0
    for pmid, vid, lbin in obsoletes:
        supprimees += (
            conn.execute(
                delete(metric_aggregates).where(
                    metric_aggregates.c.algorithm_version == ALGORITHME,
                    metric_aggregates.c.provider_model_id == pmid,
                    metric_aggregates.c.variable_id == vid,
                    metric_aggregates.c.lead_bin == lbin,
                    metric_aggregates.c.period_start == debut,
                    metric_aggregates.c.period_end == fin,
                )
            ).rowcount
            or 0
        )

    valeurs = [
        {
            "algorithm_version": ALGORITHME,
            "provider_model_id": c.provider_model_id,
            "variable_id": c.variable_id,
            "lead_bin": c.lead_bin,
            "period_start": c.period_start,
            "period_end": c.period_end,
            "n": c.metriques.n,
            "me": c.metriques.me,
            "mae": c.metriques.mae,
            "rmse": c.metriques.rmse,
            "sigma": c.metriques.sigma,
            "mae_debiaisee": c.metriques.mae_debiaisee,
            "ci_low": c.metriques.ci_low,
            "ci_high": c.metriques.ci_high,
        }
        for c in cellules
    ]
    ins = insert(metric_aggregates).values(valeurs)
    colonnes_maj = ("n", "me", "mae", "rmse", "sigma", "mae_debiaisee", "ci_low", "ci_high")
    stmt = ins.on_conflict_do_update(
        index_elements=list(metric_aggregates.primary_key.columns),
        set_={col: getattr(ins.excluded, col) for col in colonnes_maj},
        where=or_(
            *(
                getattr(metric_aggregates.c, col).is_distinct_from(getattr(ins.excluded, col))
                for col in colonnes_maj
            )
        ),
    ).returning(literal_column("xmax = 0", Boolean))
    retours = conn.execute(stmt).scalars().all()
    inserees = sum(retours)
    modifiees = len(retours) - inserees
    return BilanMetriques(
        cellules=len(cellules),
        inserees=inserees,
        modifiees=modifiees,
        supprimees=supprimees,
    )
