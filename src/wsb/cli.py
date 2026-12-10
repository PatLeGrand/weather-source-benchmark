"""Point d'entrée en ligne de commande."""

import os
import threading
from contextlib import suppress
from enum import StrEnum
from pathlib import Path
from typing import Annotated

import typer

from wsb import __version__
from wsb.registry import CONFIG_DIR
from wsb.station.horloge import SuiviHorloge, lire_boot_id
from wsb.station.serveur import construire_serveur
from wsb.station.tampon import Tampon

app = typer.Typer(help="weather-source-benchmark", no_args_is_help=True)


def _afficher_version(valeur: bool) -> None:
    if valeur:
        typer.echo(__version__)
        raise typer.Exit()


@app.callback()
def principal(
    version: Annotated[
        bool,
        typer.Option(
            "--version",
            callback=_afficher_version,
            is_eager=True,
            help="Affiche la version et quitte.",
        ),
    ] = False,
) -> None:
    """weather-source-benchmark."""


class ModeSynchronous(StrEnum):
    """Modes de durabilité SQLite autorisés."""

    FULL = "FULL"
    NORMAL = "NORMAL"


@app.command("station-collector")
def station_collector(
    tampon: Annotated[Path, typer.Option("--tampon", help="Chemin du tampon SQLite.")],
    station_id: Annotated[str, typer.Option("--station-id", envvar="WSB_STATION_ID")],
    hote: Annotated[str, typer.Option("--hote")] = "0.0.0.0",
    port: Annotated[int, typer.Option("--port", min=0, max=65535)] = 80,
    relais_wu: Annotated[
        bool, typer.Option("--relais-wu", help="Retransmet à WU après réponse locale.")
    ] = False,
    synchronous: Annotated[ModeSynchronous, typer.Option("--synchronous")] = ModeSynchronous.FULL,
) -> None:
    """Reçoit les envois WU et les conserve avant de répondre."""
    stockage = Tampon(tampon, synchronous=synchronous.value)
    suivi = SuiviHorloge()
    try:
        with construire_serveur(
            hote, port, stockage, station_id, suivi, lire_boot_id(), relais_wu=relais_wu
        ) as serveur:
            suivi.start()
            with suppress(KeyboardInterrupt):
                serveur.serve_forever()
    finally:
        suivi.fermer()
        stockage.fermer()


@app.command("station-sender")
def station_sender(
    tampon: Annotated[Path, typer.Option("--tampon", help="Chemin du tampon SQLite.")],
    url: Annotated[str, typer.Option("--url", envvar="WSB_INGEST_URL")],
    station_id: Annotated[str, typer.Option("--station-id", envvar="WSB_STATION_ID")],
) -> None:
    """Envoie les mesures du tampon au VPS et rejoue jusqu'à l'accusé."""
    import httpx

    from wsb.station.expediteur import Expediteur

    jeton = os.environ.get("WSB_STATION_TOKEN")
    if not jeton:
        typer.echo("Variable d'environnement WSB_STATION_TOKEN manquante.", err=True)
        raise typer.Exit(1)
    stockage = Tampon(tampon)
    try:
        with httpx.Client(timeout=30) as client:
            try:
                expediteur = Expediteur(stockage, client, url, jeton, station_id)
            except ValueError as e:
                typer.echo(str(e), err=True)
                raise typer.Exit(1) from None
            with suppress(KeyboardInterrupt):
                expediteur.executer(threading.Event())
    finally:
        stockage.fermer()


@app.command()
def seed(
    config_dir: Annotated[
        Path,
        typer.Option(help="Dossier de configuration à charger.", file_okay=False, exists=True),
    ] = CONFIG_DIR,
) -> None:
    """Charge le référentiel de config/ en base (idempotent, jamais de suppression)."""
    from wsb.db import create_engine_utc
    from wsb.referentiel import load_referentiel
    from wsb.seed import SeedError
    from wsb.seed import seed as seed_referentiel

    try:
        ref = load_referentiel(config_dir)
    except ValueError as e:
        typer.echo(f"Configuration invalide : {e}", err=True)
        raise typer.Exit(1) from None

    engine = create_engine_utc()
    try:
        with engine.begin() as conn:
            bilans = seed_referentiel(conn, ref)
    except SeedError as e:
        typer.echo(f"Seed refusé, rien n'a été écrit : {e}", err=True)
        raise typer.Exit(1) from None
    finally:
        engine.dispose()

    for table, b in bilans.items():
        typer.echo(
            f"{table:<16} +{b.inserees} inserees, ~{b.modifiees} modifiees, "
            f"-{b.desactivees} desactivees"
        )
    if all(b.vide for b in bilans.values()):
        typer.echo("Référentiel déjà à jour.")


