"""Alertes de monitoring (#67) : épisodes ouverts puis soldés, jamais supprimés.

Revision ID: 0009
Revises: 0008
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0009"
down_revision: str | None = "0008"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "alerts",
        sa.Column("id", sa.BigInteger(), sa.Identity(always=True), nullable=False),
        sa.Column("cle", sa.Text(), nullable=False),
        sa.Column("message", sa.Text(), nullable=False),
        sa.Column("opened_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("resolved_at", sa.DateTime(timezone=True), nullable=True),
        sa.CheckConstraint(
            "resolved_at IS NULL OR resolved_at >= opened_at", name=op.f("ck_alerts_fin")
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_alerts")),
    )
    op.create_index(
        "ux_alerts_cle_ouverte",
        "alerts",
        ["cle"],
        unique=True,
        postgresql_where=sa.text("resolved_at IS NULL"),
    )
    # Pas de DELETE pour le service : l'historique des alertes est conservé.
    op.execute("GRANT SELECT, INSERT, UPDATE ON alerts TO wsb_app")


def downgrade() -> None:
    op.drop_index("ux_alerts_cle_ouverte", table_name="alerts")
    op.drop_table("alerts")
