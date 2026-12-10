"""Alertes de monitoring (#67), envoyées sur un webhook Discord.

Une alerte par condition tant qu'elle persiste : un épisode est ouvert dans `alerts` au premier
constat, puis soldé, avec un message de rétablissement, quand la condition disparaît.
"""

import os
from collections.abc import Callable
from datetime import datetime, timedelta
from pathlib import Path

import httpx
from sqlalchemy import Connection, insert, select, text, update

from wsb.completude import bilan_journalier
from wsb.pipeline import horloge, qc
from wsb.providers.base import make_client
from wsb.schema import alerts

WEBHOOK_ENV = "WSB_DISCORD_WEBHOOK_URL"
STATION_MUETTE = timedelta(minutes=15)
STATION_WU_MUETTE = timedelta(hours=1)
COMPLETUDE_MIN = 95.0
QUOTA_MAX = 0.8
# Même seuil que `deploy/backup/check-backup.sh` (#66).
SAUVEGARDE_MAX = timedelta(hours=26)
DISCORD_MAX = 2000
# SENSOR_DRIFT (#170) : une dérive est « en cours » tant que des heures flaggées datent de moins
# de 7 jours ; le QC n'évalue un jour qu'après la consolidation des voisines (~3 jours).
DERIVE_RECENTE = timedelta(days=7)

Envoi = Callable[[list[str]], None]


def _stations_muettes(conn: Connection, maintenant: datetime) -> dict[str, str]:
    lignes = conn.execute(
        text("""
            SELECT s.code,
                   (SELECT max(r.fetched_at) FROM raw_payloads r
                    WHERE r.source = 'station:' || s.code AND r.quarantine_reason IS NULL
                      AND r.fetched_at <= :maintenant) AS poussee,
                   (SELECT max(r.fetched_at) FROM raw_payloads r
                    WHERE r.source = 'wu-pws/' || s.code AND r.quarantine_reason IS NULL
                      AND r.http_status = 200 AND r.fetched_at <= :maintenant) AS wu
            FROM stations s
            WHERE s.active AND (s.commissioned_on IS NULL OR s.commissioned_on <= :jour)
        """),
        {"maintenant": maintenant, "jour": maintenant.date()},
    )
    alertes = {}
    for code, poussee, wu in lignes:
        if (poussee is not None and maintenant - poussee <= STATION_MUETTE) or (
            wu is not None and maintenant - wu <= STATION_WU_MUETTE
        ):
            continue
        derniere = max((d for d in (poussee, wu) if d is not None), default=None)
        reception = "jamais" if derniere is None else f"{derniere:%Y-%m-%d %H:%M} UTC"
        alertes[f"station_muette:{code}"] = (
            f"Station {code} muette : dernière réception valide {reception}"
        )
    return alertes


def _completude(conn: Connection, maintenant: datetime) -> dict[str, str]:
    jour = maintenant.date() - timedelta(days=1)
    return {
        f"completude:{b['type']}:{b['source']}:{b['lieu'] or ''}": (
            f"Complétude {jour} UTC de {b['source']}"
            + (f" à {b['lieu']}" if b["lieu"] else "")
            + f" : {b['pourcentage']:.1f} % (< {COMPLETUDE_MIN:g} %)"
        )
        for b in bilan_journalier(conn, jour)
        if b["pourcentage"] < COMPLETUDE_MIN
    }


def _jobs_en_echec(conn: Connection) -> dict[str, str]:
    lignes = conn.execute(
        text("""
            SELECT DISTINCT ON (job) job, status, finished_at, detail FROM job_runs
            WHERE status IN ('succes', 'echec') ORDER BY job, started_at DESC, id DESC
        """)
    )
    return {
        f"job:{job}": f"Job {job} en échec ({detail}) à {fin:%Y-%m-%d %H:%M} UTC"
        for job, statut, fin, detail in lignes
        if statut == "echec"
    }


