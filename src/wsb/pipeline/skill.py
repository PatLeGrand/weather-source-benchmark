"""Baseline de persistance et skill score (#123).

Persistance : pour une paire QC-valide d'un run émis à `issued_at`, la prévision de référence
est la dernière observation QC-valide (station en service, #158) de la même station et
variable telle que
`issued_at - AGE_MAX <= valid_time < issued_at`. Sans telle observation, la paire est écartée
du fournisseur comme de la référence : les deux erreurs portent toujours sur les mêmes paires.

Le skill score ne connaît que des couples `(erreur fournisseur, erreur référence)` : toute
référence (persistance, climatologie) s'y branche en produisant des `LigneSkill`.
Sans intervalle de confiance : aucune conclusion de classement.
"""

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta

from sqlalchemy import Connection, select, true

from wsb.pipeline import appariement
from wsb.pipeline.metriques import calculer_metriques, erreur_circulaire, erreur_paire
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
)

AGE_MAX = timedelta(hours=3)
TRANCHE_PERSISTANCE = "0-6"


@dataclass(frozen=True)
class LigneSkill:
    source: str
    station: str
    lead_bin: str
    valid_time: datetime
    error: float
    error_ref: float


@dataclass(frozen=True)
class SkillScore:
    n: int
    mae: float
    mae_ref: float
    rmse: float
    rmse_ref: float
    ss_mae: float | None  # None : MAE_ref = 0, skill score indéfini
    ss_rmse: float | None

    @property
    def bat_reference(self) -> bool:
        return self.mae < self.mae_ref


@dataclass(frozen=True)
class CelluleSkill:
    source: str
    station: str
    lead_bin: str
    score: SkillScore


def skill_score(erreurs: Sequence[tuple[float, float]]) -> SkillScore:
    """`SS = 1 - X_f / X_ref` (X = MAE, RMSE) sur des couples `(erreur, erreur_ref)`."""
    f = calculer_metriques([e for e, _ in erreurs])
    r = calculer_metriques([e for _, e in erreurs])
    return SkillScore(
        n=f.n,
        mae=f.mae,
        mae_ref=r.mae,
        rmse=f.rmse,
        rmse_ref=r.rmse,
        ss_mae=None if r.mae == 0 else 1 - f.mae / r.mae,
        ss_rmse=None if r.rmse == 0 else 1 - f.rmse / r.rmse,
    )


def construire_cellules(lignes: Sequence[LigneSkill]) -> list[CelluleSkill]:
    """Skill score par `(source, station, lead_bin)` ; la variable est fixée par l'appelant."""
    groupes: dict[tuple[str, str, str], list[tuple[float, float]]] = {}
    for li in lignes:
        groupes.setdefault((li.source, li.station, li.lead_bin), []).append(
            (li.error, li.error_ref)
        )
    ordre = {b: i for i, b in enumerate(LEAD_BINS)}
    cles = sorted(groupes, key=lambda k: (ordre.get(k[2], len(ordre)), k[1], k[0]))
    return [CelluleSkill(*k, score=skill_score(groupes[k])) for k in cles]


def skill_mae_interdit(variable: str) -> bool:
    """Précipitations : le MAE récompense « 0 mm », réservées aux scores catégoriels."""
    return variable.startswith("precipitation")


def ne_bat_pas_persistance(cellule: CelluleSkill) -> bool:
    return cellule.lead_bin == TRANCHE_PERSISTANCE and not cellule.score.bat_reference


