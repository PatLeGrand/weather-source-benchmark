"""Observations des stations officielles voisines (#169).

- `external_stations` et `station_neighbours` : référentiel (seed), lu par `wsb_app` ;
- `observations_external` : mêmes champs que `observations`, rattachés à une station externe,
  en ajout seul comme `observations` (trigger `ajout_seul`, INSERT et SELECT pour `wsb_app`).

Les valeurs viennent de payloads archivés dans `raw_payloads` (source `eccc/climat-horaire`),
jamais directement du réseau. Le downgrade est refusé si des observations externes existent.

Revision ID: 0016
Revises: 0015
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0016"
down_revision: str | None = "0015"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

APP_ROLE = "wsb_app"
TABLE = "observations_external"
REFERENTIEL = ("external_stations", "station_neighbours")


def upgrade() -> None:
    op.create_table(
        "external_stations",
        sa.Column("id", sa.SmallInteger(), sa.Identity(always=True), nullable=False),
        sa.Column("code", sa.Text(), nullable=False),
        sa.Column("name", sa.Text(), nullable=False),
        sa.Column("network", sa.Text(), nullable=False),
        sa.Column("network_station_id", sa.Text(), nullable=False),
        sa.Column("lat", sa.Double(), nullable=False),
        sa.Column("lon", sa.Double(), nullable=False),
        sa.Column("elevation_m", sa.Double(), nullable=False),
        sa.Column("active", sa.Boolean(), server_default=sa.text("true"), nullable=False),
        sa.CheckConstraint("network IN ('eccc')", name=op.f("ck_external_stations_network")),
        sa.CheckConstraint("lat BETWEEN -90 AND 90", name=op.f("ck_external_stations_lat")),
        sa.CheckConstraint("lon BETWEEN -180 AND 180", name=op.f("ck_external_stations_lon")),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_external_stations")),
        sa.UniqueConstraint("code", name=op.f("uq_external_stations_code")),
        sa.UniqueConstraint(
            "network",
            "network_station_id",
            name=op.f("uq_external_stations_network_network_station_id"),
        ),
    )
    op.create_table(
        "station_neighbours",
        sa.Column("id", sa.SmallInteger(), sa.Identity(always=True), nullable=False),
        sa.Column("station_id", sa.SmallInteger(), nullable=False),
        sa.Column("external_station_id", sa.SmallInteger(), nullable=False),
        sa.Column("distance_km", sa.Double(), nullable=False),
        sa.Column("active", sa.Boolean(), server_default=sa.text("true"), nullable=False),
        sa.CheckConstraint("distance_km > 0", name=op.f("ck_station_neighbours_distance_km")),
        sa.ForeignKeyConstraint(
            ["external_station_id"],
            ["external_stations.id"],
            name=op.f("fk_station_neighbours_external_station_id_external_stations"),
        ),
        sa.ForeignKeyConstraint(
            ["station_id"], ["stations.id"], name=op.f("fk_station_neighbours_station_id_stations")
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_station_neighbours")),
        sa.UniqueConstraint(
            "station_id",
            "external_station_id",
            name=op.f("uq_station_neighbours_station_id_external_station_id"),
        ),
    )
    op.create_table(
        TABLE,
        sa.Column("id", sa.BigInteger(), sa.Identity(always=True), nullable=False),
        sa.Column("external_station_id", sa.SmallInteger(), nullable=False),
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
            name=op.f("ck_observations_external_value_finite"),
        ),
        sa.CheckConstraint(
            "(window_start IS NULL AND window_end IS NULL) OR "
            "(window_start IS NOT NULL AND window_end IS NOT NULL "
            "AND window_start < window_end AND window_end = valid_time)",
            name=op.f("ck_observations_external_window"),
        ),
        sa.ForeignKeyConstraint(
            ["external_station_id"],
            ["external_stations.id"],
            name=op.f("fk_observations_external_external_station_id_external_stations"),
        ),
        sa.ForeignKeyConstraint(
            ["payload_id"],
            ["raw_payloads.id"],
            name=op.f("fk_observations_external_payload_id_raw_payloads"),
        ),
        sa.ForeignKeyConstraint(
            ["variable_id"],
            ["variables.id"],
            name=op.f("fk_observations_external_variable_id_variables"),
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_observations_external")),
        sa.UniqueConstraint(
            "external_station_id",
            "variable_id",
            "valid_time",
            name=op.f("uq_observations_external_external_station_id_variable_id_valid_time"),
        ),
    )
    op.create_index(op.f("ix_observations_external_valid_time"), TABLE, ["valid_time"])
    op.execute(
        f"CREATE TRIGGER {TABLE}_ajout_seul BEFORE UPDATE OR DELETE ON {TABLE} "
        "FOR EACH ROW EXECUTE FUNCTION ajout_seul()"
    )
    op.execute(
        f"CREATE TRIGGER {TABLE}_sans_truncate BEFORE TRUNCATE ON {TABLE} "
        "FOR EACH STATEMENT EXECUTE FUNCTION ajout_seul()"
    )
    op.execute(f"REVOKE ALL ON {TABLE}, {', '.join(REFERENTIEL)} FROM PUBLIC")
    op.execute(f"GRANT SELECT, INSERT ON {TABLE} TO {APP_ROLE}")
    op.execute(f"GRANT SELECT ON {', '.join(REFERENTIEL)} TO {APP_ROLE}")


def downgrade() -> None:
    # Jamais de perte silencieuse d'observations : on refuse si la table contient quelque chose.
    op.execute(
        f"""
        DO $$ BEGIN
            IF EXISTS (SELECT FROM {TABLE}) THEN
                RAISE EXCEPTION '{TABLE} non vide : downgrade refusé';
            END IF;
        END $$
        """
    )
    op.drop_table(TABLE)  # emporte ses triggers, son index et ses droits
    op.drop_table("station_neighbours")
    op.drop_table("external_stations")
