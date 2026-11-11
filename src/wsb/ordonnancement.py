"""Jobs planifiés (#65) : verrou anti-chevauchement et statut de chaque exécution en base.

Les timers systemd (`deploy/vps/systemd/`) lancent `wsb job <nom>` ; tout est en UTC.
- `collecte` (horaire) : seules les sources dues à cette heure, selon `cadence_snapshot_h`,
  décalées de la sortie des runs (premier run + délai de publication).
- `normalisation` (horaire) : normalisation et QC du brut archivé (#59).
- `quotidien` : appariement (#60) puis métriques de la veille UTC (#61).
"""

from collections.abc import Callable, Iterator
from datetime import UTC, datetime, time, timedelta

from sqlalchemy import Connection, Engine, func, insert, select, update

from wsb.registry import Registre
from wsb.schema import job_runs

# Délai prudent quand le registre déclare des runs sans délai de publication (GeoMet) : les
# sorties du MSC sont en ligne environ 3 à 4 h après l'heure du run.
DELAI_DEFAUT_H = 5


def sources_dues(registre: Registre, instant: datetime) -> Iterator[str]:
    """Sources à collecter pendant l'heure UTC de `instant`.

    Phase = premier run + délai de publication (0 sans run publié) ; une source est due
    toutes les `cadence_snapshot_h` heures à partir de cette phase, comptées depuis l'époque
    Unix (minuit UTC) : la grille est la même chaque jour quand la cadence divise 24.
    """
    if instant.utcoffset() is None:
        raise ValueError("instant doit être horodaté avec fuseau (UTC)")
    heure = int(instant.timestamp()) // 3600
    for s in registre.sources():
        m = s.modele
        delai = m.delai_publication_h or DELAI_DEFAUT_H
        phase = 0 if m.runs_utc is None else m.runs_utc[0] + delai
        if (heure - phase) % m.cadence_snapshot_h == 0:
            yield s.id


def veille_utc(instant: datetime) -> tuple[datetime, datetime]:
    """Bornes inclusives de la journée UTC précédant `instant` (convention de `metriques`)."""
    jour = instant.astimezone(UTC).date() - timedelta(days=1)
    debut = datetime.combine(jour, time(), UTC)
    return debut, debut + timedelta(days=1) - timedelta(microseconds=1)


def executer(statut: Connection, job: str, travail: Callable[[], str]) -> str:
    """Exécute `travail` sous verrou consultatif de session et journalise dans `job_runs`.

    `statut` est une connexion dédiée (AUTOCOMMIT en production) : le verrou est tenu par sa
    session pendant tout le travail et chaque changement de statut est visible aussitôt.
    Renvoie le statut final ; une exception du travail est journalisée (`echec`, type seul :
    un message pourrait contenir une URL avec clé) puis relancée.
    """
    cle = func.hashtext(f"wsb-job:{job}")
    if not statut.execute(select(func.pg_try_advisory_lock(cle))).scalar_one():
        statut.execute(
            insert(job_runs).values(
                job=job,
                started_at=func.now(),
                finished_at=func.now(),
                status="saute",
                detail="verrou déjà pris",
            )
        )
        return "saute"
    try:
        run_id = statut.execute(
            insert(job_runs)
            .values(job=job, started_at=func.now(), status="en_cours")
            .returning(job_runs.c.id)
        ).scalar_one()
        fin = update(job_runs).where(job_runs.c.id == run_id).values(finished_at=func.now())
        try:
            detail = travail()
        except BaseException as e:
            statut.execute(fin.values(status="echec", detail=type(e).__name__))
            raise
        statut.execute(fin.values(status="succes", detail=detail))
        return "succes"
    finally:
        statut.execute(select(func.pg_advisory_unlock(cle)))


def _collecte(engine: Engine, maintenant: datetime) -> str:
    import wsb.providers  # noqa: F401  # enregistre les adaptateurs
    from wsb.collect import collecter
    from wsb.registry import load_registry

    registre = load_registry()
    dues = set(sources_dues(registre, maintenant))
    if not dues:
        return "aucune source due"
    b = collecter(engine, registre, seulement=dues)
    return (
        f"{len(dues)} sources dues ; {b.nouveaux} archivés, {b.connus} déjà connus, "
        f"{b.sautes} sautés, {b.incidents} incidents"
    )


def _normalisation(engine: Engine, _maintenant: datetime) -> str:
    from wsb.pipeline.normalisation import normaliser
    from wsb.registry import load_registry

    with engine.begin() as conn:
        b = normaliser(conn, load_registry())
    return f"{b.observations} observations, {b.previsions} prévisions, {b.evenements} événements QC"


def _quotidien(engine: Engine, maintenant: datetime) -> str:
    from wsb.pipeline.appariement import apparier
    from wsb.pipeline.metriques import calculer_et_stocker

    with engine.begin() as conn:
        p = apparier(conn)
    debut, fin = veille_utc(maintenant)
    with engine.begin() as conn:
        m = calculer_et_stocker(conn, debut, fin)
    return (
        f"{p.nouvelles} nouvelles paires ; métriques du {debut.date()} : {m.cellules} cellules, "
        f"{m.inserees} insérées, {m.modifiees} modifiées, {m.supprimees} supprimées"
    )


JOBS: dict[str, Callable[[Engine, datetime], str]] = {
    "collecte": _collecte,
    "normalisation": _normalisation,
    "quotidien": _quotidien,
}


def lancer(job: str, engine: Engine) -> str:
    """Point d'entrée de `wsb job` : l'instant de référence est pris en UTC au lancement."""
    tache = JOBS[job]
    maintenant = datetime.now(UTC)
    with engine.connect().execution_options(isolation_level="AUTOCOMMIT") as statut:
        return executer(statut, job, lambda: tache(engine, maintenant))
