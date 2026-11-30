"""Table dérivée `pairs` : appariement observations ↔ prévisions (#60).

Recalculable depuis les tables en ajout seul : pas de trigger d'ajout seul ; `wsb_app` peut
mettre à jour (`qc_ok` suit le QC). Le downgrade la supprime, elle se reconstruit.

Revision ID: 0006
Revises: 0005
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0006"
down_revision: str | None = "0005"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "pairs",
        sa.Column("algorithm_version", sa.Text(), nullable=False),
        sa.Column("forecast_id", sa.BigInteger(), nullable=False),
        sa.Column("observation_id", sa.BigInteger(), nullable=False),
        sa.Column("variable_id", sa.SmallInteger(), nullable=False),
        sa.Column("valid_time", sa.DateTime(timezone=True), nullable=False),
        sa.Column("lead_time_hours", sa.Double(), nullable=True),
        sa.Column("lead_bin", sa.Text(), nullable=True),
        sa.Column("error", sa.Double(), nullable=False),
        sa.Column("qc_ok", sa.Boolean(), nullable=False),
        sa.CheckConstraint(
            "lead_bin IN ('0-6', '6-24', '24-48', '48-72', '72+')", name=op.f("ck_pairs_lead_bin")
        ),
        sa.CheckConstraint(
            "(lead_time_hours IS NULL) = (lead_bin IS NULL)", name=op.f("ck_pairs_lead")
        ),
        sa.ForeignKeyConstraint(
            ["forecast_id"], ["forecasts.id"], name=op.f("fk_pairs_forecast_id_forecasts")
        ),
        sa.ForeignKeyConstraint(
            ["observation_id"],
            ["observations.id"],
            name=op.f("fk_pairs_observation_id_observations"),
        ),
        sa.ForeignKeyConstraint(
            ["variable_id"], ["variables.id"], name=op.f("fk_pairs_variable_id_variables")
        ),
        sa.PrimaryKeyConstraint(
            "algorithm_version", "forecast_id", "observation_id", name=op.f("pk_pairs")
        ),
    )
    op.create_index(
        op.f("ix_pairs_variable_id_valid_time"),
        "pairs",
        ["variable_id", "valid_time"],
        unique=False,
    )
    op.execute("GRANT SELECT, INSERT, UPDATE ON pairs TO wsb_app")


def downgrade() -> None:
    op.drop_index(op.f("ix_pairs_variable_id_valid_time"), table_name="pairs")
    op.drop_table("pairs")