@app.command("ingestion-server")
def ingestion_server(
    hote: Annotated[str, typer.Option("--hote")] = "127.0.0.1",
    port: Annotated[int, typer.Option("--port", min=1, max=65535)] = 8000,
) -> None:
    """Sert l'ingestion station, à placer derrière Caddy pour TLS."""
    import uvicorn

    uvicorn.run(
        "wsb.ingestion:creer_app",
        factory=True,
        host=hote,
        port=port,
        access_log=False,
        proxy_headers=False,
    )


@app.command("collect-providers")
def collect_providers() -> None:
    """Collecte une fois chaque source ayant un adaptateur, pour chaque lieu actif."""
    import wsb.providers  # noqa: F401  # enregistre les adaptateurs
    from wsb.collect import collecter
    from wsb.db import create_engine_utc
    from wsb.registry import load_registry

    engine = create_engine_utc()
    try:
        bilan = collecter(engine, load_registry())
    finally:
        engine.dispose()

    if bilan.sans_adaptateur:
        typer.echo(f"Sans adaptateur : {', '.join(bilan.sans_adaptateur)}")
    typer.echo(
        f"{bilan.nouveaux} archivés, {bilan.connus} déjà connus, "
        f"{bilan.sautes} sautés, {bilan.incidents} incidents"
    )
    if bilan.incidents:
        raise typer.Exit(1)


@app.command("normalize-observations")
def normalize_observations() -> None:
    """Normalise les heures closes des stations actives vers `observations`."""
    from wsb.db import create_engine_utc
    from wsb.pipeline.observations import normaliser

    engine = create_engine_utc()
    try:
        with engine.begin() as conn:
            bilan = normaliser(conn)
    finally:
        engine.dispose()
    typer.echo(
        f"{bilan.observations} observations, {bilan.calmes} heures calmes "
        f"({', '.join(bilan.stations) or 'aucune station active'})"
    )


@app.command("normalize-voisines")
def normalize_voisines() -> None:
    """Rejoue les payloads ECCC archivés des stations voisines vers `observations_external`."""
    from wsb.db import create_engine_utc
    from wsb.voisines import rejouer

    engine = create_engine_utc()
    try:
        bilan = rejouer(engine)
    finally:
        engine.dispose()
    typer.echo(f"{bilan.inserees} observations insérées, {bilan.echecs_parse} échecs de parse")
    if bilan.echecs_parse:
        raise typer.Exit(1)


@app.command()
def status(
    jour: Annotated[str | None, typer.Option(help="Jour UTC YYYY-MM-DD (défaut : hier).")] = None,
) -> None:
    """Affiche la complétude d'une journée UTC entière, selon le référentiel actif."""
    from datetime import UTC, date, datetime, timedelta

    from wsb.completude import bilan_journalier
    from wsb.db import create_engine_utc

    try:
        cible = date.fromisoformat(jour) if jour else datetime.now(UTC).date() - timedelta(days=1)
    except ValueError:
        raise typer.BadParameter("Jour attendu : YYYY-MM-DD", param_hint="--jour") from None
    engine = create_engine_utc()
    try:
        with engine.connect() as conn:
            bilans = bilan_journalier(conn, cible)
    finally:
        engine.dispose()
    typer.echo(f"Complétude du {cible} UTC — référentiel actif, journée entière")
    for b in bilans:
        reception = b["derniere_reception"] or ("—" if b["type"] == "fournisseur" else "aucune")
        lieu = f" {b['lieu']}" if b["lieu"] else ""
        typer.echo(
            f"{b['type']} {b['source']}{lieu} : "
            f"{b['recus']}/{float(b['attendus']):.2f} ({b['pourcentage']:.2f} %) ; "
            f"dernière réception : {reception} ; "
            f"appels HTTP fournisseur (global) : {b['appels'] if b['appels'] is not None else '—'}"
        )


