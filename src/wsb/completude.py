"""Complétude journalière d'ingestion, calculée sans modifier les archives.

Station : on compte la source réellement normalisée (`observations.source_station`, #158).
- Console (`station:<code>`) : réceptions HTTP 200 hors quarantaine, 86400 / 78 attendues.
- API PWS de WU (`wu-pws/<code>`) : relevés 5 min distincts dont `obsTimeUtc` tombe dans la
  journée UTC, 288 attendus. Un relevé compte dès qu'une réponse archivée le contient, même
  arrivée plus tard par `history/all` ; un relevé trop proche de son `fetched_at` (intervalle
  possiblement ouvert) est ignoré, comme à la normalisation. Un blob illisible est ignoré :
  ses relevés manquent au compte, sans faire tomber `wsb status` ni les alertes. La source est
  celle de la normalisation, non datée : dès qu'une réponse PWS existe, tous les jours sont
  comptés sur `wu-pws/<code>`.
Fournisseurs : un snapshot HTTP 200 hors quarantaine couvre son créneau de cadence, même si
plusieurs blobs le composent. Les appels HTTP sont affichés séparément : ce ne sont pas des
snapshots.

Stockage (#180) : `stocker_jour` copie ces bilans dans `completude_journaliere`, lue par Grafana
(`grafana.completude`) ; aucune autre formule n'existe. Le job `completude` recalcule chaque
jour les `JOURS_RECALCULES` dernières journées UTC closes, `wsb completude` une période.
"""

from collections.abc import Iterable, Iterator
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from typing import Any

from sqlalchemy import Connection, Engine, delete, func, insert, select, text

from wsb.pipeline.observations import echantillons_wu, source_station
from wsb.schema import completude_journaliere, raw_payloads

CONSOLE_ATTENDUS = 86400 / 78
WU_ATTENDUS = 288  # un relevé toutes les 5 min
# `history/all` peut compléter un jour jusqu'à 7 jours locaux plus tard (`wu_pws`).
WU_RATTRAPAGE = timedelta(days=8)
# Le bilan du jour J lit les réponses archivées jusqu'à J + 1 + `WU_RATTRAPAGE` : recalculer
# J-1 à J-9 chaque jour fige la valeur finale de chaque journée.
JOURS_RECALCULES = WU_RATTRAPAGE.days + 1

_STATIONS = text("""
    SELECT s.code FROM stations s
    WHERE s.active AND (s.commissioned_on IS NULL OR s.commissioned_on <= :jour)
    ORDER BY s.code
""")

_CONSOLE = text("""
    SELECT count(*) FILTER (WHERE r.fetched_at >= :debut AND r.http_status = 200) AS recus,
           max(r.fetched_at) AS derniere_reception
    FROM raw_payloads r
    WHERE r.source = :source AND r.fetched_at < :fin AND r.quarantine_reason IS NULL
""")

_FOURNISSEURS = text("""
    SELECT 'fournisseur' AS type, p.code || '/' || m.code AS source, l.code AS lieu,
           count(DISTINCT floor(extract(epoch FROM (r.fetched_at - :debut))
                                / (m.snapshot_every_h * 3600.0))) AS recus,
           ceil(24.0 / m.snapshot_every_h) AS attendus, NULL::timestamptz AS derniere_reception,
           (SELECT count(*) FROM provider_calls c WHERE c.provider_id = p.id
            AND c.called_at >= :debut AND c.called_at < :fin) AS appels
    FROM provider_models m
    JOIN providers p ON p.id = m.provider_id AND p.active
    CROSS JOIN locations l
    LEFT JOIN raw_payloads r ON r.source = p.code || '/' || m.code
        AND r.location = l.code AND r.fetched_at >= :debut AND r.fetched_at < :fin
        AND r.http_status = 200 AND r.quarantine_reason IS NULL
    WHERE m.active AND l.active
    GROUP BY p.id, p.code, m.id, m.code, m.snapshot_every_h, l.code
    ORDER BY source, lieu
""")


