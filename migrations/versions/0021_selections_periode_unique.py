"""Journal `selections` : une seule décision par période et par algorithme (#236).

Le refus de rejouer une période était seulement applicatif (lecture puis insertion) : deux
exécutions concurrentes du job hebdomadaire pouvaient journaliser deux décisions pour la même
période, irréversiblement puisque la table est en ajout seul. Index unique sur
(variable, tranche, fenêtre, fin de période, version d'algorithme).

Aucune ligne n'est réécrite ni supprimée. Si des doublons existent déjà (table en ajout seul,
impossibles à retirer), l'index est partiel : il ne couvre que les lignes ajoutées après la
migration (`id` supérieur au maximum actuel). Les anciens doublons restent lisibles et départagés
par `decide_le` puis `id`. Limite : une nouvelle ligne peut encore répéter une période d'avant la
migration (le job le refuse en amont), mais jamais deux nouvelles lignes entre elles. Seul ce
cas fait diverger la base de `schema.py` (index sans `WHERE`). En production (#202 non déployé
au 2026-12-09), le journal ne peut pas avoir de doublons : l'index sera complet.

Revision ID: 0021
Revises: 0020
"""

import logging
from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0021"
down_revision: str | None = "0020"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

TABLE = "selections"
INDEX = "ux_selections_periode"
COLONNES = ["variable_id", "lead_bin", "fenetre", "period_end", "algorithm_version"]

log = logging.getLogger("alembic.runtime.migration")


def upgrade() -> None:
    conn = op.get_bind()
    cles = ", ".join(COLONNES)
    doublons = conn.execute(
        sa.text(
            f"SELECT count(*) FROM (SELECT 1 FROM {TABLE} GROUP BY {cles} HAVING count(*) > 1) AS d"
        )
    ).scalar_one()
    if not doublons:
        op.create_index(INDEX, TABLE, COLONNES, unique=True)
        return
    max_id = int(conn.execute(sa.text(f"SELECT max(id) FROM {TABLE}")).scalar_one())
    log.warning(
        "%s : %d période(s) déjà en double, conservée(s) ; index unique limité à id > %d",
        TABLE,
        doublons,
        max_id,
    )
    op.create_index(INDEX, TABLE, COLONNES, unique=True, postgresql_where=sa.text(f"id > {max_id}"))


def downgrade() -> None:
    op.drop_index(INDEX, table_name=TABLE)
