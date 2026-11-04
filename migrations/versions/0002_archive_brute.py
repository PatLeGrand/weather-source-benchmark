"""Archive brute immuable (#39) : table `raw_payloads`, trigger d'ajout seul, rôle `wsb_app`.

Deux protections indépendantes :
- trigger : UPDATE, DELETE et TRUNCATE sont refusés à tous, propriétaire compris (seul un
  DROP TRIGGER explicite, tracé dans une migration, pourrait l'éviter) ;
- rôle `wsb_app` (NOLOGIN) : les services (collecte, ingestion) s'y rattachent via un rôle de
  connexion créé au provisionnement (#64). Il n'a que SELECT et INSERT sur l'archive et
  SELECT sur le référentiel. Les migrations et `wsb seed` tournent avec le propriétaire.

Revision ID: 0002
Revises: 0001
Create Date: 2026-11-04 17:16:05 UTC
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0002"
down_revision: str | None = "0001"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

APP_ROLE = "wsb_app"
REFERENTIEL = (
    "zones",
    "locations",
    "stations",
    "sensors",
    "providers",
    "models",
    "provider_models",
    "variables",
)


def upgrade() -> None:
    op.create_table(
        "raw_payloads",
        sa.Column("id", sa.BigInteger(), sa.Identity(always=True), nullable=False),
        sa.Column("sha256", sa.Text(), nullable=False),
        sa.Column("hash_version", sa.SmallInteger(), nullable=False),
        sa.Column("source", sa.Text(), nullable=False),
        sa.Column("location", sa.Text(), nullable=True),
        sa.Column("fetched_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column(
            "ingested_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column("url", sa.Text(), nullable=False),
        sa.Column("http_status", sa.SmallInteger(), nullable=False),
        sa.Column("body_bytes", sa.Integer(), nullable=False),
        sa.Column("body_sha256", sa.Text(), nullable=False),
        sa.Column("blob_path", sa.Text(), nullable=False),
        sa.Column("quarantine_reason", sa.Text(), nullable=True),
        sa.CheckConstraint("sha256 ~ '^[0-9a-f]{64}$'", name=op.f("ck_raw_payloads_sha256")),
        sa.CheckConstraint(
            "body_sha256 ~ '^[0-9a-f]{64}$'", name=op.f("ck_raw_payloads_body_sha256")
        ),
        sa.CheckConstraint(
            "source ~ '^([a-z0-9]+([-_][a-z0-9]+)*/[a-z0-9]+([-_][a-z0-9]+)*"
            "|station:[a-z0-9]+([-_][a-z0-9]+)*)$'",
            name=op.f("ck_raw_payloads_source"),
        ),
        sa.CheckConstraint("body_bytes >= 0", name=op.f("ck_raw_payloads_body_bytes")),
        sa.CheckConstraint("hash_version > 0", name=op.f("ck_raw_payloads_hash_version")),
        sa.CheckConstraint(
            "http_status BETWEEN 100 AND 599", name=op.f("ck_raw_payloads_http_status")
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_raw_payloads")),
        sa.UniqueConstraint("blob_path", name=op.f("uq_raw_payloads_blob_path")),
        sa.UniqueConstraint("sha256", name=op.f("uq_raw_payloads_sha256")),
    )
    op.create_index(
        op.f("ix_raw_payloads_source_fetched_at"),
        "raw_payloads",
        ["source", "fetched_at"],
        unique=False,
    )

    # Fonction générique, réutilisée par les tables normalisées (#40).
    op.execute(
        """
        CREATE FUNCTION ajout_seul() RETURNS trigger LANGUAGE plpgsql AS $$
        BEGIN
            RAISE EXCEPTION 'table % en ajout seul : % refusé', TG_TABLE_NAME, TG_OP
                USING ERRCODE = 'insufficient_privilege';
        END
        $$
        """
    )
    op.execute(
        "CREATE TRIGGER raw_payloads_ajout_seul BEFORE UPDATE OR DELETE ON raw_payloads "
        "FOR EACH ROW EXECUTE FUNCTION ajout_seul()"
    )
    op.execute(
        "CREATE TRIGGER raw_payloads_sans_truncate BEFORE TRUNCATE ON raw_payloads "
        "FOR EACH STATEMENT EXECUTE FUNCTION ajout_seul()"
    )

    # Rôle de groupe, commun au cluster : créé s'il manque (droit CREATEROLE requis).
    op.execute(
        f"""
        DO $$ BEGIN
            IF NOT EXISTS (SELECT FROM pg_roles WHERE rolname = '{APP_ROLE}') THEN
                CREATE ROLE {APP_ROLE} NOLOGIN;
            END IF;
        END $$
        """
    )
    op.execute(f"REVOKE ALL ON raw_payloads FROM PUBLIC, {APP_ROLE}")
    op.execute(f"GRANT SELECT, INSERT ON raw_payloads TO {APP_ROLE}")
    op.execute(f"GRANT SELECT ON {', '.join(REFERENTIEL)} TO {APP_ROLE}")


def downgrade() -> None:
    # Jamais de perte silencieuse de l'archive : on refuse si elle contient quelque chose.
    op.execute(
        """
        DO $$ BEGIN
            IF EXISTS (SELECT FROM raw_payloads) THEN
                RAISE EXCEPTION 'raw_payloads non vide : downgrade refusé';
            END IF;
        END $$
        """
    )
    op.execute(f"REVOKE SELECT ON {', '.join(REFERENTIEL)} FROM {APP_ROLE}")
    # Le rôle est laissé en place : il appartient au cluster, d'autres bases peuvent l'utiliser.
    op.drop_index(op.f("ix_raw_payloads_source_fetched_at"), table_name="raw_payloads")
    op.drop_table("raw_payloads")
    op.execute("DROP FUNCTION ajout_seul()")
