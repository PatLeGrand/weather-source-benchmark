"""Plancher d'incertitude par station et variable, en ajout seul (#168).

Une version par changement, valable à partir de `valid_from` (UTC). Trigger `ajout_seul()`
(créé en 0002) : UPDATE, DELETE et TRUNCATE refusés ; `wsb_app` n'a que SELECT et INSERT.
Le downgrade est refusé si la table contient une version (historique des verdicts).

Revision ID: 0014
Revises: 0013
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0014"
down_revision: str | None = "0013"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

TABLE = "uncertainty_floors"


def upgrade() -> None:
    op.create_table(
        TABLE,
        sa.Column("id", sa.BigInteger(), sa.Identity(always=True), nullable=False),
        sa.Column("station_id", sa.SmallInteger(), nullable=False),
        sa.Column("variable_id", sa.SmallInteger(), nullable=False),
        sa.Column("valid_from", sa.DateTime(timezone=True), nullable=False),
        sa.Column("floor", sa.Double(), nullable=False),
        sa.Column("sensor_component", sa.Double(), nullable=False),
        sa.Column("sensor_source", sa.Text(), nullable=False),
        sa.Column("representativeness", sa.Double(), nullable=False),
        sa.Column("justification", sa.Text(), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.CheckConstraint(
            "sensor_component >= 0 AND representativeness >= 0 AND floor >= 0"
            " AND sensor_component < 'Infinity'::float8"
            " AND representativeness < 'Infinity'::float8"
            " AND floor < 'Infinity'::float8",
            name=op.f("ck_uncertainty_floors_components"),
        ),
        sa.CheckConstraint(
            "abs(floor - sqrt(sensor_component ^ 2 + representativeness ^ 2))"
            " <= 1e-9 * (1 + floor)",
            name=op.f("ck_uncertainty_floors_floor"),
        ),
        sa.CheckConstraint(
            "sensor_source IN ('constructeur', 'defaut')",
            name=op.f("ck_uncertainty_floors_sensor_source"),
        ),
        sa.CheckConstraint("justification <> ''", name=op.f("ck_uncertainty_floors_justification")),
        sa.ForeignKeyConstraint(
            ["station_id"], ["stations.id"], name=op.f("fk_uncertainty_floors_station_id_stations")
        ),
        sa.ForeignKeyConstraint(
            ["variable_id"],
            ["variables.id"],
            name=op.f("fk_uncertainty_floors_variable_id_variables"),
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_uncertainty_floors")),
        sa.UniqueConstraint(
            "station_id",
            "variable_id",
            "valid_from",
            name=op.f("uq_uncertainty_floors_station_id_variable_id_valid_from"),
        ),
    )
    op.execute(
        f"CREATE TRIGGER {TABLE}_ajout_seul BEFORE UPDATE OR DELETE ON {TABLE} "
        "FOR EACH ROW EXECUTE FUNCTION ajout_seul()"
    )
    op.execute(
        f"CREATE TRIGGER {TABLE}_sans_truncate BEFORE TRUNCATE ON {TABLE} "
        "FOR EACH STATEMENT EXECUTE FUNCTION ajout_seul()"
    )
    op.execute(f"GRANT SELECT, INSERT ON {TABLE} TO wsb_app")


def downgrade() -> None:
    # Verrou avant le contrôle : aucune version ne peut être ajoutée entre lui et le DROP.
    op.execute(f"LOCK TABLE {TABLE} IN ACCESS EXCLUSIVE MODE")
    op.execute(
        f"DO $$ BEGIN IF EXISTS (SELECT FROM {TABLE}) THEN "
        f"RAISE EXCEPTION '{TABLE} non vide : downgrade refusé'; END IF; END $$"
    )
    op.drop_table(TABLE)
