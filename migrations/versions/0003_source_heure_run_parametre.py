"""Accepte l'heure de run fournie par les paramètres de requête Open-Meteo (#50).

Revision ID: 0003
Revises: 0002
"""

from collections.abc import Sequence

from alembic import op

revision: str = "0003"
down_revision: str | None = "0002"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.drop_constraint(op.f("ck_providers_run_time_source"), "providers", type_="check")
    op.create_check_constraint(
        op.f("ck_providers_run_time_source"),
        "providers",
        "run_time_source IN ('reponse', 'meta_json', 'parametre_requete', 'aucune')",
    )


def downgrade() -> None:
    # Refuse si un fournisseur utilise encore cette valeur : aucune réécriture de données.
    op.drop_constraint(op.f("ck_providers_run_time_source"), "providers", type_="check")
    op.create_check_constraint(
        op.f("ck_providers_run_time_source"),
        "providers",
        "run_time_source IN ('reponse', 'meta_json', 'aucune')",
    )
