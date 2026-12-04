"""Journal des décisions `selections`, en ajout seul (#200).

Une décision par cellule (variable, tranche d'échéance, fenêtre) et période : source retenue
(`selected`), ex æquo (`tied`) ou données insuffisantes, avec les candidats comparés, le motif et
la version d'algorithme. Trigger `ajout_seul()` (créé en 0002) : UPDATE, DELETE et TRUNCATE
refusés ; `wsb_app` n'a que SELECT et INSERT. Un recalcul ajoute une décision.
Le downgrade est refusé si le journal contient une décision.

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

TABLE = "selections"


def upgrade() -> None:
    op.create_table(
        TABLE,
        sa.Column("id", sa.BigInteger(), sa.Identity(always=True), nullable=False),
        sa.Column("variable_id", sa.SmallInteger(), nullable=False),
        sa.Column("lead_bin", sa.Text(), nullable=False),
        sa.Column("fenetre", sa.Text(), nullable=False),
        sa.Column("period_start", sa.DateTime(timezone=True), nullable=False),
        sa.Column("period_end", sa.DateTime(timezone=True), nullable=False),
        sa.Column("status", sa.Text(), nullable=False),
        sa.Column("provider_model_id", sa.SmallInteger(), nullable=True),
        sa.Column("p_meilleur", sa.Double(), nullable=True),
        sa.Column("candidats", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column("motif", sa.Text(), nullable=False),
        sa.Column("algorithm_version", sa.Text(), nullable=False),
        sa.Column("decide_le", sa.DateTime(timezone=True), nullable=False),
        sa.Column("valide_jusqu_au", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint(
            "lead_bin IN ('0-6', '6-24', '24-48', '48-72', '72+')",
            name=op.f("ck_selections_lead_bin"),
        ),
        sa.CheckConstraint(
            "fenetre IN ('30j', '90j', 'cumul')", name=op.f("ck_selections_fenetre")
        ),
        sa.CheckConstraint(
            "status IN ('selected', 'tied', 'insufficient_data')",
            name=op.f("ck_selections_status"),
        ),
        sa.CheckConstraint("period_start < period_end", name=op.f("ck_selections_period")),
        sa.CheckConstraint(
            "decide_le >= period_end AND valide_jusqu_au > decide_le",
            name=op.f("ck_selections_validite"),
        ),
        sa.CheckConstraint(
            "(status = 'selected') = (provider_model_id IS NOT NULL)"
            " AND (provider_model_id IS NULL) = (p_meilleur IS NULL)"
            " AND (p_meilleur IS NULL OR p_meilleur BETWEEN 0 AND 1)",
            name=op.f("ck_selections_retenue"),
        ),
        sa.CheckConstraint(
            "CASE WHEN jsonb_typeof(candidats) <> 'array' THEN false"
            " WHEN status = 'selected' THEN candidats @> jsonb_build_array("
            "jsonb_build_object('provider_model_id', provider_model_id))"
            " WHEN status = 'tied' THEN jsonb_array_length(candidats) >= 2"
            " ELSE true END",
            name=op.f("ck_selections_candidats"),
        ),
        sa.CheckConstraint("motif <> ''", name=op.f("ck_selections_motif")),
        sa.CheckConstraint("algorithm_version <> ''", name=op.f("ck_selections_algorithm_version")),
        sa.ForeignKeyConstraint(
            ["variable_id"], ["variables.id"], name=op.f("fk_selections_variable_id_variables")
        ),
        sa.ForeignKeyConstraint(
            ["provider_model_id"],
            ["provider_models.id"],
            name=op.f("fk_selections_provider_model_id_provider_models"),
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_selections")),
    )
    op.create_index(
        op.f("ix_selections_variable_id_lead_bin_fenetre_decide_le"),
        TABLE,
        ["variable_id", "lead_bin", "fenetre", "decide_le"],
        unique=False,
    )
    op.execute(
        f"CREATE TRIGGER {TABLE}_ajout_seul BEFORE UPDATE OR DELETE ON {TABLE} "
        "FOR EACH ROW EXECUTE FUNCTION ajout_seul()"
    )
    op.execute(
        f"CREATE TRIGGER {TABLE}_sans_truncate BEFORE TRUNCATE ON {TABLE} "
        "FOR EACH STATEMENT EXECUTE FUNCTION ajout_seul()"
    )
    op.execute(f"REVOKE ALL ON {TABLE} FROM PUBLIC, wsb_app")
    op.execute(f"GRANT SELECT, INSERT ON {TABLE} TO wsb_app")


def downgrade() -> None:
    # Verrou avant le contrôle : aucune décision ne peut être ajoutée entre lui et le DROP.
    op.execute(f"LOCK TABLE {TABLE} IN ACCESS EXCLUSIVE MODE")
    op.execute(
        f"DO $$ BEGIN IF EXISTS (SELECT FROM {TABLE}) THEN "
        f"RAISE EXCEPTION '{TABLE} non vide : downgrade refusé'; END IF; END $$"
    )
    op.drop_table(TABLE)