def _quotas(conn: Connection, maintenant: datetime) -> dict[str, str]:
    heure = maintenant.replace(minute=0, second=0, microsecond=0)
    jour = heure.replace(hour=0)
    mois = jour.replace(day=1)
    lignes = conn.execute(
        text("""
            SELECT p.code, p.quota,
                   count(c.id) FILTER (WHERE c.called_at >= :heure) AS par_heure,
                   count(c.id) FILTER (WHERE c.called_at >= :jour) AS par_jour,
                   count(c.id) AS par_mois
            FROM providers p
            LEFT JOIN provider_calls c ON c.provider_id = p.id
                AND c.called_at >= :mois AND c.called_at <= :maintenant
            WHERE p.active
            GROUP BY p.id, p.code, p.quota
        """),
        {"heure": heure, "jour": jour, "mois": mois, "maintenant": maintenant},
    ).mappings()
    alertes = {}
    for ligne in lignes:
        for periode in ("par_heure", "par_jour", "par_mois"):
            limite = ligne["quota"].get(periode)
            if limite and ligne[periode] > QUOTA_MAX * limite:
                alertes[f"quota:{ligne['code']}:{periode}"] = (
                    f"Quota {ligne['code']} {periode.replace('_', ' ')} : "
                    f"{ligne[periode]}/{limite} appels (> {QUOTA_MAX:.0%})"
                )
    return alertes


def _derives(conn: Connection, maintenant: datetime) -> dict[str, str]:
    """Une alerte par épisode de dérive (station, variable, début) ayant des heures récentes."""
    lignes = conn.execute(
        text("""
            SELECT s.code AS station, v.code AS variable, v.unit AS unite,
                   e.details->>'debut_derive' AS debut,
                   (array_agg((e.details->>'ecart_detection')::float8 ORDER BY e.id))[1] AS ecart
            FROM qc_events e
            JOIN stations s ON s.id = e.station_id
            JOIN variables v ON v.id = e.variable_id
            WHERE e.flag = 'SENSOR_DRIFT' AND e.algorithm_version = :version
              AND e.window_end <= :maintenant
              -- Épisode clos par un rebasage humain (#237) : plus d'alerte.
              AND NOT EXISTS (
                  SELECT FROM rebasages_derive r
                  WHERE r.station_id = e.station_id AND r.variable_id = e.variable_id
                    AND (e.details->>'debut_derive')::date <= r.depuis
                    AND r.depuis <= CAST(
                        CAST(:maintenant AS timestamptz) AT TIME ZONE 'UTC' AS date
                    )
              )
            GROUP BY s.code, v.code, v.unit, e.details->>'debut_derive'
            HAVING max(e.window_end) >= :depuis
        """),
        {
            "version": qc.ALGORITHME,
            "maintenant": maintenant,
            "depuis": maintenant - DERIVE_RECENTE,
        },
    )
    return {
        f"derive:{station}:{variable}:{debut}": (
            f"Dérive du capteur {station} ({variable}) depuis le {debut} UTC : "
            f"écart {ecart:+.1f} {unite} avec les stations voisines, heures exclues des scores"
        )
        for station, variable, unite, debut, ecart in lignes
    }


def _horloges(conn: Connection, maintenant: datetime) -> dict[str, str]:
    """Dérive d'horloge des stations lues par l'API WU, sur les 24 dernières heures (#212)."""
    codes = conn.execute(
        text("""
            SELECT s.code FROM stations s
            WHERE s.active AND (s.commissioned_on IS NULL OR s.commissioned_on <= :jour)
            ORDER BY s.code
        """),
        {"jour": maintenant.date()},
    ).scalars()
    marge = horloge.seuil()
    alertes = {}
    for code in codes:
        mesures = horloge.ecarts(conn, code, maintenant - horloge.FENETRE, maintenant)
        derive = horloge.evaluer(mesures, marge)
        if derive is not None:
            alertes[f"horloge:{code}"] = f"Horloge de la station {code} : {horloge.decrire(derive)}"
    return alertes


