"""Normales climatologiques mensuelles 1991-2020.

Revision ID: 0010
Revises: 0009
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0010"
down_revision: str | None = "0009"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "climate_normals",
        sa.Column(
            "location_id", sa.SmallInteger(), sa.ForeignKey("locations.id"), primary_key=True
        ),
        sa.Column(
            "variable_id", sa.SmallInteger(), sa.ForeignKey("variables.id"), primary_key=True
        ),
        sa.Column("month", sa.SmallInteger(), primary_key=True),
        sa.Column("value", sa.Double(), nullable=False),
        sa.Column("climate_id", sa.Text(), nullable=False),
        sa.Column("station_name", sa.Text(), nullable=False),
        sa.Column("payload_id", sa.BigInteger(), sa.ForeignKey("raw_payloads.id"), nullable=False),
        sa.Column(
            "selection_payload_id",
            sa.BigInteger(),
            sa.ForeignKey("raw_payloads.id"),
            nullable=False,
        ),
        sa.CheckConstraint("month BETWEEN 1 AND 12", name=op.f("ck_climate_normals_month")),
        sa.CheckConstraint(
            "value > '-Infinity'::float8 AND value < 'Infinity'::float8",
            name=op.f("ck_climate_normals_value_finite"),
        ),
    )
    op.execute("GRANT SELECT, INSERT ON climate_normals TO wsb_app")


def downgrade() -> None:
    op.drop_table("climate_normals")
