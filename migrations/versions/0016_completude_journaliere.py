"""Complétude journalière stockée et vue `grafana.completude` (#180).

La complétude de la station WU se calcule en lisant les blobs archivés : aucune vue SQL ne
peut la reproduire. `completude_journaliere` reçoit donc les lignes de
`wsb.completude.bilan_journalier`, seul calcul (job `completude`, commande `wsb completude`),
et la vue n'ajoute aucune formule. Table dérivée, recalculable depuis l'archive : le
downgrade la supprime.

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

TABLE = "completude_journaliere"

# `debut` : minuit UTC du jour, colonne de temps pour Grafana.
VUE_COMPLETUDE = """
    SELECT c.jour, c.jour::timestamp AT TIME ZONE 'UTC' AS debut, c.type, c.source, c.lieu,
           c.recus, c.attendus, c.pourcentage, c.calcule_at
    FROM public.completude_journaliere c
"""


def upgrade() -> None:
    op.create_table(
        TABLE,
        sa.Column("id", sa.BigInteger(), sa.Identity(always=True), nullable=False),
        sa.Column("jour", sa.Date(), nullable=False),
        sa.Column("type", sa.Text(), nullable=False),
        sa.Column("source", sa.Text(), nullable=False),
        sa.Column("lieu", sa.Text(), nullable=True),
        sa.Column("recus", sa.Integer(), nullable=False),
        sa.Column("attendus", sa.Double(), nullable=False),
        sa.Column("pourcentage", sa.Double(), nullable=False),
        sa.Column(
            "calcule_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.CheckConstraint("type IN ('station', 'fournisseur')", name=op.f(f"ck_{TABLE}_type")),
        sa.CheckConstraint("(type = 'station') = (lieu IS NULL)", name=op.f(f"ck_{TABLE}_lieu")),
        sa.CheckConstraint("recus >= 0 AND attendus > 0", name=op.f(f"ck_{TABLE}_comptes")),
        sa.CheckConstraint(
            "pourcentage >= 0 AND pourcentage <= 100", name=op.f(f"ck_{TABLE}_pourcentage")
        ),
        sa.PrimaryKeyConstraint("id", name=op.f(f"pk_{TABLE}")),
    )
    op.create_index(
        f"ux_{TABLE}_jour_source_lieu",
        TABLE,
        ["jour", "source", "lieu"],
        unique=True,
        postgresql_nulls_not_distinct=True,
    )
    # Le job `completude` (compte `wsb_app`) remplace les lignes d'un jour : DELETE + INSERT.
    op.execute(f"GRANT SELECT, INSERT, DELETE ON {TABLE} TO wsb_app")
    # Vue possédée par le propriétaire du schéma : lisible par `wsb_lecture` via les
    # privilèges par défaut posés en 0012.
    op.execute(f"CREATE VIEW grafana.completude WITH (security_barrier) AS {VUE_COMPLETUDE}")


def downgrade() -> None:
    op.execute("DROP VIEW grafana.completude")
    op.drop_index(f"ux_{TABLE}_jour_source_lieu", table_name=TABLE)
    op.drop_table(TABLE)
