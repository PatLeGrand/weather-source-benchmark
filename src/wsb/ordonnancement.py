"""Jobs planifiés (#65) : verrou anti-chevauchement et statut de chaque exécution en base.

Les timers systemd (`deploy/vps/systemd/`) lancent `wsb job <nom>` ; tout est en UTC.
- `collecte` (horaire) : seules les sources dues à cette heure, selon `cadence_snapshot_h`,
  décalées de la sortie des runs (premier run + délai de publication).
- `normalisation` (horaire) : normalisation et QC du brut archivé (#59).
- `quotidien` : appariement (#60), métriques des trois derniers jours UTC (#61), puis
  fenêtres 30 j, 90 j et cumul stratifiées avec IC (#143), et P(meilleur) 90 j et cumul
  (#198).
- `completude` (quotidien) : bilans de complétude de J-1 à J-9 stockés pour Grafana (#180).
- `station-wu` (toutes les 5 min) : lecture PWS Weather Underground et rattrapage.
- `alertes` (toutes les 5 min) : conditions de monitoring envoyées sur Discord (#67).
- `voisines` (horaire, hh:25) : observations ECCC des stations voisines, fenêtre de 48 h (#169).
- `selections` (hebdomadaire, lundi 05:30) : décisions de sélection 90 j et cumul avec
  hystérésis, journalisées ; changement de source signalé sur Discord (#202).
"""

from collections.abc import Callable, Iterator
from datetime import UTC, datetime, time, timedelta

from sqlalchemy import Connection, Engine, func, insert, select, update

from wsb.registry import Registre
from wsb.schema import job_runs

# Délai prudent quand le registre déclare des runs sans délai de publication (GeoMet) : les
# sorties du MSC sont en ligne environ 3 à 4 h après l'heure du run.
DELAI_DEFAUT_H = 5

# Jours UTC (J-1 à J-3) dont les métriques sont recalculées chaque nuit.
JOURS_RECALCULES = 3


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


def jour_utc(instant: datetime, recul: int = 1) -> tuple[datetime, datetime]:
    """Bornes inclusives de la journée UTC `recul` jours avant `instant` (convention de
    `metriques`) ; `recul=1` = la veille."""
    if instant.utcoffset() is None:
        raise ValueError("instant doit être horodaté avec fuseau (UTC)")
    jour = instant.astimezone(UTC).date() - timedelta(days=recul)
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
        # Verrou obtenu : aucune autre exécution de ce job ne tourne. Une ligne encore
        # `en_cours` vient d'un processus tué (SIGTERM, OOM, redémarrage) : on la solde.
        statut.execute(
            update(job_runs)
            .where(job_runs.c.job == job, job_runs.c.status == "en_cours")
            .values(finished_at=func.now(), status="echec", detail="processus interrompu")
        )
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
    return (
        f"{b.observations} observations, {b.previsions} prévisions, {b.evenements} événements QC, "
        f"{b.echecs_previsions} payloads en échec"
    )


def _quotidien(engine: Engine, maintenant: datetime) -> str:
    from wsb.pipeline.appariement import apparier
    from wsb.pipeline.fiabilite import calculer_fiabilite
    from wsb.pipeline.metriques import FENETRES_GLISSANTES, calculer_et_stocker, calculer_fenetre
    from wsb.schema import FENETRES_FIABILITE

    with engine.begin() as conn:
        p = apparier(conn)
    bilans = []
    # Fenêtre glissante : les données tardives (station hors ligne, run publié en retard)
    # complètent les jours précédents ; chaque jour est recalculé à l'identique.
    for recul in range(1, JOURS_RECALCULES + 1):
        debut, fin = jour_utc(maintenant, recul)
        with engine.begin() as conn:
            m = calculer_et_stocker(conn, debut, fin)
        bilans.append(f"{debut.date()} {m.cellules}c +{m.inserees} ~{m.modifiees} -{m.supprimees}")
    # Fenêtres stratifiées avec IC (#143), finissant à J-1, une transaction par source et
    # variable : une ligne par jour de calcul, l'historique sert au suivi de stabilité des
    # classements (E15).
    _, fin_veille = jour_utc(maintenant, 1)
    for fenetre in FENETRES_GLISSANTES:
        m = calculer_fenetre(engine.begin, fenetre, fin_veille)
        bilans.append(f"{fenetre} {m.cellules}c +{m.inserees} ~{m.modifiees} -{m.supprimees}")
    # P(meilleur) des fenêtres 90 j et cumul (#198), sur les mêmes paires et la même fin.
    fiabilites = []
    for fenetre in FENETRES_FIABILITE:
        f = calculer_fiabilite(engine.begin, fenetre, fin_veille)
        fiabilites.append(f"{fenetre} {f.cellules}c {f.lignes}l -{f.supprimees}")
    return (
        f"{p.nouvelles} nouvelles paires ; métriques "
        + ", ".join(bilans)
        + " ; P(meilleur) "
        + ", ".join(fiabilites)
    )