def _station_wu(
    conn: Connection, source: str, debut: datetime, fin: datetime, racine: Path | None
) -> tuple[int, datetime | None]:
    """(relevés 5 min distincts de la journée, dernière réponse 200 avant la fin)."""
    ok = (
        raw_payloads.c.source == source,
        raw_payloads.c.http_status == 200,
        raw_payloads.c.quarantine_reason.is_(None),
    )
    # Un relevé de la journée ne figure que dans une réponse obtenue après lui.
    rows = conn.execute(
        select(raw_payloads.c.id, raw_payloads.c.fetched_at, raw_payloads.c.blob_path).where(
            *ok,
            raw_payloads.c.fetched_at >= debut,
            raw_payloads.c.fetched_at < fin + WU_RATTRAPAGE,
        )
    ).all()
    releves = {
        e.recu
        for e in echantillons_wu(
            [(r.id, r.fetched_at, r.blob_path) for r in rows], racine, blob_illisible_ignore=True
        )
        if debut <= e.recu < fin
    }
    derniere = conn.execute(
        select(func.max(raw_payloads.c.fetched_at)).where(*ok, raw_payloads.c.fetched_at < fin)
    ).scalar_one()
    return len(releves), derniere


def bilan_journalier(
    conn: Connection, jour: date, *, racine: Path | None = None
) -> list[dict[str, Any]]:
    """Complétude de la journée UTC `jour` : stations d'abord, puis fournisseurs."""
    debut = datetime.combine(jour, datetime.min.time(), UTC)
    fin = debut + timedelta(days=1)
    params = {"debut": debut, "fin": fin, "jour": jour}
    bilans: list[dict[str, Any]] = []
    for code in conn.execute(_STATIONS, params).scalars().all():
        source = source_station(conn, code)
        if source.startswith("wu-pws/"):
            recus, derniere = _station_wu(conn, source, debut, fin, racine)
            attendus: float = WU_ATTENDUS
        else:
            ligne = conn.execute(_CONSOLE, {**params, "source": source}).one()
            recus, derniere, attendus = ligne.recus, ligne.derniere_reception, CONSOLE_ATTENDUS
        bilans.append(
            {
                "type": "station",
                "source": source,
                "lieu": None,
                "recus": recus,
                "attendus": attendus,
                "derniere_reception": derniere,
                "appels": None,
            }
        )
    bilans.extend(dict(ligne) for ligne in conn.execute(_FOURNISSEURS, params).mappings())
    for bilan in bilans:
        bilan["pourcentage"] = min(100.0, 100 * float(bilan["recus"]) / float(bilan["attendus"]))
    return bilans


def stocker_jour(conn: Connection, jour: date, *, racine: Path | None = None) -> int:
    """Remplace les bilans stockés de la journée UTC `jour` ; l'appelant committe.

    Idempotent : mêmes archives, mêmes lignes. Une source sortie du référentiel actif disparaît
    du jour recalculé, comme dans `wsb status`. Renvoie le nombre de lignes écrites.
    """
    # Verrou avant le calcul : un rejeu concurrent ne peut pas écraser un bilan plus récent
    # par un calcul fait sur une archive plus ancienne.
    conn.execute(select(func.pg_advisory_xact_lock(func.hashtext("wsb-completude"))))
    bilans = bilan_journalier(conn, jour, racine=racine)
    conn.execute(delete(completude_journaliere).where(completude_journaliere.c.jour == jour))
    if bilans:
        conn.execute(
            insert(completude_journaliere),
            [
                {
                    "jour": jour,
                    "type": b["type"],
                    "source": b["source"],
                    "lieu": b["lieu"],
                    "recus": int(b["recus"]),
                    "attendus": float(b["attendus"]),
                    "pourcentage": b["pourcentage"],
                }
                for b in bilans
            ],
        )
    return len(bilans)


def jours_recalcules(maintenant: datetime) -> Iterator[date]:
    """Journées UTC closes recalculées par le job, de J-1 à J-`JOURS_RECALCULES`."""
    if maintenant.utcoffset() is None:
        raise ValueError("maintenant doit être horodaté avec fuseau (UTC)")
    aujourdhui = maintenant.astimezone(UTC).date()
    return (aujourdhui - timedelta(days=recul) for recul in range(1, JOURS_RECALCULES + 1))


def recalculer(engine: Engine, jours: Iterable[date], *, racine: Path | None = None) -> int:
    """Recalcule et stocke chaque journée, une transaction par jour ; renvoie les lignes."""
    lignes = 0
    for jour in jours:
        with engine.begin() as conn:
            lignes += stocker_jour(conn, jour, racine=racine)
    return lignes
