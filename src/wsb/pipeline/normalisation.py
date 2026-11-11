"""Job transactionnel de normalisation puis QC, sans accès réseau fournisseur."""

from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

import httpx
from sqlalchemy import Connection, delete, exists, select, text
from sqlalchemy.dialects.postgresql import insert

import wsb.providers  # noqa: F401
from wsb.archive import lire_blob
from wsb.pipeline import observations as obs
from wsb.pipeline import previsions, qc
from wsb.providers.base import RawPayload, adapter_for
from wsb.registry import Registre
from wsb.schema import (
    forecast_runs,
    forecasts,
    locations,
    observations,
    provider_models,
    providers,
    qc_events,
    raw_payloads,
    variables,
)


@dataclass
class Bilan:
    observations: int = 0
    previsions: int = 0
    evenements: int = 0


def _purger(conn: Connection, depuis: datetime) -> None:
    # Réservé au propriétaire : le rôle wsb_app ne peut pas lever les protections.
    # Les ALTER sont transactionnels ; tout échec rétablit aussi les triggers.
    tables = ("qc_events", "observations", "forecasts")
    conn.execute(text("LOCK TABLE qc_events, observations, forecasts IN ACCESS EXCLUSIVE MODE"))
    for table in tables:
        conn.execute(text(f"ALTER TABLE {table} DISABLE TRIGGER {table}_ajout_seul"))
    conn.execute(
        delete(qc_events).where(
            (qc_events.c.window_end >= depuis)
            | qc_events.c.observation_id.in_(
                select(observations.c.id).where(observations.c.valid_time >= depuis)
            )
        )
    )
    conn.execute(delete(observations).where(observations.c.valid_time >= depuis))
    conn.execute(delete(forecasts).where(forecasts.c.valid_time >= depuis))
    for table in tables:
        conn.execute(text(f"ALTER TABLE {table} ENABLE TRIGGER {table}_ajout_seul"))


def normaliser(
    conn: Connection,
    registre: Registre,
    *,
    depuis: datetime | None = None,
    racine: Path | None = None,
) -> Bilan:
    """Rejoue à partir de valid_time >= depuis (UTC), sinon traite les nouveaux payloads.

    Le replay exige le propriétaire des tables. L'appelant ouvre une transaction unique.
    Les runs, les incidents et toute l'archive brute restent conservés.
    """
    conn.execute(text("SELECT pg_advisory_xact_lock(hashtext('wsb-normalize'))"))
    if depuis is not None:
        _purger(conn, depuis)
    bilan = Bilan()
    unites = dict(conn.execute(select(variables.c.code, variables.c.unit)).tuples().all())
    ids_variables = dict(conn.execute(select(variables.c.code, variables.c.id)).tuples().all())
    ids_lieux = dict(conn.execute(select(locations.c.code, locations.c.id)).tuples().all())
    ids_sources = {
        f"{p}/{m}": ident
        for p, m, ident in conn.execute(
            select(providers.c.code, provider_models.c.code, provider_models.c.id).join(
                provider_models, provider_models.c.provider_id == providers.c.id
            )
        )
    }
    requete = select(raw_payloads).where(
        ~raw_payloads.c.source.startswith("station:"),
        raw_payloads.c.source != "eccc/normales-1991-2020",
        raw_payloads.c.quarantine_reason.is_(None),
        raw_payloads.c.http_status == 200,
    )
    if depuis is None:
        requete = requete.where(
            ~exists(select(forecasts.c.id).where(forecasts.c.payload_id == raw_payloads.c.id))
        )

    # Interdit toute requête accidentelle d'un adaptateur pendant le parse.
    def sans_reseau(request: httpx.Request) -> httpx.Response:
        raise RuntimeError("Le job de normalisation ne doit pas accéder au réseau")

    with httpx.Client(transport=httpx.MockTransport(sans_reseau)) as client:
        for row in conn.execute(
            requete.order_by(raw_payloads.c.fetched_at, raw_payloads.c.id)
        ).mappings():
            source = registre.source(row["source"])
            payload = RawPayload(
                source_id=row["source"],
                location_id=row["location"],
                fetched_at=row["fetched_at"],
                url=row["url"],
                http_status=row["http_status"],
                body=lire_blob(row["blob_path"], racine),
                hash_version=row["hash_version"],
            )
            points = adapter_for(source, client).parse(payload)
            resultat = previsions.normaliser(points, source, unites)
            for n in resultat.previsions:
                if depuis is not None and n.valid_time < depuis:
                    continue
                cle = [
                    forecast_runs.c.provider_model_id == ids_sources[source.id],
                    forecast_runs.c.location_id == ids_lieux[n.location_id],
                    forecast_runs.c.issued_at == n.issued_at,
                ]
                if n.issued_at is None:
                    cle.append(forecast_runs.c.fetched_at == payload.fetched_at)
                conn.execute(
                    insert(forecast_runs)
                    .values(
                        provider_model_id=ids_sources[source.id],
                        location_id=ids_lieux[n.location_id],
                        issued_at=n.issued_at,
                        fetched_at=payload.fetched_at,
                        payload_id=row["id"],
                    )
                    .on_conflict_do_nothing()
                )
                run_id = conn.execute(select(forecast_runs.c.id).where(*cle)).scalar_one()
                inseree = conn.execute(
                    insert(forecasts)
                    .values(
                        previsions.ligne_forecast(
                            n,
                            run_id=run_id,
                            variable_id=ids_variables[n.variable],
                            payload_id=row["id"],
                        )
                    )
                    .on_conflict_do_nothing()
                    .returning(forecasts.c.id)
                ).first()
                bilan.previsions += inseree is not None
    resultat_obs = obs.normaliser(conn, racine=racine)
    bilan.observations = resultat_obs.observations
    bilan.evenements = resultat_obs.calmes + qc.controler(conn).evenements
    return bilan
