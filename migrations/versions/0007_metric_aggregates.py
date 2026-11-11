"""Table dérivée `metric_aggregates` : agrégats de métriques continues et circulaires (#61).

Recalculable depuis `pairs` : pas de trigger d'ajout seul ; `wsb_app` peut insérer et mettre
à jour (rafraîchissement des agrégats d'une période). Colonnes `ci_low` et `ci_high` prévues
pour la Phase 2 (NULL au MVP : aucune conclusion de classement).

Revision ID: 0007
Revises: 0006
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0007"
down_revision: str | None = "0006"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "metric_aggregates",
        sa.Column("algorithm_version", sa.Text(), nullable=False),
        sa.Column("provider_model_id", sa.SmallInteger(), nullable=False),
        sa.Column("variable_id", sa.SmallInteger(), nullable=False),
        sa.Column("lead_bin", sa.Text(), nullable=False),
        sa.Column("period_start", sa.DateTime(timezone=True), nullable=False),
        sa.Column("period_end", sa.DateTime(timezone=True), nullable=False),
        sa.Column("n", sa.Integer(), nullable=False),
        sa.Column("me", sa.Double(), nullable=False),
        sa.Column("mae", sa.Double(), nullable=False),
        sa.Column("rmse", sa.Double(), nullable=False),
        sa.Column("sigma", sa.Double(), nullable=False),
        sa.Column("mae_debiaisee", sa.Double(), nullable=False),
        sa.Column("ci_low", sa.Double(), nullable=True),
        sa.Column("ci_high", sa.Double(), nullable=True),
        sa.CheckConstraint(
            "lead_bin IN ('0-6', '6-24', '24-48', '48-72', '72+')",
            name=op.f("ck_metric_aggregates_lead_bin"),
        ),
        sa.CheckConstraint("period_start <= period_end", name=op.f("ck_metric_aggregates_period")),
        sa.CheckConstraint("n > 0", name=op.f("ck_metric_aggregates_n")),
        sa.CheckConstraint(
            "mae >= 0 AND rmse >= 0 AND sigma >= 0 AND mae_debiaisee >= 0",
            name=op.f("ck_metric_aggregates_non_negative"),
        ),
        sa.CheckConstraint(
            "(ci_low IS NULL) = (ci_high IS NULL) AND (ci_low IS NULL OR ci_low <= ci_high)",
            name=op.f("ck_metric_aggregates_ci"),
        ),
        sa.ForeignKeyConstraint(
            ["provider_model_id"],
            ["provider_models.id"],
            name=op.f("fk_metric_aggregates_provider_model_id_provider_models"),
        ),
        sa.ForeignKeyConstraint(
            ["variable_id"],
            ["variables.id"],
            name=op.f("fk_metric_aggregates_variable_id_variables"),
        ),
        sa.PrimaryKeyConstraint(
            "algorithm_version",
            "provider_model_id",
            "variable_id",
            "lead_bin",
            "period_start",
            "period_end",
            name=op.f("pk_metric_aggregates"),
        ),
    )
    op.create_index(
        op.f("ix_metric_aggregates_variable_id_period_start_period_end"),
        "metric_aggregates",
        ["variable_id", "period_start", "period_end"],
        unique=False,
    )
    op.execute("GRANT SELECT, INSERT, UPDATE, DELETE ON metric_aggregates TO wsb_app")


def downgrade() -> None:
    op.drop_index(
        op.f("ix_metric_aggregates_variable_id_period_start_period_end"),
        table_name="metric_aggregates",
    )
    op.drop_table("metric_aggregates")
