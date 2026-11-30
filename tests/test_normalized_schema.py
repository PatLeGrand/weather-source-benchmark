"""Tables #40 : intégrité, rejeu, temps et protections sous PostgreSQL réel."""

from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
from alembic import command
from alembic.config import Config
from sqlalchemy import Connection, Table, insert, select, text
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.exc import DBAPIError, IntegrityError

from wsb import schema as s
from wsb.referentiel import load_referentiel
from wsb.seed import seed

pytestmark = pytest.mark.db
T = datetime(2026, 11, 4, 12, tzinfo=UTC)
H = timedelta(hours=1)
TABLES = (
    s.observations,
    s.forecast_runs,
    s.forecasts,
    s.qc_events,
    s.provider_incidents,
    s.provider_calls,
    s.payload_normalisations,
)


@pytest.fixture
def lignes(conn: Connection, config_dir: Path) -> dict[str, dict[str, Any]]:
    seed(conn, load_referentiel(config_dir))
    station = conn.execute(select(s.stations.c.id)).scalar_one()
    location = conn.execute(select(s.locations.c.id)).scalar_one()
    variable = conn.execute(
        select(s.variables.c.id).where(s.variables.c.code == "temperature_2m")
    ).scalar_one()
    source = conn.execute(select(s.provider_models).order_by(s.provider_models.c.id)).first()
    assert source is not None
    payload = conn.execute(
        insert(s.raw_payloads)
        .values(
            sha256="a" * 64,
            body_sha256="b" * 64,
            hash_version=1,
            source="station:sta-test",
            fetched_at=T,
            url="/",
            http_status=200,
            body_bytes=0,
            blob_path="test/normalise",
        )
        .returning(s.raw_payloads.c.id)
    ).scalar_one()
    run = dict(
        provider_model_id=source.id,
        location_id=location,
        issued_at=T - H,
        fetched_at=T,
        payload_id=payload,
    )
    run_id = conn.execute(insert(s.forecast_runs).values(run).returning(s.forecast_runs.c.id))
    return {
        "observations": dict(
            station_id=station,
            variable_id=variable,
            valid_time=T,
            value=12.5,
            payload_id=payload,
        ),
        "forecast_runs": {**run, "issued_at": T - 2 * H},
        "forecasts": dict(
            run_id=run_id.scalar_one(),
            variable_id=variable,
            valid_time=T,
            value=13.0,
            payload_id=payload,
        ),
        "qc_events": dict(
            station_id=station,
            variable_id=variable,
            window_start=T,
            window_end=T,
            flag="OUT_OF_RANGE",
            algorithm_version="qc-v1",
        ),
        "provider_incidents": dict(
            provider_id=source.provider_id,
            occurred_at=T,
            kind="http_error",
            message="HTTP 503",
        ),
        "provider_calls": dict(provider_id=source.provider_id, called_at=T),
        "payload_normalisations": dict(
            payload_id=payload,
            version_normaliseur="previsions-1",
            resultat="echec",
            nb_runs=0,
            nb_previsions=0,
            motif="PayloadError: test",
        ),
    }


@pytest.mark.parametrize("table", TABLES, ids=lambda t: t.name)
def test_role_applicatif_peut_inserer_et_lire(
    conn: Connection,
    lignes: dict[str, dict[str, Any]],
    table: Table,
) -> None:
    conn.execute(text("SET LOCAL ROLE wsb_app"))
    ident = conn.execute(
        insert(table).values(lignes[table.name]).returning(table.c.id)
    ).scalar_one()
    assert conn.execute(select(table.c.id).where(table.c.id == ident)).scalar_one() == ident


@pytest.mark.parametrize("table", TABLES, ids=lambda t: t.name)
@pytest.mark.parametrize("role", [None, "wsb_app"])
@pytest.mark.parametrize("operation", ["UPDATE", "DELETE", "TRUNCATE"])
def test_ajout_seul(
    conn: Connection,
    lignes: dict[str, dict[str, Any]],
    table: Table,
    role: str | None,
    operation: str,
) -> None:
    conn.execute(insert(table).values(lignes[table.name]))
    if role:
        conn.execute(text("SET LOCAL ROLE wsb_app"))
    colonne = {"qc_events": "flag", "provider_calls": "called_at"}.get(table.name, "payload_id")
    sql = {
        "UPDATE": f"UPDATE {table.name} SET {colonne} = {colonne}",
        "DELETE": f"DELETE FROM {table.name}",
        # CASCADE traverse les FK ; chaque table impliquée reste protégée.
        "TRUNCATE": f"TRUNCATE {table.name} CASCADE",
    }[operation]
    message = "permission denied" if role else "ajout seul"
    with pytest.raises(DBAPIError, match=message), conn.begin_nested():
        conn.execute(text(sql))


