"""Strates et IC 95 % dans `metric_aggregates`, vue `grafana.metriques` (#143).

- Clé primaire étendue : `fenetre` (`jour`, `30j`, `90j`, `cumul`), `strate_type`
  (`toutes`, `heure`, `saison`, `precipitation`, `vent`) et `strate`.
- `statut` : `ok` (IC présents), `insufficient_data` (effectif ou blocs insuffisants),
  `sans_ic` (IC non calculé : agrégats journaliers).
- `ci_low` / `ci_high` (toujours NULL jusqu'ici) sont remplacées par un IC par métrique :
  `me_ci_*`, `mae_ci_*`, `rmse_ci_*`.
- Les lignes existantes deviennent `jour` / `toutes` / `sans_ic`.

La table est dérivée (recalculable depuis `pairs`) : le downgrade retire les lignes
stratifiées ou fenêtrées, qui n'ont pas de place dans l'ancienne clé.

Revision ID: 0013
Revises: 0012
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0013"
down_revision: str | None = "0012"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

TABLE = "metric_aggregates"
METRIQUES = ("me", "mae", "rmse")
CLE_0007 = (
    "algorithm_version",
    "provider_model_id",
    "variable_id",
    "lead_bin",
    "period_start",
    "period_end",
)
CLE_0013 = (
    "algorithm_version",
    "provider_model_id",
    "variable_id",
    "lead_bin",
    "fenetre",
    "period_start",
    "period_end",
    "strate_type",
    "strate",
)
CK_CI = " AND ".join(
    f"((statut = 'ok') = ({m}_ci_low IS NOT NULL AND {m}_ci_high IS NOT NULL))"
    f" AND ({m}_ci_low IS NULL) = ({m}_ci_high IS NULL)"
    f" AND ({m}_ci_low IS NULL OR {m}_ci_low <= {m}_ci_high)"
    for m in METRIQUES
)

# Scores lisibles par Grafana (#160). Métriques et IC seulement quand `statut = 'ok'` : aucune
# valeur sans IC n'est exposée. Vue descriptive, source par source : chaque score porte sur les
# paires de sa propre source, pas sur l'intersection des `valid_time` ; elle ne sert pas à
# classer les sources (différence appariée et Diebold-Mariano, `wsb report`). Précipitations
# exclues : MAE/RMSE seuls y sont trompeurs, voir les scores catégoriels (`wsb precip`).
# Version d'algorithme figée ici : une nouvelle version passera par une migration.
VUE_METRIQUES = """
    SELECT p.code AS fournisseur, pm.code AS modele, p.code || '/' || pm.code AS source,
           v.code AS variable, v.unit, ma.lead_bin, ma.fenetre, ma.period_start, ma.period_end,
           ma.strate_type, ma.strate, ma.n, ma.statut,
           CASE WHEN ma.statut = 'ok' THEN ma.me END AS me,
           CASE WHEN ma.statut = 'ok' THEN ma.mae END AS mae,
           CASE WHEN ma.statut = 'ok' THEN ma.rmse END AS rmse,
           CASE WHEN ma.statut = 'ok' THEN ma.sigma END AS sigma,
           CASE WHEN ma.statut = 'ok' THEN ma.mae_debiaisee END AS mae_debiaisee,
           ma.me_ci_low, ma.me_ci_high, ma.mae_ci_low, ma.mae_ci_high,
           ma.rmse_ci_low, ma.rmse_ci_high
    FROM public.metric_aggregates ma
    JOIN public.provider_models pm ON pm.id = ma.provider_model_id
    JOIN public.providers p ON p.id = pm.provider_id
    JOIN public.variables v ON v.id = ma.variable_id
    WHERE ma.algorithm_version = 'metriques-2' AND v.code <> 'precipitation_1h'
"""


def upgrade() -> None:
    op.drop_constraint(op.f("ck_metric_aggregates_ci"), TABLE, type_="check")
    op.drop_column(TABLE, "ci_low")
    op.drop_column(TABLE, "ci_high")
    for nom, defaut in (
        ("fenetre", "jour"),
        ("strate_type", "toutes"),
        ("strate", "toutes"),
        ("statut", "sans_ic"),
    ):
        op.add_column(TABLE, sa.Column(nom, sa.Text(), nullable=False, server_default=defaut))
        op.alter_column(TABLE, nom, server_default=None)
    for m in METRIQUES:
        for borne in ("low", "high"):
            op.add_column(TABLE, sa.Column(f"{m}_ci_{borne}", sa.Double(), nullable=True))

    op.drop_constraint(op.f("pk_metric_aggregates"), TABLE, type_="primary")
    op.create_primary_key(op.f("pk_metric_aggregates"), TABLE, list(CLE_0013))
    op.create_check_constraint(
        op.f("ck_metric_aggregates_fenetre"), TABLE, "fenetre IN ('jour', '30j', '90j', 'cumul')"
    )
    op.create_check_constraint(
        op.f("ck_metric_aggregates_strate_type"),
        TABLE,
        "strate_type IN ('toutes', 'heure', 'saison', 'precipitation', 'vent')",
    )
    op.create_check_constraint(
        op.f("ck_metric_aggregates_strate"), TABLE, "(strate_type = 'toutes') = (strate = 'toutes')"
    )
    op.create_check_constraint(
        op.f("ck_metric_aggregates_statut"),
        TABLE,
        "statut IN ('ok', 'insufficient_data', 'sans_ic')",
    )
    op.create_check_constraint(op.f("ck_metric_aggregates_ci"), TABLE, CK_CI)

    op.create_index(
        op.f("ix_metric_aggregates_fenetre_period_end"), TABLE, ["fenetre", "period_end"]
    )

    # Vue possédée par le propriétaire du schéma : lisible par `wsb_lecture` via les
    # privilèges par défaut posés en 0012.
    op.execute(f"CREATE VIEW grafana.metriques WITH (security_barrier) AS {VUE_METRIQUES}")


def downgrade() -> None:
    op.execute("DROP VIEW grafana.metriques")
    op.drop_index(op.f("ix_metric_aggregates_fenetre_period_end"), table_name=TABLE)
    op.execute(f"DELETE FROM {TABLE} WHERE fenetre <> 'jour' OR strate_type <> 'toutes'")
    for nom in ("ci", "statut", "strate", "strate_type", "fenetre"):
        op.drop_constraint(op.f(f"ck_metric_aggregates_{nom}"), TABLE, type_="check")
    op.drop_constraint(op.f("pk_metric_aggregates"), TABLE, type_="primary")
    op.create_primary_key(op.f("pk_metric_aggregates"), TABLE, list(CLE_0007))
    for m in METRIQUES:
        for borne in ("low", "high"):
            op.drop_column(TABLE, f"{m}_ci_{borne}")
    for nom in ("statut", "strate", "strate_type", "fenetre"):
        op.drop_column(TABLE, nom)
    op.add_column(TABLE, sa.Column("ci_low", sa.Double(), nullable=True))
    op.add_column(TABLE, sa.Column("ci_high", sa.Double(), nullable=True))
    op.create_check_constraint(
        op.f("ck_metric_aggregates_ci"),
        TABLE,
        "(ci_low IS NULL) = (ci_high IS NULL) AND (ci_low IS NULL OR ci_low <= ci_high)",
    )
