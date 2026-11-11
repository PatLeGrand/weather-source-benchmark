"""Tampon SQLite local du Pi (décision #30) : append-only, seule `sent_at` est écrite plus tard.

Le contenu d'une ligne ne change jamais ; les triggers le garantissent même face à un
UPDATE ou un DELETE écrit à la main. Les lignes acquittées anciennes sont purgées ici (#44)."""

import sqlite3
import threading
from collections.abc import Iterable
from datetime import datetime
from pathlib import Path
from typing import Literal

from wsb.station.enregistrement import Enregistrement, horodatage

VERSION_SCHEMA = 1

_COLONNES = (
    "id",
    "hash_version",
    "station_id",
    "received_at",
    "clock_synced",
    "monotonic_ns",
    "boot_id",
    "method",
    "path",
    "query",
    "body",
)

_SCHEMA = f"""
CREATE TABLE mesures (
    id           TEXT    PRIMARY KEY,
    hash_version INTEGER NOT NULL,
    station_id   TEXT    NOT NULL,
    received_at  TEXT    NOT NULL,
    clock_synced INTEGER NOT NULL CHECK (clock_synced IN (0, 1)),
    monotonic_ns INTEGER NOT NULL,
    boot_id      TEXT    NOT NULL,
    method       TEXT    NOT NULL,
    path         TEXT    NOT NULL,
    query        TEXT    NOT NULL,
    body         TEXT    NOT NULL,
    sent_at      TEXT
) STRICT;

CREATE INDEX mesures_en_attente ON mesures (received_at) WHERE sent_at IS NULL;

-- Contenu immuable ; `sent_at` passe une seule fois de NULL à une valeur.
CREATE TRIGGER mesures_append_only BEFORE UPDATE ON mesures
WHEN OLD.sent_at IS NOT NULL
  OR {" OR ".join(f"NEW.{c} IS NOT OLD.{c}" for c in _COLONNES)}
BEGIN
    SELECT RAISE(ABORT, 'tampon append-only : seule sent_at peut être écrite, une fois');
END;

-- Un id déjà présent n'est jamais réécrit : neutralise INSERT OR REPLACE, REPLACE et
-- ON CONFLICT DO UPDATE (la ligne est ignorée, comme ON CONFLICT DO NOTHING).
CREATE TRIGGER mesures_sans_remplacement BEFORE INSERT ON mesures
WHEN EXISTS (SELECT 1 FROM mesures WHERE id = NEW.id)
BEGIN
    SELECT RAISE(IGNORE);
END;

-- Une ligne non acquittée par le VPS n'est jamais supprimée.
CREATE TRIGGER mesures_suppression BEFORE DELETE ON mesures
WHEN OLD.sent_at IS NULL
BEGIN
    SELECT RAISE(ABORT, 'ligne non acquittée : suppression interdite');
END;

PRAGMA user_version = {VERSION_SCHEMA};
"""


class TamponError(RuntimeError):
    """Tampon inutilisable (schéma inconnu, base corrompue)."""


class Tampon:
    """Connexion unique protégée par un verrou : les écritures du serveur multi-thread sont
    sérialisées, et chaque insertion est durable quand `inserer` rend la main."""

    def __init__(self, chemin: Path, *, synchronous: Literal["FULL", "NORMAL"] = "FULL") -> None:
        self._verrou = threading.Lock()
        self._cx = sqlite3.connect(chemin, isolation_level=None, check_same_thread=False)
        try:
            self._cx.execute("PRAGMA busy_timeout = 5000")
            mode = self._cx.execute("PRAGMA journal_mode = WAL").fetchone()[0]
            if str(mode).lower() != "wal" and str(chemin) != ":memory:":
                raise TamponError(f"journal_mode WAL refusé ({mode})")
            # FULL par défaut ; NORMAL seulement si la latence mesurée sur le Pi l'impose (#30).
            self._cx.execute(f"PRAGMA synchronous = {synchronous}")
            self._migrer()
        except BaseException:
            self._cx.close()
            raise

    def _migrer(self) -> None:
        version = self._cx.execute("PRAGMA user_version").fetchone()[0]
        if version == 0:
            self._cx.executescript(f"BEGIN IMMEDIATE;{_SCHEMA}COMMIT;")
        elif version != VERSION_SCHEMA:
            raise TamponError(f"schéma du tampon inconnu : version {version}")

    def inserer(self, e: Enregistrement) -> bool:
        """Écrit l'enregistrement s'il est nouveau. Faux si son `id` est déjà dans le tampon
        (2ᵉ et 3ᵉ envois d'une même mesure) : la première réception est conservée."""
        valeurs = (
            e.id,
            e.hash_version,
            e.station_id,
            e.received_at,
            int(e.clock_synced),
            e.monotonic_ns,
            e.boot_id,
            e.method,
            e.path,
            e.query,
            e.body,
        )
        requete = (
            f"INSERT INTO mesures ({', '.join(_COLONNES)}) "
            f"VALUES ({', '.join('?' * len(_COLONNES))}) ON CONFLICT (id) DO NOTHING"
        )
        with self._verrou:
            return self._cx.execute(requete, valeurs).rowcount == 1

    def en_attente(self) -> int:
        """Nombre de lignes non acquittées (indicateur du monitoring, #67)."""
        with self._verrou:
            n: int = self._cx.execute(
                "SELECT count(*) FROM mesures WHERE sent_at IS NULL"
            ).fetchone()[0]
            return n

    def a_envoyer(self, limite: int) -> list[Enregistrement]:
        """Les `limite` plus anciennes lignes non acquittées."""
        requete = (
            f"SELECT {', '.join(_COLONNES)} FROM mesures WHERE sent_at IS NULL "
            "ORDER BY received_at, id LIMIT ?"
        )
        with self._verrou:
            lignes = self._cx.execute(requete, (limite,)).fetchall()
        return [
            Enregistrement(
                id=r[0],
                hash_version=r[1],
                station_id=r[2],
                received_at=r[3],
                clock_synced=bool(r[4]),
                monotonic_ns=r[5],
                boot_id=r[6],
                method=r[7],
                path=r[8],
                query=r[9],
                body=r[10],
            )
            for r in lignes
        ]

    def marquer_envoyes(self, ids: Iterable[str], instant: datetime) -> int:
        """Date l'accusé des lignes données, sans jamais écraser un `sent_at` existant."""
        quand = horodatage(instant)
        with self._verrou:
            self._cx.execute("BEGIN IMMEDIATE")
            try:
                n = sum(
                    self._cx.execute(
                        "UPDATE mesures SET sent_at = ? WHERE id = ? AND sent_at IS NULL",
                        (quand, i),
                    ).rowcount
                    for i in ids
                )
            except BaseException:
                self._cx.execute("ROLLBACK")
                raise
            self._cx.execute("COMMIT")
            return n

    def purger(self, avant: datetime) -> int:
        """Supprime les lignes acquittées avant `avant` ; les non acquittées restent."""
        limite = horodatage(avant)
        with self._verrou:
            return self._cx.execute(
                "DELETE FROM mesures WHERE sent_at IS NOT NULL AND sent_at < ?", (limite,)
            ).rowcount

    def fermer(self) -> None:
        with self._verrou:
            self._cx.close()