def charger_persistance(
    conn: Connection, variable_id: int, debut: datetime, fin: datetime, *, circulaire: bool
) -> tuple[list[LigneSkill], int]:
    """Paires QC-valides avec leur erreur de persistance, et nombre de paires sans persistance."""
    if debut.tzinfo is None or fin.tzinfo is None:
        raise ValueError("debut et fin doivent être horodatés avec fuseau (UTC)")
    cible = observations.alias("cible")
    persistance = (
        select(observations.c.value)
        .where(
            observations.c.station_id == cible.c.station_id,
            observations.c.variable_id == cible.c.variable_id,
            observations.c.valid_time < forecast_runs.c.issued_at,
            observations.c.valid_time >= forecast_runs.c.issued_at - AGE_MAX,
            appariement.qc_valide(),
            appariement.en_service(),
        )
        .order_by(observations.c.valid_time.desc())
        .limit(1)
        .lateral("persistance")
    )
    rows = conn.execute(
        select(
            providers.c.code.label("provider"),
            provider_models.c.code.label("provider_model"),
            stations.c.code.label("station"),
            pairs.c.lead_bin,
            pairs.c.valid_time,
            pairs.c.error,
            cible.c.value.label("observation"),
            persistance.c.value.label("persistance"),
        )
        .select_from(pairs)
        .join(cible, cible.c.id == pairs.c.observation_id)
        .join(stations, stations.c.id == cible.c.station_id)
        .join(forecasts, forecasts.c.id == pairs.c.forecast_id)
        .join(forecast_runs, forecast_runs.c.id == forecasts.c.run_id)
        .join(provider_models, provider_models.c.id == forecast_runs.c.provider_model_id)
        .join(providers, providers.c.id == provider_models.c.provider_id)
        .outerjoin(persistance, true())
        .where(
            pairs.c.algorithm_version == appariement.ALGORITHME,
            pairs.c.qc_ok.is_(True),
            pairs.c.lead_bin.is_not(None),
            pairs.c.variable_id == variable_id,
            pairs.c.valid_time >= debut,
            pairs.c.valid_time <= fin,
        )
        .order_by(pairs.c.valid_time, pairs.c.forecast_id, pairs.c.observation_id)
    ).all()
    lignes = []
    sans_persistance = 0
    for r in rows:
        if r.persistance is None:
            sans_persistance += 1
            continue
        e = float(r.error)
        if circulaire:
            e = erreur_circulaire(e, 0.0)
        e_ref = erreur_paire(float(r.persistance), float(r.observation), circulaire=circulaire)
        source = f"{r.provider}/{r.provider_model}"
        lignes.append(LigneSkill(source, str(r.station), str(r.lead_bin), r.valid_time, e, e_ref))
    return lignes, sans_persistance


def formater(
    cellules: Sequence[CelluleSkill],
    variable: str,
    debut: datetime,
    fin: datetime,
    sans_persistance: int,
) -> str:
    fmt = "%Y-%m-%d %H:%MZ"
    tete = [
        BANDEAU,
        f"Variable {variable} — fenêtre {debut:{fmt}} → {fin:{fmt}} (UTC)",
        "Référence : persistance (dernière observation QC-valide dans "
        f"[issued_at - {AGE_MAX.seconds // 3600} h, issued_at[), mêmes paires que la source",
        f"Paires écartées faute d'observation à l'émission : {sans_persistance}",
    ]
    if not cellules:
        return "\n".join([*tete, "Aucune paire QC-valide avec persistance sur la période."])

    def ss(x: float | None) -> str:
        return "indéfini" if x is None else f"{x:+.3f}"

    entetes = (
        "fournisseur/modèle",
        "station",
        "lead_bin",
        "N",
        "MAE",
        "MAE_pers",
        "SS_MAE",
        "RMSE",
        "RMSE_pers",
        "SS_RMSE",
        "signal",
    )
    corps = [
        (
            c.source,
            c.station,
            c.lead_bin,
            str(c.score.n),
            f"{c.score.mae:.3f}",
            f"{c.score.mae_ref:.3f}",
            ss(c.score.ss_mae),
            f"{c.score.rmse:.3f}",
            f"{c.score.rmse_ref:.3f}",
            ss(c.score.ss_rmse),
            "NE BAT PAS LA PERSISTANCE" if ne_bat_pas_persistance(c) else "",
        )
        for c in cellules
    ]
    largeurs = [max(len(r[i]) for r in (entetes, *corps)) for i in range(len(entetes))]
    droite = set(range(3, 10))

    def ligne(cols: Sequence[str]) -> str:
        return "  ".join(
            c.rjust(w) if i in droite else c.ljust(w)
            for i, (c, w) in enumerate(zip(cols, largeurs, strict=True))
        ).rstrip()

    return "\n".join(
        [*tete, "", ligne(entetes), ligne(["-" * w for w in largeurs])] + [ligne(r) for r in corps]
    )