@app.command()
def completude(
    since: Annotated[str, typer.Option(help="Premier jour UTC YYYY-MM-DD à recalculer.")],
    until: Annotated[
        str | None, typer.Option(help="Dernier jour UTC YYYY-MM-DD inclus (défaut : hier).")
    ] = None,
) -> None:
    """Recalcule et stocke la complétude journalière (Grafana) sur une période UTC close."""
    from datetime import UTC, date, datetime, timedelta

    from wsb.completude import recalculer
    from wsb.db import create_engine_utc

    hier = datetime.now(UTC).date() - timedelta(days=1)
    try:
        debut = date.fromisoformat(since)
    except ValueError:
        raise typer.BadParameter("Jour attendu : YYYY-MM-DD", param_hint="--since") from None
    try:
        fin = date.fromisoformat(until) if until else hier
    except ValueError:
        raise typer.BadParameter("Jour attendu : YYYY-MM-DD", param_hint="--until") from None
    if fin > hier:
        raise typer.BadParameter(
            f"journée UTC pas encore close (dernier jour possible : {hier})", param_hint="--until"
        )
    if debut > fin:
        raise typer.BadParameter("--since doit précéder --until", param_hint="--since")
    jours = [debut + timedelta(days=k) for k in range((fin - debut).days + 1)]
    engine = create_engine_utc()
    try:
        lignes = recalculer(engine, jours)
    finally:
        engine.dispose()
    typer.echo(f"{lignes} bilans stockés, {len(jours)} jours du {debut} au {fin} UTC")


@app.command("normalize")
def normalize(
    replay: Annotated[
        bool, typer.Option(help="Reconstruit les dérivées (rôle propriétaire requis).")
    ] = False,
    since: Annotated[
        str | None, typer.Option(help="Borne valid_time UTC YYYY-MM-DD du replay.")
    ] = None,
) -> None:
    """Normalise le brut archivé, puis exécute le QC dans une transaction unique."""
    from datetime import UTC, date, datetime, time

    from wsb.db import create_engine_utc
    from wsb.pipeline.normalisation import normaliser
    from wsb.registry import load_registry

    if replay != (since is not None):
        raise typer.BadParameter("--replay et --since YYYY-MM-DD doivent être utilisés ensemble")
    try:
        depuis = datetime.combine(date.fromisoformat(since), time(), UTC) if since else None
    except ValueError:
        raise typer.BadParameter("Date attendue : YYYY-MM-DD", param_hint="--since") from None
    engine = create_engine_utc()
    try:
        with engine.begin() as conn:
            bilan = normaliser(conn, load_registry(), depuis=depuis)
    finally:
        engine.dispose()
    typer.echo(
        f"{bilan.observations} observations, {bilan.previsions} prévisions, "
        f"{bilan.evenements} événements QC, {bilan.echecs_previsions} payloads en échec"
    )


@app.command("normalize-forecasts")
def normalize_forecasts(
    lot: Annotated[
        int, typer.Option(min=1, help="Payloads par transaction (commit après chaque lot).")
    ] = 200,
    retraiter: Annotated[
        bool, typer.Option(help="Re-parse aussi les payloads déjà traités, y compris en échec.")
    ] = False,
) -> None:
    """Normalise les payloads fournisseur archivés vers `forecast_runs` et `forecasts`.

    Seuls les payloads absents de `payload_normalisations` sont traités, sauf `--retraiter`.
    """
    from wsb.db import create_engine_utc
    from wsb.pipeline.persistance_previsions import Bilan, normaliser_previsions
    from wsb.registry import load_registry

    registre = load_registry()
    total = Bilan()
    engine = create_engine_utc()
    try:
        while True:
            with engine.begin() as conn:
                b = normaliser_previsions(
                    conn, registre, apres_id=total.dernier_id or 0, lot=lot, retraiter=retraiter
                )
            if b.dernier_id is None:
                break
            total.dernier_id = b.dernier_id
            total.payloads += b.payloads
            total.runs += b.runs
            total.previsions += b.previsions
            total.echecs.update(b.echecs)
            typer.echo(f"… payload {b.dernier_id} : {total.previsions} prévisions", err=True)
    finally:
        engine.dispose()
    for cle, n in sorted(total.echecs.items()):
        typer.echo(f"Échec {cle} : {n}", err=True)
    typer.echo(
        f"{total.payloads} payloads normalisés, {total.runs} runs, {total.previsions} prévisions, "
        f"{total.echecs.total()} payloads en échec"
    )
    if total.echecs:
        raise typer.Exit(1)