def _completude(engine: Engine, maintenant: datetime) -> str:
    from wsb.completude import jours_recalcules, recalculer

    jours = list(jours_recalcules(maintenant))
    lignes = recalculer(engine, jours)
    return f"{lignes} bilans du {jours[-1]} au {jours[0]} UTC"


def _station_wu(engine: Engine, maintenant: datetime) -> str:
    import httpx

    from wsb.providers.base import FetchError
    from wsb.station import wu_pws

    with httpx.Client(timeout=30.0) as client:
        bilan = wu_pws.collecter(engine, client, rattrapage=maintenant.minute < 5)
    statuts = ", ".join(f"{statut}: {nombre}" for statut, nombre in sorted(bilan.statuts.items()))
    if not bilan.statuts.get(200):
        raise FetchError(f"station WU : aucun HTTP 200 ; statuts [{statuts}]")
    return f"{bilan.appels} appels, {bilan.nouveaux} nouveaux ; HTTP [{statuts}]"


def _voisines(engine: Engine, maintenant: datetime) -> str:
    import httpx

    from wsb.providers.base import FetchError
    from wsb.voisines import collecter

    with httpx.Client(timeout=30.0) as client:
        bilan = collecter(engine, client, maintenant)
    statuts = ", ".join(f"{statut}: {nombre}" for statut, nombre in sorted(bilan.statuts.items()))
    if not bilan.statuts.get(200):
        raise FetchError(f"voisines : aucun HTTP 200 ; statuts [{statuts}]")
    return (
        f"{bilan.appels} appels, {bilan.nouveaux} nouveaux payloads, {bilan.inserees} lignes ; "
        f"{bilan.echecs_parse} échecs de parse, {bilan.echecs_reseau} échecs réseau ; "
        f"HTTP [{statuts}]"
    )


def _alertes(engine: Engine, maintenant: datetime) -> str:
    from wsb.alertes import controler, envoi_discord, temoin_sauvegarde

    envoi = envoi_discord()
    with engine.begin() as conn:
        return controler(conn, maintenant, envoi, temoin_sauvegarde())


def _selections(engine: Engine, maintenant: datetime) -> str:
    """Décisions de sélection hebdomadaires (#202), sur la P(meilleur) du job quotidien."""
    from wsb.alertes import envoi_discord
    from wsb.pipeline.selection_hebdo import executer

    try:
        envoi = envoi_discord()
    except RuntimeError:  # webhook absent : les décisions sont journalisées quand même
        envoi = None
    _, fin_veille = jour_utc(maintenant, 1)
    with engine.begin() as conn:
        return executer(conn, fin_veille, maintenant.astimezone(UTC), envoi)


JOBS: dict[str, Callable[[Engine, datetime], str]] = {
    "collecte": _collecte,
    "normalisation": _normalisation,
    "quotidien": _quotidien,
    "completude": _completude,
    "alertes": _alertes,
    "station-wu": _station_wu,
    "voisines": _voisines,
    "selections": _selections,
}


def lancer(job: str, engine: Engine) -> str:
    """Point d'entrée de `wsb job` : l'instant de référence est pris en UTC au lancement."""
    tache = JOBS[job]
    maintenant = datetime.now(UTC)
    with engine.connect().execution_options(isolation_level="AUTOCOMMIT") as statut:
        return executer(statut, job, lambda: tache(engine, maintenant))
