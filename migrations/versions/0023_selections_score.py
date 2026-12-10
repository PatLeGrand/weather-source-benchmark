"""Score des décisions du journal `selections` (#257) : colonnes `score` et `seuil`.

Le journal ne portait que des décisions au MAE (plus petit = meilleur). La sélection de la pluie
(#220) départage les sources par l'ETS au seuil de pluie (plus grand = meilleur) : `score` dit
lequel (`mae` ou `ets`), `seuil` porte le seuil en mm de l'ETS, et lui seul.

Ajout de colonnes sans réécriture : `score` a un défaut constant (`'mae'`, ce que sont toutes
les décisions existantes), que PostgreSQL applique sans toucher aux lignes ; aucun UPDATE, la
table reste en ajout seul. Le downgrade est refusé si le journal contient une décision ETS.

Revision ID: 0023
Revises: 0022
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0023"
down_revision: str | None = "0022"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

TABLE = "selections"


def upgrade() -> None:
    op.add_column(
        TABLE, sa.Column("score", sa.Text(), nullable=False, server_default=sa.text("'mae'"))
    )
    op.add_column(TABLE, sa.Column("seuil", sa.Double(), nullable=True))
    op.create_check_constraint(op.f("ck_selections_score"), TABLE, "score IN ('mae', 'ets')")
    op.create_check_constraint(
        op.f("ck_selections_seuil"),
        TABLE,
        "(score = 'ets') = (seuil IS NOT NULL)"
        " AND (seuil IS NULL OR (seuil > 0 AND seuil < 'Infinity'))",
    )


def downgrade() -> None:
    op.execute(f"LOCK TABLE {TABLE} IN ACCESS EXCLUSIVE MODE")
    op.execute(
        f"DO $$ BEGIN IF EXISTS (SELECT FROM {TABLE} WHERE score <> 'mae') THEN "
        f"RAISE EXCEPTION '{TABLE} : décision ETS journalisée, downgrade refusé'; END IF; END $$"
    )
    op.drop_constraint(op.f("ck_selections_seuil"), TABLE, type_="check")
    op.drop_constraint(op.f("ck_selections_score"), TABLE, type_="check")
    op.drop_column(TABLE, "seuil")
    op.drop_column(TABLE, "score")