@app.command()
def pair() -> None:
    """Apparie les observations aux prévisions de même location, variable et validité."""
    from wsb.db import create_engine_utc
    from wsb.pipeline.appariement import ALGORITHME, apparier

    engine = create_engine_utc()
    try:
        with engine.begin() as conn:
            bilan = apparier(conn)
    finally:
        engine.dispose()
    typer.echo(
        f"{ALGORITHME} : {bilan.nouvelles} nouvelles paires, {bilan.qc_modifiees} qc_ok mis à jour"
    )


@app.command()
def report(
    variable: Annotated[str, typer.Option(help="Code ou préfixe unique (temperature).")],
    since: Annotated[str, typer.Option(help="Fenêtre glissante jusqu'à maintenant (30d, 12h).")],
    replicats: Annotated[
        int, typer.Option(min=0, help="Réplicats bootstrap des IC 95 % (≥ 200 ; 0 : sans IC).")
    ] = 1000,
    graine: Annotated[int, typer.Option(help="Graine du bootstrap (reproductibilité).")] = 141,
    plancher: Annotated[
        float | None,
        typer.Option(
            min=0.0,
            help="Remplace le plancher d'incertitude lu en base (unité de la variable).",
        ),
    ] = None,
) -> None:
    """Rapport texte MAE/ME/RMSE par source et échéance, sur l'intersection des valid_time.

    Avec IC 95 % par bootstrap circulaire par blocs et différences appariées entre sources.
    Le plancher d'incertitude est lu en base (#168) ; `--plancher` le remplace.
    """
    import dataclasses
    from datetime import UTC, datetime

    from wsb.db import create_engine_utc
    from wsb.pipeline import (
        bootstrap,
        precipitations,
        rapport,
        selection_hebdo,
        selection_pluie,
        selections,
    )

    if 0 < replicats < bootstrap.REPLICATS_MIN:
        raise typer.BadParameter(
            f"au moins {bootstrap.REPLICATS_MIN} réplicats (ou 0 : sans IC)",
            param_hint="--replicats",
        )
    try:
        duree = rapport.parser_duree(since)
    except ValueError as e:
        raise typer.BadParameter(str(e), param_hint="--since") from None
    fin = datetime.now(UTC)
    debut = fin - duree
    engine = create_engine_utc()
    try:
        with engine.connect() as conn:
            try:
                var_id, code, circulaire = rapport.resoudre_variable(conn, variable)
            except ValueError as e:
                raise typer.BadParameter(str(e), param_hint="--variable") from None
            lignes = rapport.charger_lignes(conn, var_id, debut, fin, circulaire=circulaire)
            sans_date = rapport.stations_sans_mise_en_service(conn)
            modeles = rapport.modeles_sources(conn)
            en_base = rapport.plancher_applicable(
                conn, var_id, {li.location_id for li in lignes}, debut, fin
            )
            # La pluie est décidée à l'ETS (#257), sous son propre algorithme.
            algorithme = (
                selection_pluie.ALGORITHME
                if code == precipitations.VARIABLE
                else selection_hebdo.ALGORITHME
            )
            decisions = selections.dernieres_decisions(
                conn, variable_id=var_id, algorithm_version=algorithme
            )
            sources = selection_hebdo.journal_noms(conn)
    finally:
        engine.dispose()
    if plancher is not None:
        valeur, origine = plancher, "option --plancher"
    else:
        valeur, origine = (en_base or 0.0), "lu en base"
    incertitude = (
        rapport.construire_incertitude(lignes, replicats=replicats, graine=graine, plancher=valeur)
        if replicats > 0
        else None
    )
    if incertitude is not None:
        incertitude = dataclasses.replace(incertitude, origine_plancher=origine)
    typer.echo(
        rapport.formater(
            rapport.construire_rapport(lignes), code, debut, fin, incertitude, sans_date, modeles
        )
    )
    # Décisions journalisées par le job hebdomadaire (#202) : fenêtres 90 j et cumul, pas
    # la fenêtre `--since` du rapport ci-dessus.
    typer.echo(selection_hebdo.formater_decisions(decisions, code, sources))


