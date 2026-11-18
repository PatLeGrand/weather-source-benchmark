"""Suivi des payloads fournisseur normalisés (#137) et index sur forecasts.payload_id.

Revision ID: 0011
Revises: 0010
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0011"
down_revision: str | None = "0010"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

TABLE = "payload_normalisations"


def upgrade() -> None:
    # Journal en ajout seul : l'archive brute n'est jamais modifiée pour marquer un payload.
    op.create_table(
        TABLE,
        sa.Column("id", sa.BigInteger(), sa.Identity(always=True), nullable=False),
        sa.Column("payload_id", sa.BigInteger(), nullable=False),
        sa.Column("version_normaliseur", sa.Text(), nullable=False),
        sa.Column(
            "traite_le", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        sa.Column("resultat", sa.Text(), nullable=False),
        sa.Column("nb_runs", sa.Integer(), nullable=False),
        sa.Column("nb_previsions", sa.Integer(), nullable=False),
        sa.Column("motif", sa.Text(), nullable=True),
        sa.CheckConstraint(
            "resultat IN ('succes', 'echec')", name=op.f("ck_payload_normalisations_resultat")
        ),
        sa.CheckConstraint(
            "(resultat = 'echec') = (motif IS NOT NULL) "
            "AND nb_runs >= 0 AND nb_previsions >= 0 "
            "AND (resultat = 'succes' OR (nb_runs = 0 AND nb_previsions = 0))",
            name=op.f("ck_payload_normalisations_bilan"),
        ),
        sa.ForeignKeyConstraint(
            ["payload_id"],
            ["raw_payloads.id"],
            name=op.f("fk_payload_normalisations_payload_id_raw_payloads"),
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_payload_normalisations")),
    )
    op.create_index(
        op.f("ix_payload_normalisations_payload_id_version_normaliseur"),
        TABLE,
        ["payload_id", "version_normaliseur"],
        unique=False,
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

    # Provenance d'une prévision : retrouver les lignes d'un payload sans parcourir la table.
    op.create_index(op.f("ix_forecasts_payload_id"), "forecasts", ["payload_id"], unique=False)


def downgrade() -> None:
    # Comme 0004 : refus avant tout DROP si le journal contient quelque chose.
    op.execute(
        f"DO $$ BEGIN IF EXISTS (SELECT FROM {TABLE}) THEN "
        f"RAISE EXCEPTION '{TABLE} non vide : downgrade refusé'; END IF; END $$"
    )
    op.drop_index(op.f("ix_forecasts_payload_id"), table_name="forecasts")
    op.drop_index(
        op.f("ix_payload_normalisations_payload_id_version_normaliseur"), table_name=TABLE
    )
    op.drop_table(TABLE)
