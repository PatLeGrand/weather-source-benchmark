"""Appariement observations ↔ prévisions (#60).

Chaque observation horaire est appariée à toutes les prévisions visant la même location (celle
de sa station), la même variable et le même `valid_time` ; pour une variable appariée par
fenêtre (`config/variables.yaml`), les fenêtres doivent aussi être égales. L'échéance ne sert
pas à la jointure : elle stratifie (`lead_bin`). Idempotent : une paire existante n'est jamais
dupliquée, seul `qc_ok` est rafraîchi.

`qc_ok` = observation exploitable : `observation_valide` du QC (#58) **et** station en service
(#158). En service : `stations.commissioned_on` renseignée et observation (début de fenêtre,
sinon `valid_time`) à partir de 00:00 UTC ce jour-là. Date absente : toutes les paires de la
station restent `qc_ok = false`, donc aucun score (`insufficient_data`). Rien n'est supprimé ;
renseigner la date puis relancer l'appariement rafraîchit `qc_ok` des paires existantes.
"""

from dataclasses import dataclass
from typing import Any

from sqlalchemy import (
    ARRAY,
    Boolean,
    ColumnElement,
    Connection,
    Date,
    DateTime,
    Text,
    and_,
    case,
    cast,
    exists,
    func,
    literal,
    literal_column,
    not_,
    or_,
    select,
)
from sqlalchemy.dialects.postgresql import insert

from wsb.pipeline import qc
from wsb.schema import (
    forecast_runs,
    forecasts,
    observations,
    pairs,
    qc_events,
    rebasages_derive,
    stations,
    variables,
)

# Table `observations` ou un de ses alias.
Observations = Any

ALGORITHME = "appariement-1"


@dataclass(frozen=True)
class Bilan:
    nouvelles: int
    qc_modifiees: int


def tranche(lead: Any) -> ColumnElement[Any]:
    return case(
        (lead < 6, "0-6"),
        (lead < 24, "6-24"),
        (lead < 48, "24-48"),
        (lead < 72, "48-72"),
        (lead >= 72, "72+"),
    )


def qc_valide(obs: Observations = observations) -> ColumnElement[bool]:
    """Vrai si l'observation `obs` n'a aucun flag excluant (initial ou `qc_events`).

    Rebasage (#237) : un `SENSOR_DRIFT` d'un épisode commencé avant une décision `depuis` de la
    même station et variable n'exclut plus les observations à partir de 00:00 UTC ce jour-là.
    Le flag reste dans `qc_events` ; les heures d'avant `depuis` restent exclues.
    """
    informatifs = cast(sorted(qc.FLAGS_INFORMATIFS), ARRAY(Text))
    rb = rebasages_derive
    neutralise = and_(
        qc_events.c.flag == "SENSOR_DRIFT",
        exists()
        .where(
            rb.c.station_id == qc_events.c.station_id,
            rb.c.variable_id == qc_events.c.variable_id,
            # `<=` : rebaser au jour du remplacement (= début de l'épisode) est le cas nominal.
            # Un épisode suivant commence au plus tôt 20 jours après (référence à refaire).
            cast(qc_events.c.details["debut_derive"].astext, Date()) <= rb.c.depuis,
            func.coalesce(obs.c.window_start, obs.c.valid_time)
            >= func.timezone("UTC", cast(rb.c.depuis, DateTime())),
        )
        # Corrélé à `qc_events` et à `obs` des requêtes englobantes, pas seulement la plus proche.
        .correlate_except(rb),
    )
    evenement_exclu = exists().where(
        qc_events.c.observation_id == obs.c.id,
        qc_events.c.algorithm_version == qc.ALGORITHME,
        qc_events.c.flag.not_in(qc.FLAGS_INFORMATIFS),
        not_(neutralise),
    )
    return and_(obs.c.qc_flags.contained_by(informatifs), not_(evenement_exclu))


def en_service(obs: Observations = observations) -> ColumnElement[bool]:
    """Vrai si l'observation `obs` date de la mise en service de sa station (`stations` joint).

    `commissioned_on` est une date UTC : la borne est 00:00 UTC, explicitement (indépendante
    du fuseau de session). Une fenêtre commencée avant la mise en service est exclue.
    """
    debut = func.timezone("UTC", cast(stations.c.commissioned_on, DateTime()))
    return and_(
        stations.c.commissioned_on.is_not(None),
        func.coalesce(obs.c.window_start, obs.c.valid_time) >= debut,
    )


def _erreur() -> ColumnElement[float]:
    ecart = forecasts.c.value - observations.c.value
    # Variable circulaire : écart ramené dans [-180, 180[.
    return case(
        (variables.c.circular, ecart - 360 * func.floor((ecart + 180) / 360)),
        else_=ecart,
    )


def apparier(conn: Connection) -> Bilan:
    """Calcule les paires de `ALGORITHME` ; l'appelant committe."""
    conn.execute(select(func.pg_advisory_xact_lock(func.hashtext("wsb-appariement"))))
    source = (
        select(
            literal(ALGORITHME).label("algorithm_version"),
            forecasts.c.id.label("forecast_id"),
            observations.c.id.label("observation_id"),
            observations.c.variable_id,
            observations.c.valid_time,
            forecasts.c.lead_time_hours,
            tranche(forecasts.c.lead_time_hours).label("lead_bin"),
            _erreur().label("error"),
            and_(qc_valide(), en_service()).label("qc_ok"),
        )
        .select_from(observations)
        .join(stations, stations.c.id == observations.c.station_id)
        .join(variables, variables.c.id == observations.c.variable_id)
        .join(forecast_runs, forecast_runs.c.location_id == stations.c.location_id)
        .join(
            forecasts,
            and_(
                forecasts.c.run_id == forecast_runs.c.id,
                forecasts.c.variable_id == observations.c.variable_id,
                forecasts.c.valid_time == observations.c.valid_time,
            ),
        )
        .where(
            or_(
                variables.c.pairing == "valid_time",
                and_(
                    variables.c.pairing == "fenetre",
                    forecasts.c.window_start == observations.c.window_start,
                    forecasts.c.window_end == observations.c.window_end,
                ),
            )
        )
    )
    ins = insert(pairs).from_select([c.name for c in source.selected_columns], source)
    stmt = ins.on_conflict_do_update(
        index_elements=list(pairs.primary_key.columns),
        set_={"qc_ok": ins.excluded.qc_ok},
        where=pairs.c.qc_ok.is_distinct_from(ins.excluded.qc_ok),
    ).returning(literal_column("xmax = 0", Boolean))  # vrai si insérée, faux si mise à jour
    inseres = conn.execute(stmt).scalars().all()
    nouvelles = sum(inseres)
    return Bilan(nouvelles=nouvelles, qc_modifiees=len(inseres) - nouvelles)