@app.command("derive-rebaser")
def derive_rebaser(
    station: Annotated[str, typer.Option(help="Code de la station (ex. sta-01).")],
    variable: Annotated[str, typer.Option(help="Variable surveillée (ex. temperature_2m).")],
    depuis: Annotated[str, typer.Option(help="Jour UTC YYYY-MM-DD de reprise de la surveillance.")],
    motif: Annotated[str, typer.Option(help="Raison : capteur remplacé, station déplacée…")],
) -> None:
    """Relance la surveillance SENSOR_DRIFT à partir d'un jour UTC (#237).

    Décision humaine journalisée en ajout seul (`rebasages_derive`) : la référence du CUSUM
    repart de ce jour, et les flags d'un épisode antérieur n'excluent plus les heures suivantes.
    """
    from datetime import UTC, date, datetime

    from sqlalchemy.exc import IntegrityError

    from wsb.db import create_engine_utc
    from wsb.pipeline import qc

    try:
        jour = date.fromisoformat(depuis)
    except ValueError:
        raise typer.BadParameter("Jour attendu : YYYY-MM-DD", param_hint="--depuis") from None
    engine = create_engine_utc()
    try:
        with engine.begin() as conn:
            message = qc.enregistrer_rebasage(
                conn, station, variable, jour, motif, datetime.now(UTC)
            )
    except ValueError as e:
        raise typer.BadParameter(str(e)) from None
    except IntegrityError:
        # Même décision enregistrée en parallèle : la contrainte unique tranche.
        raise typer.BadParameter(f"rebasage déjà enregistré au {jour}") from None
    finally:
        engine.dispose()
    typer.echo(message)


@app.command("sortie-phase2")
def sortie_phase2() -> None:
    """Critère de sortie de la phase 2 (#211) : une conclusion défendable avec IC sur ≥ 3 mois.

    Lit les décisions du job hebdomadaire et les dates de mise en service ; dit si le critère
    est atteint et, sinon, ce qui manque à chaque cellule (durée, N, IC chevauchants).
    """
    from datetime import UTC, datetime

    from wsb.db import create_engine_utc
    from wsb.pipeline import sortie_phase2 as sp2

    engine = create_engine_utc()
    try:
        with engine.connect() as conn:
            bilan, noms = sp2.charger(conn, datetime.now(UTC))
    finally:
        engine.dispose()
    typer.echo(sp2.formater(bilan, noms))


@app.command()
def precip(
    since: Annotated[str, typer.Option(help="Fenêtre glissante jusqu'à maintenant (30d, 12h).")],
    brier: Annotated[
        bool,
        typer.Option(
            "--brier",
            help="Brier, IC et fiabilité de la probabilité multi-modèles (à la place des tables).",
        ),
    ] = False,
    selection: Annotated[
        bool,
        typer.Option(
            "--selection",
            help="Sélection de source par ETS apparié à 0,2 mm (à la place des tables).",
        ),
    ] = False,
) -> None:
    """Tables de contingence et POD/FAR/CSI/ETS des précipitations par seuil."""
    from datetime import UTC, datetime

    from wsb.db import create_engine_utc
    from wsb.pipeline import multimodeles, precipitations, rapport, selection_pluie

    if brier and selection:
        raise typer.BadParameter("--brier et --selection s'excluent", param_hint="--selection")
    try:
        duree = rapport.parser_duree(since)
    except ValueError as e:
        raise typer.BadParameter(str(e), param_hint="--since") from None
    fin = datetime.now(UTC)
    debut = fin - duree
    engine = create_engine_utc()
    try:
        with engine.connect() as conn:
            lignes = precipitations.charger_lignes(conn, debut, fin)
            lignes_modeles = multimodeles.charger_lignes_modeles(conn, debut, fin) if brier else []
            modeles = rapport.modeles_sources(conn) if selection else {}
    finally:
        engine.dispose()
    if selection:
        decisions = selection_pluie.selectionner(lignes, modeles)
        typer.echo(selection_pluie.formater(decisions, debut, fin))
        return
    if not brier:
        typer.echo(precipitations.formater(precipitations.construire(lignes), debut, fin))
        return
    probas, ensembles = multimodeles.probabilites(lignes_modeles)
    cellules, exclusions = precipitations.construire_brier(
        probas, precipitations.sources_presentes(lignes)
    )
    comparaisons = precipitations.comparer_brier(probas)
    typer.echo(multimodeles.formater(cellules, exclusions, ensembles, debut, fin, comparaisons))


