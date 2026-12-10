"""Job transactionnel de normalisation puis QC, sans accès réseau fournisseur."""

from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

from sqlalchemy import Connection, delete, select, text

from wsb.pipeline import observations as obs
from wsb.pipeline import qc
from wsb.pipeline.persistance_previsions import normaliser_previsions
from wsb.registry import Registre
from wsb.schema import forecasts, observations, qc_events


@dataclass
class Bilan:
    observations: int = 0
    previsions: int = 0
    evenements: int = 0
    echecs_previsions: int = 0  # nouveaux payloads fournisseur en échec (journalisés, non retentés)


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
    resultat_prev = normaliser_previsions(conn, registre, depuis=depuis, racine=racine)
    bilan.previsions = resultat_prev.previsions
    bilan.echecs_previsions = sum(resultat_prev.echecs.values())
    resultat_obs = obs.normaliser(conn, racine=racine)
    bilan.observations = resultat_obs.observations
    bilan.evenements = resultat_obs.calmes + qc.controler(conn, racine=racine).evenements
    return bilan
