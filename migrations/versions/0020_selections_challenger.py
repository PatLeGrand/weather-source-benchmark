"""Hystérésis des sélections (#201) : colonne `challenger_id` du journal `selections`.

Quand l'hystérésis maintient la source précédente alors que la règle (#199) en a retenu une
autre sur la période, la décision journalisée garde la source maintenue et nomme le challenger.
La bascule n'a lieu que si le même challenger revient à la période suivante.

Ajout de colonne nullable : aucune ligne existante n'est réécrite, la table reste en ajout seul.
Le downgrade est refusé si une décision porte un challenger.

Revision ID: 0020
Revises: 0019
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0020"
down_revision: str | None = "0019"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

TABLE = "selections"


def upgrade() -> None:
    op.add_column(TABLE, sa.Column("challenger_id", sa.SmallInteger(), nullable=True))
    op.create_foreign_key(
        op.f("fk_selections_challenger_id_provider_models"),
        TABLE,
        "provider_models",
        ["challenger_id"],
        ["id"],
    )
    # Challenger seulement sur une source maintenue, distinct d'elle et parmi les candidats.
    op.create_check_constraint(
        op.f("ck_selections_challenger"),
        TABLE,
        "challenger_id IS NULL OR (status = 'selected'"
        " AND challenger_id <> provider_model_id"
        " AND candidats @> jsonb_build_array("
        "jsonb_build_object('provider_model_id', challenger_id)))",
    )


def downgrade() -> None:
    op.execute(f"LOCK TABLE {TABLE} IN ACCESS EXCLUSIVE MODE")
    op.execute(
        f"DO $$ BEGIN IF EXISTS (SELECT FROM {TABLE} WHERE challenger_id IS NOT NULL) THEN "
        f"RAISE EXCEPTION '{TABLE} : challenger journalisé, downgrade refusé'; END IF; END $$"
    )
    op.drop_constraint(op.f("ck_selections_challenger"), TABLE, type_="check")
    op.drop_constraint(
        op.f("fk_selections_challenger_id_provider_models"), TABLE, type_="foreignkey"
    )
    op.drop_column(TABLE, "challenger_id")