@app.command()
def skill(
    variable: Annotated[str, typer.Option(help="Code ou préfixe unique (temperature).")],
    since: Annotated[str, typer.Option(help="Fenêtre glissante jusqu'à maintenant (30d, 12h).")],
) -> None:
    """Skill score MAE/RMSE face à la persistance, par source, station et échéance."""
    from datetime import UTC, datetime

    from wsb.db import create_engine_utc
    from wsb.pipeline import rapport
    from wsb.pipeline import skill as sk

    try:
        duree = rapport.parser_duree(since)
    except ValueError as e:
        raise typer.BadParameter(str(e), param_hint="--since") from None
    fin = datetime.now(UTC)
    debut = fin - duree
    engine = create_engine_utc()
    try:
        with engine.connect() as conn:
            try:
                var_id, code, circulaire = rapport.resoudre_variable(conn, variable)
            except ValueError as e:
                raise typer.BadParameter(str(e), param_hint="--variable") from None
            if sk.skill_mae_interdit(code):
                raise typer.BadParameter(
                    f"{code} : skill score MAE/RMSE interdit, utiliser les scores catégoriels",
                    param_hint="--variable",
                )
            lignes, exclues = sk.charger_persistance(
                conn, var_id, debut, fin, circulaire=circulaire
            )
    finally:
        engine.dispose()
    typer.echo(sk.formater(sk.construire_cellules(lignes), code, debut, fin, exclues))


@app.command()
def job(
    nom: Annotated[
        str,
        typer.Argument(
            help=(
                "collecte | normalisation | quotidien | completude | alertes | station-wu"
                " | voisines | selections"
            )
        ),
    ],
) -> None:
    """Job planifié (#65), sous verrou, avec statut journalisé dans `job_runs`."""
    from wsb.db import create_engine_utc
    from wsb.ordonnancement import JOBS, lancer

    if nom not in JOBS:
        raise typer.BadParameter(f"job inconnu : {nom}", param_hint="NOM")
    engine = create_engine_utc()
    try:
        typer.echo(f"{nom} : {lancer(nom, engine)}")
    finally:
        engine.dispose()


@app.command("ingest-climate-normals")
def ingest_climate_normals(
    config_dir: Annotated[Path, typer.Option(help="Dossier des stations à charger.")] = CONFIG_DIR,
) -> None:
    """Charge les normales ECCC 1991-2020 pour les stations configurées (après seed)."""
    from wsb.climatologie import ingerer
    from wsb.db import create_engine_utc
    from wsb.providers.base import make_client
    from wsb.referentiel import load_referentiel

    ref = load_referentiel(config_dir)
    engine = create_engine_utc()
    try:
        with make_client(60) as client:
            count = ingerer(engine, ref, client)
    finally:
        engine.dispose()
    typer.echo(f"{count} normales mensuelles insérées ({len(ref.stations)} stations configurées)")


