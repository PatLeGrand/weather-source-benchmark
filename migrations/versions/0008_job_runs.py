"""Statut des jobs planifiés, lu par le monitoring (#65).

Revision ID: 0008
Revises: 0007
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0008"
down_revision: str | None = "0007"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "job_runs",
        sa.Column("id", sa.BigInteger(), sa.Identity(always=True), nullable=False),
        sa.Column("job", sa.Text(), nullable=False),
        sa.Column("started_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("finished_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("status", sa.Text(), nullable=False),
        sa.Column("detail", sa.Text(), nullable=True),
        sa.CheckConstraint(
            "status IN ('en_cours', 'succes', 'echec', 'saute')",
            name=op.f("ck_job_runs_status"),
        ),
        sa.CheckConstraint(
            "(status = 'en_cours') = (finished_at IS NULL) "
            "AND (finished_at IS NULL OR finished_at >= started_at)",
            name=op.f("ck_job_runs_fin"),
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_job_runs")),
    )
    op.create_index(op.f("ix_job_runs_job_started_at"), "job_runs", ["job", "started_at"])
    # Pas de DELETE pour le service : l'historique des exécutions est conservé.
    op.execute("GRANT SELECT, INSERT, UPDATE ON job_runs TO wsb_app")


def downgrade() -> None:
    op.drop_index(op.f("ix_job_runs_job_started_at"), table_name="job_runs")
    op.drop_table("job_runs")