@pytest.mark.parametrize(
    "table", [s.observations, s.forecasts, s.forecast_runs], ids=lambda t: t.name
)
def test_rejeu_sans_doublon(
    conn: Connection,
    lignes: dict[str, dict[str, Any]],
    table: Table,
) -> None:
    premier = conn.execute(
        insert(table).values(lignes[table.name]).returning(table.c.id)
    ).scalar_one()
    with pytest.raises(IntegrityError), conn.begin_nested():
        conn.execute(insert(table).values(lignes[table.name]))
    assert (
        conn.execute(
            pg_insert(table)
            .values(lignes[table.name])
            .on_conflict_do_nothing()
            .returning(table.c.id)
        ).scalar_one_or_none()
        is None
    )
    assert conn.execute(select(table.c.id).where(table.c.id == premier)).scalar_one() == premier


def test_meme_run_recollecte_reste_unique(
    conn: Connection,
    lignes: dict[str, dict[str, Any]],
) -> None:
    valeurs = lignes["forecast_runs"]
    conn.execute(insert(s.forecast_runs).values(valeurs))
    with pytest.raises(IntegrityError), conn.begin_nested():
        conn.execute(insert(s.forecast_runs).values({**valeurs, "fetched_at": T + H}))


def test_snapshots_sans_heure_emission(
    conn: Connection,
    lignes: dict[str, dict[str, Any]],
) -> None:
    valeurs = {**lignes["forecast_runs"], "issued_at": None}
    run_id = conn.execute(
        insert(s.forecast_runs).values(valeurs).returning(s.forecast_runs.c.id)
    ).scalar_one()
    with pytest.raises(IntegrityError), conn.begin_nested():
        conn.execute(insert(s.forecast_runs).values(valeurs))
    conn.execute(insert(s.forecast_runs).values({**valeurs, "fetched_at": T + H}))
    ligne = conn.execute(
        insert(s.forecasts).values({**lignes["forecasts"], "run_id": run_id}).returning(s.forecasts)
    ).one()
    assert ligne.lead_time_hours is None


def test_echeance_fractionnaire_et_fenetres(
    conn: Connection,
    lignes: dict[str, dict[str, Any]],
) -> None:
    fin = T + timedelta(minutes=30)
    ligne = conn.execute(
        insert(s.forecasts)
        .values(
            {
                **lignes["forecasts"],
                "valid_time": fin,
                "window_start": fin - H,
                "window_end": fin,
            }
        )
        .returning(s.forecasts)
    ).one()
    assert ligne.lead_time_hours == 1.5
    assert ligne.valid_time == ligne.window_end == fin
    assert ligne.valid_time.utcoffset() == timedelta(0)


@pytest.mark.parametrize("table", [s.observations, s.forecasts], ids=lambda t: t.name)
@pytest.mark.parametrize(
    "changements",
    [
        {"window_start": T - H},
        {"window_end": T},
        {"window_start": T, "window_end": T},
        {"window_start": T - 2 * H, "window_end": T - H},
        {"value": float("nan")},
        {"value": float("inf")},
        {"value": -float("inf")},
        {"payload_id": -1},
        {"variable_id": -1},
    ],
)
def test_mesure_invalide(
    conn: Connection,
    lignes: dict[str, dict[str, Any]],
    table: Table,
    changements: dict[str, Any],
) -> None:
    with pytest.raises(IntegrityError), conn.begin_nested():
        conn.execute(insert(table).values({**lignes[table.name], **changements}))


@pytest.mark.parametrize(
    "changements",
    [
        {"lead_time_hours": 99.0},
        {"lead_time_hours": float("nan")},
        {"valid_time": T - 2 * H},
        {"probability": 1.1},
        {"probability": -0.1},
        {"run_id": -1},
    ],
)
def test_prevision_invalide(
    conn: Connection,
    lignes: dict[str, dict[str, Any]],
    changements: dict[str, Any],
) -> None:
    with pytest.raises(IntegrityError), conn.begin_nested():
        conn.execute(insert(s.forecasts).values({**lignes["forecasts"], **changements}))


def test_qc_sans_modification_observation(
    conn: Connection,
    lignes: dict[str, dict[str, Any]],
) -> None:
    observation = conn.execute(
        insert(s.observations).values(lignes["observations"]).returning(s.observations)
    ).one()
    assert observation.qc_flags == []
    conn.execute(
        insert(s.qc_events).values(
            {
                **lignes["qc_events"],
                "observation_id": observation.id,
            }
        )
    )
    assert conn.execute(select(s.observations)).one() == observation


def test_downgrade_refuse_donnees_normalisees(
    conn: Connection,
    lignes: dict[str, dict[str, Any]],
) -> None:
    cfg = Config(str(Path(__file__).resolve().parents[1] / "alembic.ini"))
    cfg.attributes["connection"] = conn
    with pytest.raises(DBAPIError, match="downgrade refusé"), conn.begin_nested():
        command.downgrade(cfg, "0003")