@app.command("station-wu")
def station_wu(
    station: Annotated[
        str, typer.Option(help="Code de la station dans le référentiel.")
    ] = "sta-01",
) -> None:
    """Archive les observations PWS Weather Underground et rattrape les jours manqués."""
    import httpx

    from wsb.db import create_engine_utc
    from wsb.providers.base import FetchError, SecretError
    from wsb.station.wu_pws import collecter, configuration

    try:
        configuration()
        engine = create_engine_utc()
        try:
            with httpx.Client(timeout=30.0) as client:
                bilan = collecter(engine, client, station)
        finally:
            engine.dispose()
    except (FetchError, SecretError) as erreur:
        typer.echo(str(erreur), err=True)
        raise typer.Exit(1) from None
    typer.echo(
        f"{bilan.appels} appels, {bilan.nouveaux} nouveaux payloads ; "
        + ", ".join(f"HTTP {statut}: {n}" for statut, n in sorted(bilan.statuts.items()))
    )


@app.command("restauration-verifier")
def restauration_verifier(
    restaurees: Annotated[Path, typer.Option(help="Comptes `schema.table N` restaurés.")],
    vivantes: Annotated[Path, typer.Option(help="Comptes `schema.table N` de la base vivante.")],
    revision_restauree: Annotated[str, typer.Option(help="Révision Alembic restaurée.")],
    revision_vivante: Annotated[str, typer.Option(help="Révision Alembic vivante.")],
    tolerance: Annotated[float, typer.Option(min=0.0, help="Écart relatif toléré.")] = 0.05,
    fichiers_restaures: Annotated[
        int | None, typer.Option(min=0, help="Nombre de fichiers bruts restaurés.")
    ] = None,
    fichiers_vivants: Annotated[
        int | None, typer.Option(min=0, help="Nombre de fichiers bruts vivants.")
    ] = None,
) -> None:
    """Compare la base restaurée à la base vivante (#213) ; sortie 1 s'il y a un écart."""
    from wsb.restauration import lire_comptes, verifier, verifier_fichiers_bruts

    if (fichiers_restaures is None) != (fichiers_vivants is None):
        raise typer.BadParameter(
            "--fichiers-restaures et --fichiers-vivants doivent être fournis ensemble"
        )
    try:
        ecarts = verifier(
            lire_comptes(restaurees.read_text(encoding="utf-8")),
            lire_comptes(vivantes.read_text(encoding="utf-8")),
            revision_restauree,
            revision_vivante,
            tolerance,
        )
        if fichiers_restaures is not None and fichiers_vivants is not None:
            ecarts.extend(verifier_fichiers_bruts(fichiers_restaures, fichiers_vivants, tolerance))
    except (OSError, ValueError) as erreur:
        typer.echo(f"lecture impossible : {erreur}", err=True)
        raise typer.Exit(1) from None
    if ecarts:
        for ecart in ecarts:
            typer.echo(f"ECART {ecart}", err=True)
        raise typer.Exit(1)
    typer.echo("OK base restaurée conforme à la base vivante")


@app.command("restauration-instantane")
def restauration_instantane(
    fichier: Annotated[Path, typer.Argument(help="Sortie JSON de `restic snapshots --json`.")],
    age_max_h: Annotated[
        float, typer.Option(min=0.0, help="Âge maximal autorisé de l'instantané (heures).")
    ] = 30.0,
) -> None:
    """Vérifie que l'instantané restic a au plus `age_max_h` heures (#234)."""
    from wsb.restauration import verifier_age_instantane

    try:
        ecarts = verifier_age_instantane(fichier.read_text(encoding="utf-8"), age_max_h=age_max_h)
    except (OSError, ValueError) as erreur:
        typer.echo(f"lecture impossible : {erreur}", err=True)
        raise typer.Exit(1) from None
    if ecarts:
        for ecart in ecarts:
            typer.echo(f"ECART {ecart}", err=True)
        raise typer.Exit(1)
    typer.echo("OK âge de l'instantané conforme")


@app.command("restauration-alerte")
def restauration_alerte(motif: Annotated[str, typer.Argument(help="Motif de l'échec.")]) -> None:
    """Alerte Discord d'un test de restauration en échec (#213), sans afficher le webhook."""
    from wsb.alertes import envoi_discord

    try:
        envoi_discord()([f"Test de restauration des sauvegardes en échec : {motif}"])
    except RuntimeError as erreur:
        typer.echo(f"alerte non envoyée : {erreur}", err=True)
        raise typer.Exit(1) from None
    typer.echo("alerte envoyée")
