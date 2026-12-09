"""Journal `selections` : une seule décision par période et par algorithme (#236).

Le refus de rejouer une période était seulement applicatif (lecture puis insertion) : deux
exécutions concurrentes du job hebdomadaire pouvaient journaliser deux décisions pour la même
période, irréversiblement puisque la table est en ajout seul. Index unique sur
(variable, tranche, fenêtre, fin de période, version d'algorithme).

Aucune ligne n'est réécrite. L'upgrade échoue si des doublons existent déjà : ils doivent être
examinés à la main, jamais supprimés en silence.

Revision ID: 0021
Revises: 0020
"""

from collections.abc import Sequence

from alembic import op

revision: str = "0021"
down_revision: str | None = "0020"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

TABLE = "selections"
INDEX = "ux_selections_periode"


def upgrade() -> None:
    op.create_index(
        INDEX,
        TABLE,
        ["variable_id", "lead_bin", "fenetre", "period_end", "algorithm_version"],
        unique=True,
    )


def downgrade() -> None:
    op.drop_index(INDEX, table_name=TABLE)
