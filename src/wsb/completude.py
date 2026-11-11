"""Complétude journalière d'ingestion, calculée sans modifier les archives."""

from datetime import UTC, date, datetime, timedelta
from typing import Any

from sqlalchemy import Connection, text


def bilan_journalier(conn: Connection, jour: date) -> list[dict[str, Any]]:
    """Compte les réceptions station et les créneaux de snapshots couverts en UTC.

    Journée entière : 86400 / 78 réceptions station attendues. Un snapshot HTTP 200
    hors quarantaine couvre son créneau de cadence, même si plusieurs blobs le composent.
    Les appels HTTP sont affichés séparément : ce ne sont pas des snapshots.
    """
    debut = datetime.combine(jour, datetime.min.time(), UTC)
    fin = debut + timedelta(days=1)
    requete = text("""
        SELECT 'station' AS type, s.code AS source, NULL::text AS lieu,
               count(r.id) AS recus, 86400.0 / 78 AS attendus,
               (SELECT max(x.fetched_at) FROM raw_payloads x
                WHERE x.source = 'station:' || s.code AND x.fetched_at < :fin
                  AND x.quarantine_reason IS NULL)
                   AS derniere_reception,
               NULL::bigint AS appels
        FROM stations s
        LEFT JOIN raw_payloads r ON r.source = 'station:' || s.code
            AND r.fetched_at >= :debut AND r.fetched_at < :fin
            AND r.http_status = 200 AND r.quarantine_reason IS NULL
        WHERE s.active AND (s.commissioned_on IS NULL OR s.commissioned_on <= :jour)
        GROUP BY s.id, s.code
        UNION ALL
        SELECT 'fournisseur', p.code || '/' || m.code, l.code,
               count(DISTINCT floor(extract(epoch FROM (r.fetched_at - :debut))
                                    / (m.snapshot_every_h * 3600.0))),
               ceil(24.0 / m.snapshot_every_h), NULL::timestamptz,
               (SELECT count(*) FROM provider_calls c WHERE c.provider_id = p.id
                AND c.called_at >= :debut AND c.called_at < :fin)
        FROM provider_models m
        JOIN providers p ON p.id = m.provider_id AND p.active
        CROSS JOIN locations l
        LEFT JOIN raw_payloads r ON r.source = p.code || '/' || m.code
            AND r.location = l.code AND r.fetched_at >= :debut AND r.fetched_at < :fin
            AND r.http_status = 200 AND r.quarantine_reason IS NULL
        WHERE m.active AND l.active
        GROUP BY p.id, p.code, m.id, m.code, m.snapshot_every_h, l.code
        ORDER BY type, source, lieu
    """)
    resultats = []
    for ligne in conn.execute(requete, {"debut": debut, "fin": fin, "jour": jour}).mappings():
        bilan = dict(ligne)
        bilan["pourcentage"] = min(100.0, 100 * float(bilan["recus"]) / float(bilan["attendus"]))
        resultats.append(bilan)
    return resultats