def _sauvegarde(temoin: Path, maintenant: datetime) -> dict[str, str]:
    try:
        texte = temoin.read_text().strip()
        if not texte.endswith("Z"):
            raise ValueError(texte)
        derniere = datetime.strptime(texte, "%Y-%m-%dT%H:%M:%S%z")
    except (OSError, ValueError):
        return {"sauvegarde": f"Sauvegarde absente : témoin {temoin} illisible ou manquant"}
    age = maintenant - derniere
    if timedelta(0) <= age <= SAUVEGARDE_MAX:
        return {}
    return {"sauvegarde": f"Sauvegarde absente : dernière réussite {derniere:%Y-%m-%d %H:%M} UTC"}


def temoin_sauvegarde() -> Path:
    """Témoin écrit par `deploy/backup/backup.sh` à chaque réussite."""
    return Path(os.environ.get("WSB_BACKUP_STATE_DIR", "/var/lib/wsb-backup")) / "last-success"


def conditions(conn: Connection, maintenant: datetime, temoin: Path) -> dict[str, str]:
    """Conditions d'alerte présentes à `maintenant` (UTC) : clé stable → message."""
    if maintenant.utcoffset() != timedelta(0):
        raise ValueError("maintenant doit être en UTC")
    return (
        _stations_muettes(conn, maintenant)
        | _completude(conn, maintenant)
        | _jobs_en_echec(conn)
        | _quotas(conn, maintenant)
        | _derives(conn, maintenant)
        | _horloges(conn, maintenant)
        | _sauvegarde(temoin, maintenant)
    )


def controler(conn: Connection, maintenant: datetime, envoi: Envoi, temoin: Path) -> str:
    """Envoie les nouvelles alertes et les rétablissements, puis met `alerts` à jour.

    L'envoi précède l'écriture : un envoi en échec laisse l'état intact et sera retenté.
    """
    actuelles = conditions(conn, maintenant, temoin)
    ouvertes = dict(
        conn.execute(select(alerts.c.cle, alerts.c.message).where(alerts.c.resolved_at.is_(None)))
        .tuples()
        .all()
    )
    nouvelles = sorted(set(actuelles) - set(ouvertes))
    retablies = sorted(set(ouvertes) - set(actuelles))
    lignes = [f"🚨 {actuelles[c]}" for c in nouvelles]
    lignes += [f"✅ Rétabli : {ouvertes[c]}" for c in retablies]
    if lignes:
        envoi(lignes)
    if nouvelles:
        conn.execute(
            insert(alerts),
            [{"cle": c, "message": actuelles[c], "opened_at": maintenant} for c in nouvelles],
        )
    if retablies:
        conn.execute(
            update(alerts)
            .where(alerts.c.cle.in_(retablies), alerts.c.resolved_at.is_(None))
            .values(resolved_at=maintenant)
        )
    return f"{len(actuelles)} actives, {len(nouvelles)} nouvelles, {len(retablies)} rétablies"


def _messages(lignes: list[str]) -> list[str]:
    messages: list[str] = []
    for ligne in lignes:
        ligne = ligne[:DISCORD_MAX]
        if messages and len(messages[-1]) + 1 + len(ligne) <= DISCORD_MAX:
            messages[-1] += "\n" + ligne
        else:
            messages.append(ligne)
    return messages


def envoi_discord(client: httpx.Client | None = None) -> Envoi:
    """Envoi vers le webhook lu dans `WSB_DISCORD_WEBHOOK_URL`, jamais journalisé.

    Les erreurs ne citent que leur type et le statut HTTP : l'URL du webhook est le secret.
    """
    url = os.environ.get(WEBHOOK_ENV, "").strip()
    if not url.startswith("https://"):
        raise RuntimeError(f"variable {WEBHOOK_ENV} absente ou non HTTPS")
    http = client or make_client(timeout_s=10.0)

    def envoyer(lignes: list[str]) -> None:
        for contenu in _messages(lignes):
            try:
                r = http.post(url, json={"content": contenu, "allowed_mentions": {"parse": []}})
                r.raise_for_status()
            except httpx.HTTPStatusError as e:
                raise RuntimeError(f"Discord a répondu {e.response.status_code}") from None
            except httpx.HTTPError as e:
                raise RuntimeError(f"envoi Discord échoué : {type(e).__name__}") from None

    return envoyer
