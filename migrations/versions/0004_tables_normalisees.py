"""Tables normalisées et journaux en ajout seul (#40).

Revision ID: 0004
Revises: 0003
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0004"
down_revision: str | None = "0003"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

TABLES = ("observations", "forecast_runs", "forecasts", "qc_events", "provider_incidents")


def upgrade() -> None:
    op.create_table(
        "forecast_runs",
        sa.Column("id", sa.BigInteger(), sa.Identity(always=True), nullable=False),
        sa.Column("provider_model_id", sa.SmallInteger(), nullable=False),
        sa.Column("location_id", sa.SmallInteger(), nullable=False),
        sa.Column("issued_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("fetched_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("payload_id", sa.BigInteger(), nullable=False),
        sa.CheckConstraint("issued_at <= fetched_at", name=op.f("ck_forecast_runs_issued_at")),
        sa.ForeignKeyConstraint(
            ["location_id"], ["locations.id"], name=op.f("fk_forecast_runs_location_id_locations")
        ),
        sa.ForeignKeyConstraint(
            ["payload_id"],
            ["raw_payloads.id"],
            name=op.f("fk_forecast_runs_payload_id_raw_payloads"),
        ),
        sa.ForeignKeyConstraint(
            ["provider_model_id"],
            ["provider_models.id"],
            name=op.f("fk_forecast_runs_provider_model_id_provider_models"),
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_forecast_runs")),
    )
    op.create_index(
        "uq_forecast_runs_known_run",
        "forecast_runs",
        ["provider_model_id", "location_id", "issued_at"],
        unique=True,
        postgresql_where=sa.text("issued_at IS NOT NULL"),
    )
    op.create_index(
        "uq_forecast_runs_snapshot",
        "forecast_runs",
        ["provider_model_id", "location_id", "fetched_at"],
        unique=True,
        postgresql_where=sa.text("issued_at IS NULL"),
    )
    op.create_table(
        "provider_incidents",
        sa.Column("id", sa.BigInteger(), sa.Identity(always=True), nullable=False),
        sa.Column("provider_id", sa.SmallInteger(), nullable=False),
        sa.Column("location_id", sa.SmallInteger(), nullable=True),
        sa.Column("payload_id", sa.BigInteger(), nullable=True),
        sa.Column("occurred_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("kind", sa.Text(), nullable=False),
        sa.Column("message", sa.Text(), nullable=False),
        sa.Column(
            "details",
            postgresql.JSONB(astext_type=sa.Text()),
            server_default=sa.text("'{}'::jsonb"),
            nullable=False,
        ),
        sa.ForeignKeyConstraint(
            ["location_id"],
            ["locations.id"],
            name=op.f("fk_provider_incidents_location_id_locations"),
        ),
        sa.ForeignKeyConstraint(
            ["payload_id"],
            ["raw_payloads.id"],
            name=op.f("fk_provider_incidents_payload_id_raw_payloads"),
        ),
        sa.ForeignKeyConstraint(
            ["provider_id"],
            ["providers.id"],
            name=op.f("fk_provider_incidents_provider_id_providers"),
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_provider_incidents")),
    )
    op.create_index(
        op.f("ix_provider_incidents_provider_id_occurred_at"),
        "provider_incidents",
        ["provider_id", "occurred_at"],
        unique=False,
    )
    op.create_table(
        "forecasts",
        sa.Column("id", sa.BigInteger(), sa.Identity(always=True), nullable=False),
        sa.Column("run_id", sa.BigInteger(), nullable=False),
        sa.Column("variable_id", sa.SmallInteger(), nullable=False),
        sa.Column("valid_time", sa.DateTime(timezone=True), nullable=False),
        sa.Column("value", sa.Double(), nullable=False),
        sa.Column("window_start", sa.DateTime(timezone=True), nullable=True),
        sa.Column("window_end", sa.DateTime(timezone=True), nullable=True),
        sa.Column("lead_time_hours", sa.Double(), nullable=True),
        sa.Column("probability", sa.Double(), nullable=True),
        sa.Column("payload_id", sa.BigInteger(), nullable=False),
        sa.CheckConstraint(
            "lead_time_hours >= 0 AND lead_time_hours < 'Infinity'::float8",
            name=op.f("ck_forecasts_lead_time_hours"),
        ),
        sa.CheckConstraint(
            "value > '-Infinity'::float8 AND value < 'Infinity'::float8",
            name=op.f("ck_forecasts_value_finite"),
        ),
        sa.CheckConstraint(
            "(window_start IS NULL AND window_end IS NULL) OR "
            "(window_start IS NOT NULL AND window_end IS NOT NULL "
            "AND window_start < window_end AND window_end = valid_time)",
            name=op.f("ck_forecasts_window"),
        ),
        sa.CheckConstraint("probability BETWEEN 0 AND 1", name=op.f("ck_forecasts_probability")),
        sa.ForeignKeyConstraint(
            ["payload_id"], ["raw_payloads.id"], name=op.f("fk_forecasts_payload_id_raw_payloads")
        ),
        sa.ForeignKeyConstraint(
            ["run_id"], ["forecast_runs.id"], name=op.f("fk_forecasts_run_id_forecast_runs")
        ),
        sa.ForeignKeyConstraint(
            ["variable_id"], ["variables.id"], name=op.f("fk_forecasts_variable_id_variables")
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_forecasts")),
        sa.UniqueConstraint(
            "run_id",
            "valid_time",
            "variable_id",
            name=op.f("uq_forecasts_run_id_valid_time_variable_id"),
        ),
    )
    op.create_index(op.f("ix_forecasts_valid_time"), "forecasts", ["valid_time"], unique=False)
    op.create_table(
        "observations",
        sa.Column("id", sa.BigInteger(), sa.Identity(always=True), nullable=False),
        sa.Column("station_id", sa.SmallInteger(), nullable=False),
        sa.Column("variable_id", sa.SmallInteger(), nullable=False),
        sa.Column("valid_time", sa.DateTime(timezone=True), nullable=False),
        sa.Column("value", sa.Double(), nullable=False),
        sa.Column("window_start", sa.DateTime(timezone=True), nullable=True),
        sa.Column("window_end", sa.DateTime(timezone=True), nullable=True),
        sa.Column(
            "qc_flags",
            postgresql.ARRAY(sa.Text()),
            server_default=sa.text("'{}'::text[]"),
            nullable=False,
        ),
        sa.Column("payload_id", sa.BigInteger(), nullable=False),
        sa.CheckConstraint(
            "value > '-Infinity'::float8 AND value < 'Infinity'::float8",
            name=op.f("ck_observations_value_finite"),
        ),
        sa.CheckConstraint(
            "(window_start IS NULL AND window_end IS NULL) OR "
            "(window_start IS NOT NULL AND window_end IS NOT NULL "
            "AND window_start < window_end AND window_end = valid_time)",
            name=op.f("ck_observations_window"),
        ),
        sa.ForeignKeyConstraint(
            ["payload_id"],
            ["raw_payloads.id"],
            name=op.f("fk_observations_payload_id_raw_payloads"),
        ),
        sa.ForeignKeyConstraint(
            ["station_id"], ["stations.id"], name=op.f("fk_observations_station_id_stations")
        ),
        sa.ForeignKeyConstraint(
            ["variable_id"], ["variables.id"], name=op.f("fk_observations_variable_id_variables")
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_observations")),
        sa.UniqueConstraint(
            "station_id",
            "variable_id",
            "valid_time",
            name=op.f("uq_observations_station_id_variable_id_valid_time"),
        ),
    )
    op.create_index(
        op.f("ix_observations_valid_time"), "observations", ["valid_time"], unique=False
    )
    op.create_table(
        "qc_events",
        sa.Column("id", sa.BigInteger(), sa.Identity(always=True), nullable=False),
        sa.Column("station_id", sa.SmallInteger(), nullable=False),
        sa.Column("variable_id", sa.SmallInteger(), nullable=False),
        sa.Column("observation_id", sa.BigInteger(), nullable=True),
        sa.Column("window_start", sa.DateTime(timezone=True), nullable=False),
        sa.Column("window_end", sa.DateTime(timezone=True), nullable=False),
        sa.Column("flag", sa.Text(), nullable=False),
        sa.Column(
            "details",
            postgresql.JSONB(astext_type=sa.Text()),
            server_default=sa.text("'{}'::jsonb"),
            nullable=False,
        ),
        sa.Column("algorithm_version", sa.Text(), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.CheckConstraint("window_start <= window_end", name=op.f("ck_qc_events_window")),
        sa.ForeignKeyConstraint(
            ["observation_id"],
            ["observations.id"],
            name=op.f("fk_qc_events_observation_id_observations"),
        ),
        sa.ForeignKeyConstraint(
            ["station_id"], ["stations.id"], name=op.f("fk_qc_events_station_id_stations")
        ),
        sa.ForeignKeyConstraint(
            ["variable_id"], ["variables.id"], name=op.f("fk_qc_events_variable_id_variables")
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_qc_events")),
    )
    op.create_index(
        op.f("ix_qc_events_station_id_variable_id_window_start"),
        "qc_events",
        ["station_id", "variable_id", "window_start"],
        unique=False,
    )
    for table in TABLES:
        op.execute(
            f"CREATE TRIGGER {table}_ajout_seul BEFORE UPDATE OR DELETE ON {table} "
            "FOR EACH ROW EXECUTE FUNCTION ajout_seul()"
        )
        op.execute(
            f"CREATE TRIGGER {table}_sans_truncate BEFORE TRUNCATE ON {table} "
            "FOR EACH STATEMENT EXECUTE FUNCTION ajout_seul()"
        )
        op.execute(f"GRANT SELECT, INSERT ON {table} TO wsb_app")

    # L'échéance ne peut pas diverger de l'heure du run, même avec un INSERT SQL direct.
    # Fonction invoker : aucune élévation de privilèges.
    op.execute(
        """
        CREATE FUNCTION calculer_echeance() RETURNS trigger LANGUAGE plpgsql AS $$
        DECLARE echeance double precision;
        BEGIN
            SELECT EXTRACT(EPOCH FROM (NEW.valid_time - issued_at)) / 3600.0
                INTO echeance FROM forecast_runs WHERE id = NEW.run_id;
            IF NEW.lead_time_hours IS NOT NULL
                AND NEW.lead_time_hours IS DISTINCT FROM echeance THEN
                RAISE EXCEPTION 'lead_time_hours incohérent avec issued_at'
                    USING ERRCODE = 'check_violation';
            END IF;
            NEW.lead_time_hours := echeance;
            RETURN NEW;
        END $$
        """
    )
    op.execute(
        "CREATE TRIGGER forecasts_echeance BEFORE INSERT ON forecasts "
        "FOR EACH ROW EXECUTE FUNCTION calculer_echeance()"
    )


def downgrade() -> None:
    # Refus avant tout DROP, même pour les journaux : aucune perte silencieuse.
    for table in TABLES:
        op.execute(
            f"DO $$ BEGIN IF EXISTS (SELECT FROM {table}) THEN "
            f"RAISE EXCEPTION '{table} non vide : downgrade refusé'; END IF; END $$"
        )
    op.drop_index(op.f("ix_qc_events_station_id_variable_id_window_start"), table_name="qc_events")
    op.drop_table("qc_events")
    op.drop_index(op.f("ix_observations_valid_time"), table_name="observations")
    op.drop_table("observations")
    op.drop_index(op.f("ix_forecasts_valid_time"), table_name="forecasts")
    op.drop_table("forecasts")
    op.drop_index(
        op.f("ix_provider_incidents_provider_id_occurred_at"), table_name="provider_incidents"
    )
    op.drop_table("provider_incidents")
    op.drop_index(
        "uq_forecast_runs_snapshot",
        table_name="forecast_runs",
        postgresql_where=sa.text("issued_at IS NULL"),
    )
    op.drop_index(
        "uq_forecast_runs_known_run",
        table_name="forecast_runs",
        postgresql_where=sa.text("issued_at IS NOT NULL"),
    )
    op.drop_table("forecast_runs")
    op.execute("DROP FUNCTION calculer_echeance()")
