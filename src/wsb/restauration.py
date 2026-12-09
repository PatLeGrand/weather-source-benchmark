"""Vérification du test de restauration des sauvegardes (#213), sans accès base."""

PRINCIPALES = (
    "public.raw_payloads",
    "public.observations",
    "public.observations_external",
    "public.forecast_runs",
    "public.forecasts",
    "public.qc_events",
    "public.pairs",
    "public.selections",
    "public.metric_aggregates",
    "public.stations",
    "public.providers",
)
AJOUT_SEUL = ("public.raw_payloads", "public.selections")


def lire_comptes(texte: str) -> dict[str, int]:
    """Lit les lignes `schema.table N` (lignes vides ignorées)."""
    comptes: dict[str, int] = {}
    for numero, ligne in enumerate(texte.splitlines(), start=1):
        if not ligne.strip():
            continue
        parties = ligne.split()
        if len(parties) != 2 or not parties[1].isdigit():
            raise ValueError(f"ligne {numero} invalide : {ligne!r}")
        if parties[0] in comptes:
            raise ValueError(f"ligne {numero} : table en double {parties[0]!r}")
        comptes[parties[0]] = int(parties[1])
    return comptes


def verifier(
    restaurees: dict[str, int],
    vivantes: dict[str, int],
    revision_restauree: str,
    revision_vivante: str,
    tolerance: float = 0.05,
) -> list[str]:
    """Écarts bloquants entre la base restaurée et la base vivante (vide = OK).

    Bloquent : révision Alembic vide ou différente, table vivante absente de la restauration,
    table principale vide après restauration alors qu'elle ne l'est pas en production, ou écart
    relatif supérieur à `tolerance` (symétrique : la normalisation réécrit observations, forecasts
    et qc_events). `raw_payloads` et `selections` sont en ajout seul : plus de lignes restaurées
    qu'en production signale une perte en production. Les autres tables sont ignorées.
    """
    ecarts: list[str] = []
    if not revision_restauree.strip():
        ecarts.append("révision Alembic restaurée vide")
    elif revision_restauree.strip() != revision_vivante.strip():
        ecarts.append(
            f"révision Alembic différente : restaurée {revision_restauree.strip()},"
            f" vivante {revision_vivante.strip()}"
        )
    for table in sorted(vivantes):
        if table not in restaurees:
            ecarts.append(f"{table} : table absente de la restauration")
    for table in PRINCIPALES:
        if table not in vivantes or table not in restaurees:
            continue
        vivante, restauree = vivantes[table], restaurees[table]
        if table in AJOUT_SEUL and restauree > vivante:
            ecarts.append(
                f"{table} : {restauree} lignes restaurées > {vivante} en production"
                " (table en ajout seul, perte possible en production)"
            )
        elif vivante > 0 and restauree == 0:
            ecarts.append(f"{table} : vide après restauration ({vivante} en production)")
        elif abs(vivante - restauree) > tolerance * vivante:
            ecarts.append(
                f"{table} : {restauree} lignes restaurées pour {vivante} en production"
                f" (tolérance {tolerance:.0%})"
            )
    return ecarts
