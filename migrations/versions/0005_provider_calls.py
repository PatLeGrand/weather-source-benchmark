"""Journal des appels fournisseurs, compteur de quota en ajout seul (#54).

Revision ID: 0005
Revises: 0004
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0005"
down_revision: str | None = "0004"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "provider_calls",
        sa.Column("id", sa.BigInteger(), sa.Identity(always=True), nullable=False),
        sa.Column("provider_id", sa.SmallInteger(), nullable=False),
        sa.Column("called_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(
            ["provider_id"],
            ["providers.id"],
            name=op.f("fk_provider_calls_provider_id_providers"),
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_provider_calls")),
    )
    op.create_index(
        op.f("ix_provider_calls_provider_id_called_at"),
        "provider_calls",
        ["provider_id", "called_at"],
    )
    op.execute(
        "CREATE TRIGGER provider_calls_ajout_seul BEFORE UPDATE OR DELETE ON provider_calls "
        "FOR EACH ROW EXECUTE FUNCTION ajout_seul()"
    )
    op.execute(
        "CREATE TRIGGER provider_calls_sans_truncate BEFORE TRUNCATE ON provider_calls "
        "FOR EACH STATEMENT EXECUTE FUNCTION ajout_seul()"
    )
    op.execute("GRANT SELECT, INSERT ON provider_calls TO wsb_app")


def downgrade() -> None:
    op.execute(
        "DO $$ BEGIN IF EXISTS (SELECT FROM provider_calls) THEN "
        "RAISE EXCEPTION 'provider_calls non vide : downgrade refusé'; END IF; END $$"
    )
    op.drop_index(op.f("ix_provider_calls_provider_id_called_at"), table_name="provider_calls")
    op.drop_table("provider_calls")
