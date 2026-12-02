"""Colonne `lieu` dans `grafana.observations` (#189).

Le tableau « Séries » peut ainsi déduire le lieu des prévisions de la station choisie,
au lieu de laisser comparer une station aux prévisions d'un autre site. La colonne est
ajoutée en fin de vue (`CREATE OR REPLACE VIEW` ne permet que cela) : les droits de
`wsb_lecture` sont conservés. Le downgrade revient à la définition de 0012.

Revision ID: 0015
Revises: 0014
"""

from collections.abc import Sequence

from alembic import op

revision: str = "0015"
down_revision: str | None = "0014"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

# Définition de 0012, figée ici (une migration ne lit pas une autre migration).
COLONNES_0012 = """
    SELECT s.code AS station, v.code AS variable, v.unit, o.valid_time, o.value,
           o.qc_flags, r.source,
           (s.commissioned_on IS NULL
            OR o.valid_time < s.commissioned_on::timestamp AT TIME ZONE 'UTC')
               AS avant_mise_en_service
"""
SOURCES_0012 = """
    FROM public.observations o
    JOIN public.stations s ON s.id = o.station_id
    JOIN public.variables v ON v.id = o.variable_id
    JOIN public.raw_payloads r ON r.id = o.payload_id
"""


def upgrade() -> None:
    op.execute(
        "CREATE OR REPLACE VIEW grafana.observations WITH (security_barrier) AS "
        f"{COLONNES_0012}, l.code AS lieu {SOURCES_0012}"
        " JOIN public.locations l ON l.id = s.location_id"
    )


def downgrade() -> None:
    # Retirer une colonne impose de recréer la vue ; les droits suivent les privilèges par
    # défaut du schéma `grafana` (0012).
    op.execute("DROP VIEW grafana.observations")
    op.execute(
        "CREATE VIEW grafana.observations WITH (security_barrier) AS "
        f"{COLONNES_0012} {SOURCES_0012}"
    )
