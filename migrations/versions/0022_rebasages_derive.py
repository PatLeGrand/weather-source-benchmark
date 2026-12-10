"""Rebasages de la surveillance de dérive (#237), décisions humaines en ajout seul.

Après un changement légitime (capteur remplacé, station déplacée), une décision datée relance
la référence du CUSUM `SENSOR_DRIFT` à partir du jour UTC `depuis`. Les flags déjà posés restent
dans `qc_events` ; ceux d'un épisode commencé avant `depuis` cessent d'exclure à partir de ce
jour (`appariement.qc_valide`). Trigger `ajout_seul()` (créé en 0002) : UPDATE, DELETE et
TRUNCATE refusés ; `wsb_app` n'a que SELECT et INSERT. Downgrade refusé si non vide.

Revision ID: 0022
Revises: 0021
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0022"
down_revision: str | None = "0021"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

TABLE = "rebasages_derive"


def upgrade() -> None:
    op.create_table(
        TABLE,
        sa.Column("id", sa.BigInteger(), sa.Identity(always=True), nullable=False),
        sa.Column("station_id", sa.SmallInteger(), nullable=False),
        sa.Column("variable_id", sa.SmallInteger(), nullable=False),
        sa.Column("depuis", sa.Date(), nullable=False),
        sa.Column("motif", sa.Text(), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.CheckConstraint("motif <> ''", name=op.f("ck_rebasages_derive_motif")),
        sa.ForeignKeyConstraint(
            ["station_id"], ["stations.id"], name=op.f("fk_rebasages_derive_station_id_stations")
        ),
        sa.ForeignKeyConstraint(
            ["variable_id"],
            ["variables.id"],
            name=op.f("fk_rebasages_derive_variable_id_variables"),
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_rebasages_derive")),
        sa.UniqueConstraint(
            "station_id",
            "variable_id",
            "depuis",
            name=op.f("uq_rebasages_derive_station_id_variable_id_depuis"),
        ),
    )
    op.execute(
        f"CREATE TRIGGER {TABLE}_ajout_seul BEFORE UPDATE OR DELETE ON {TABLE} "
        "FOR EACH ROW EXECUTE FUNCTION ajout_seul()"
    )
    op.execute(
        f"CREATE TRIGGER {TABLE}_sans_truncate BEFORE TRUNCATE ON {TABLE} "
        "FOR EACH STATEMENT EXECUTE FUNCTION ajout_seul()"
    )
    op.execute(f"GRANT SELECT, INSERT ON {TABLE} TO wsb_app")


def downgrade() -> None:
    op.execute(f"LOCK TABLE {TABLE} IN ACCESS EXCLUSIVE MODE")
    op.execute(
        f"DO $$ BEGIN IF EXISTS (SELECT FROM {TABLE}) THEN "
        f"RAISE EXCEPTION '{TABLE} non vide : downgrade refusé'; END IF; END $$"
    )
    op.drop_table(TABLE)
