"""Vérification du test de restauration des sauvegardes (#213), sans accès base."""

import json
from datetime import UTC, datetime, timedelta

PRINCIPALES = (
    "public.raw_payloads",
    "public.observations",
    "public.observations_external",
    "public.forecast_runs",
    "public.forecasts",
    "public.qc_events",
    "public.pairs",
    "public.selections",
    "public.rebasages_derive",
    "public.metric_aggregates",
    "public.stations",
    "public.providers",
)
AJOUT_SEUL = ("public.raw_payloads", "public.selections", "public.rebasages_derive")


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
    et qc_events). `raw_payloads`, `selections` et `rebasages_derive` sont en ajout seul : plus
    de lignes restaurées qu'en production signale une perte en production. Les autres tables
    sont ignorées.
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


def verifier_fichiers_bruts(
    restaures: int,
    vivants: int,
    tolerance: float = 0.05,
) -> list[str]:
    """Compare le nombre de fichiers restaurés au nombre de fichiers vivants (vide = OK).

    L'archive brute est immuable : plus de fichiers restaurés que vivants signale une perte
    en production ; moins de `vivants * (1 - tolerance)` signale une sauvegarde incomplète.
    """
    if restaures < 0 or vivants < 0:
        raise ValueError("le nombre de fichiers doit être positif ou nul")
    if tolerance < 0:
        raise ValueError("la tolérance doit être positive ou nulle")
    if restaures > vivants:
        return [
            f"archive brute : {restaures} fichiers restaurés > {vivants} vivants"
            " (perte possible en production)"
        ]
    if vivants - restaures > tolerance * vivants:
        return [
            f"archive brute : {restaures} fichiers restaurés pour {vivants} vivants"
            f" (tolérance {tolerance:.0%})"
        ]
    return []


def verifier_age_instantane(
    json_snapshots: str,
    maintenant: datetime | None = None,
    age_max_h: float = 30.0,
) -> list[str]:
    """Vérifie la date UTC de l'instantané (`restic snapshots --json`) : échec si > `age_max_h`."""
    if age_max_h < 0:
        raise ValueError("age_max_h doit être positif ou nul")
    try:
        donnees = json.loads(json_snapshots)
    except json.JSONDecodeError as erreur:
        raise ValueError(f"JSON restic illisible : {erreur}") from None
    if not isinstance(donnees, list) or not donnees:
        raise ValueError("aucun instantané dans la sortie restic")
    instantane = donnees[-1]
    if not isinstance(instantane, dict) or not isinstance(instantane.get("time"), str):
        raise ValueError("champ 'time' absent ou invalide dans l'instantané restic")
    try:
        date_snap = datetime.fromisoformat(instantane["time"])
    except ValueError as erreur:
        raise ValueError(f"horodatage d'instantané illisible : {erreur}") from None
    if date_snap.tzinfo is None:
        raise ValueError(f"horodatage d'instantané sans fuseau : {instantane['time']!r}")
    date_utc = date_snap.astimezone(UTC)
    ref = datetime.now(UTC) if maintenant is None else maintenant.astimezone(UTC)
    age = ref - date_utc
    if age < timedelta(0):
        return [f"instantané dans le futur : {date_utc.isoformat()}"]
    if age > timedelta(hours=age_max_h):
        heures = age.total_seconds() / 3600
        return [
            f"instantané trop ancien : {date_utc.isoformat()} ({heures:.1f} h > {age_max_h:g} h)"
        ]
    return []
