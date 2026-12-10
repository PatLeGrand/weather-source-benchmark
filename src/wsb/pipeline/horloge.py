"""Dérive de l'horloge de la station vue par l'API PWS de WU (#212, §15.2).

Mesure : pour une réponse `observations/all/1day`, écart = `fetched_at` (horloge du VPS, UTC)
- dernier `obsTimeUtc` de la réponse. Une station à l'heure envoie un relevé toutes les 5 min :
l'écart reste dans [0, `WU_INTERVALLE`], plus la latence de WU. Une horloge en avance donne des
relevés datés du futur (écart négatif) ; une horloge en retard, un écart qui grandit.

On retient une réponse par heure UTC (la dernière), ce qui borne la lecture à 24 blobs par jour,
et la médiane des écarts sur 24 h. Dérive si cette médiane sort de [-seuil,
`WU_INTERVALLE` + seuil]. Seuil : `WSB_HORLOGE_SEUIL_S` (secondes), 120 s par défaut.

Limite : si WU date lui-même les relevés à leur réception, la mesure suit la latence de WU et
non l'horloge de la station. Le chemin console (Pi) a son propre garde : `clock_synced`.

Aucun relevé n'est supprimé ni recalé : le QC pose un flag informatif `CLOCK_DRIFT` sur la
journée UTC (`qc.FLAGS_INFORMATIFS`), et l'alerte `horloge:<station>` part sur Discord.
"""

import json
import logging
import math
import os
import statistics
import zlib
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path

from sqlalchemy import Connection, text

from wsb.archive import lire_blob
from wsb.pipeline.observations import WU_INTERVALLE

SEUIL_ENV = "WSB_HORLOGE_SEUIL_S"
SEUIL_DEFAUT = timedelta(minutes=2)
FENETRE = timedelta(hours=24)
MIN_MESURES = 12  # au moins 12 heures mesurées sur 24
FLAG = "CLOCK_DRIFT"
log = logging.getLogger(__name__)

# Heure UTC explicite : indépendante du fuseau de session.
_REPONSES = text("""
    SELECT DISTINCT ON (date_trunc('hour', r.fetched_at, 'UTC')) r.fetched_at, r.blob_path
    FROM raw_payloads r
    WHERE r.source = :source AND r.http_status = 200 AND r.quarantine_reason IS NULL
      AND r.url LIKE '%observations/all/1day%'
      AND r.fetched_at >= :debut AND r.fetched_at < :fin
    ORDER BY date_trunc('hour', r.fetched_at, 'UTC'), r.fetched_at DESC
""")


@dataclass(frozen=True)
class Derive:
    mediane: timedelta
    n: int
    seuil: timedelta

    @property
    def sens(self) -> str:
        return "en avance" if self.mediane < timedelta(0) else "en retard"


def seuil() -> timedelta:
    """Seuil lu dans `WSB_HORLOGE_SEUIL_S` (secondes, fini, > 0), sinon 120 s.

    Une valeur invalide est journalisée et remplacée par le défaut : une faute de frappe ne doit
    pas arrêter la normalisation ni les autres alertes.
    """
    brut = os.environ.get(SEUIL_ENV, "").strip()
    if not brut:
        return SEUIL_DEFAUT
    try:
        valeur = float(brut)
    except ValueError:
        valeur = math.nan
    if not (math.isfinite(valeur) and 0 < valeur <= 86400):
        defaut = SEUIL_DEFAUT.total_seconds()
        log.warning("%s invalide (%r) : seuil par défaut %s s", SEUIL_ENV, brut, defaut)
        return SEUIL_DEFAUT
    return timedelta(seconds=valeur)


def dernier_releve(corps: bytes) -> datetime | None:
    """Plus récent `obsTimeUtc` d'une réponse `all/1day` ; None si aucun n'est lisible."""
    try:
        releves = json.loads(corps).get("observations") or []
    except (ValueError, AttributeError):
        return None
    instants = []
    for r in releves:
        try:
            t = datetime.strptime(str(r["obsTimeUtc"]), "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=UTC)
        except (KeyError, TypeError, ValueError):
            continue
        instants.append(t)
    return max(instants, default=None)


def ecarts(
    conn: Connection, code: str, debut: datetime, fin: datetime, racine: Path | None = None
) -> list[timedelta]:
    """Écarts réception - dernier relevé, une réponse `all/1day` par heure UTC de [debut, fin[."""
    if debut.utcoffset() != timedelta(0) or fin.utcoffset() != timedelta(0):
        raise ValueError("debut et fin doivent être en UTC")
    sortie = []
    params = {"source": f"wu-pws/{code}", "debut": debut, "fin": fin}
    for recu, chemin in conn.execute(_REPONSES, params):
        try:
            t = dernier_releve(lire_blob(chemin, racine))
        except (OSError, EOFError, zlib.error):
            continue  # blob absent ou tronqué : mesure manquante, pas d'erreur
        if t is not None:
            sortie.append(recu - t)
    return sortie


def evaluer(mesures: list[timedelta], marge: timedelta) -> Derive | None:
    """Dérive si la médiane sort de [-marge, WU_INTERVALLE + marge] ; None sinon ou trop peu."""
    if len(mesures) < MIN_MESURES:
        return None
    mediane = timedelta(seconds=statistics.median(m.total_seconds() for m in mesures))
    if -marge <= mediane <= WU_INTERVALLE + marge:
        return None
    return Derive(mediane, len(mesures), marge)


def decrire(d: Derive) -> str:
    minutes = d.mediane.total_seconds() / 60
    return (
        f"écart médian {minutes:+.1f} min entre réception et dernier relevé sur {d.n} h "
        f"(attendu entre {-d.seuil.total_seconds() / 60:+.0f} et "
        f"{(WU_INTERVALLE + d.seuil).total_seconds() / 60:+.0f} min) : horloge {d.sens} ?"
    )
