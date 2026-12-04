"""Table dérivée `reliability_scores` : P(meilleur) par bootstrap par blocs (#198).

Recalculable depuis `pairs` : pas de trigger d'ajout seul ; `wsb_app` peut insérer, mettre à
jour et supprimer (rafraîchissement d'une fenêtre). Aucune colonne de score composite ou
normalisé (§12.2) : la seule confiance stockée est `p_meilleur`.

Revision ID: 0016
Revises: 0015
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0016"
down_revision: str | None = "0015"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

TABLE = "reliability_scores"


def upgrade() -> None:
    op.create_table(
        TABLE,
        sa.Column("algorithm_version", sa.Text(), nullable=False),
        sa.Column("variable_id", sa.SmallInteger(), nullable=False),
        sa.Column("lead_bin", sa.Text(), nullable=False),
        sa.Column("fenetre", sa.Text(), nullable=False),
        sa.Column("period_end", sa.DateTime(timezone=True), nullable=False),
        sa.Column("provider_model_id", sa.SmallInteger(), nullable=False),
        sa.Column("period_start", sa.DateTime(timezone=True), nullable=False),
        sa.Column("statut", sa.Text(), nullable=False),
        sa.Column("n", sa.Integer(), nullable=False),
        sa.Column("n_instants", sa.Integer(), nullable=False),
        sa.Column("mae", sa.Double(), nullable=True),
        sa.Column("p_meilleur", sa.Double(), nullable=True),
        sa.Column("bloc", sa.Integer(), nullable=True),
        sa.Column("replicats", sa.Integer(), nullable=False),
        sa.Column("graine", sa.Integer(), nullable=False),
        sa.CheckConstraint(
            "lead_bin IN ('0-6', '6-24', '24-48', '48-72', '72+')",
            name=op.f("ck_reliability_scores_lead_bin"),
        ),
        sa.CheckConstraint(
            "fenetre IN ('90j', 'cumul')", name=op.f("ck_reliability_scores_fenetre")
        ),
        sa.CheckConstraint(
            "statut IN ('ok', 'insufficient_data', 'source_unique')",
            name=op.f("ck_reliability_scores_statut"),
        ),
        sa.CheckConstraint("period_start <= period_end", name=op.f("ck_reliability_scores_period")),
        sa.CheckConstraint(
            "n >= 0 AND n_instants >= 0 AND replicats > 0",
            name=op.f("ck_reliability_scores_effectifs"),
        ),
        sa.CheckConstraint(
            "(mae IS NULL) = (n = 0) AND (mae IS NULL OR mae >= 0)",
            name=op.f("ck_reliability_scores_mae"),
        ),
        sa.CheckConstraint(
            "((statut = 'ok') = (p_meilleur IS NOT NULL))"
            " AND (p_meilleur IS NULL OR (p_meilleur >= 0 AND p_meilleur <= 1))",
            name=op.f("ck_reliability_scores_p_meilleur"),
        ),
        sa.CheckConstraint("bloc IS NULL OR bloc > 0", name=op.f("ck_reliability_scores_bloc")),
        sa.ForeignKeyConstraint(
            ["provider_model_id"],
            ["provider_models.id"],
            name=op.f("fk_reliability_scores_provider_model_id_provider_models"),
        ),
        sa.ForeignKeyConstraint(
            ["variable_id"],
            ["variables.id"],
            name=op.f("fk_reliability_scores_variable_id_variables"),
        ),
        sa.PrimaryKeyConstraint(
            "algorithm_version",
            "variable_id",
            "lead_bin",
            "fenetre",
            "period_end",
            "provider_model_id",
            name=op.f("pk_reliability_scores"),
        ),
    )
    op.create_index(
        op.f("ix_reliability_scores_fenetre_period_end"),
        TABLE,
        ["fenetre", "period_end"],
        unique=False,
    )
    op.execute(f"GRANT SELECT, INSERT, UPDATE, DELETE ON {TABLE} TO wsb_app")


def downgrade() -> None:
    # Table dérivée, recalculable depuis `pairs` : sa suppression ne perd aucune donnée source.
    op.drop_index(op.f("ix_reliability_scores_fenetre_period_end"), table_name=TABLE)
    op.drop_table(TABLE)
