"""Schéma `grafana` et rôle `wsb_lecture` pour Grafana en lecture seule (#159).

Grafana ne lit que des vues du schéma `grafana`, avec un compte de connexion membre du rôle
`wsb_lecture` (NOLOGIN) créé au déploiement (`deploy/vps/grafana-role.sh`). Ce rôle n'a aucun
droit sur `public` : les vues, possédées par le propriétaire du schéma, lisent les tables pour
lui. Les vues de complétude et de métriques viendront avec #158 et #143.

Revision ID: 0012
Revises: 0011
"""

from collections.abc import Sequence

from alembic import op

revision: str = "0012"
down_revision: str | None = "0011"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

VUES = {
    # Provenance (`wu-pws/<code>` ou `station:<code>`) et période avant mise en service
    # (capteur pas encore sur son mât, #23) : visibles, pour ne pas lire ces mesures comme fiables.
    "observations": """
        SELECT s.code AS station, v.code AS variable, v.unit, o.valid_time, o.value,
               o.qc_flags, r.source,
               (s.commissioned_on IS NULL
                OR o.valid_time < s.commissioned_on::timestamp AT TIME ZONE 'UTC')
                   AS avant_mise_en_service
        FROM public.observations o
        JOIN public.stations s ON s.id = o.station_id
        JOIN public.variables v ON v.id = o.variable_id
        JOIN public.raw_payloads r ON r.id = o.payload_id
    """,
    # Prévisions déterministes seulement ; `issued_at` NULL pour un snapshot sans run publié.
    "previsions": """
        SELECT p.code AS fournisseur, pm.code AS modele, p.code || '/' || pm.code AS source,
               l.code AS lieu, v.code AS variable, v.unit, fr.issued_at, f.valid_time,
               f.lead_time_hours, f.value
        FROM public.forecasts f
        JOIN public.forecast_runs fr ON fr.id = f.run_id
        JOIN public.provider_models pm ON pm.id = fr.provider_model_id
        JOIN public.providers p ON p.id = pm.provider_id
        JOIN public.locations l ON l.id = fr.location_id
        JOIN public.variables v ON v.id = f.variable_id
        WHERE f.probability IS NULL
    """,
}


def upgrade() -> None:
    # Rôle de cluster : peut préexister (autre base, rejeu après downgrade).
    op.execute("""
        DO $$ BEGIN
            IF NOT EXISTS (SELECT FROM pg_roles WHERE rolname = 'wsb_lecture') THEN
                CREATE ROLE wsb_lecture NOLOGIN;
            END IF;
        END $$
    """)
    op.execute("CREATE SCHEMA grafana")
    op.execute("REVOKE ALL ON SCHEMA grafana FROM PUBLIC")
    for nom, requete in VUES.items():
        op.execute(f"CREATE VIEW grafana.{nom} WITH (security_barrier) AS {requete}")
    op.execute("GRANT USAGE ON SCHEMA grafana TO wsb_lecture")
    op.execute("GRANT SELECT ON ALL TABLES IN SCHEMA grafana TO wsb_lecture")
    # Vues ajoutées plus tard par le propriétaire (#158, #143) : lisibles sans nouveau GRANT.
    op.execute("ALTER DEFAULT PRIVILEGES IN SCHEMA grafana GRANT SELECT ON TABLES TO wsb_lecture")


def downgrade() -> None:
    op.execute("DROP SCHEMA grafana CASCADE")
    # `wsb_lecture` est conservé : le compte de connexion de Grafana en est membre.
