"""Tampon SQLite du Pi : append-only, dédoublonnage par id, seule `sent_at` s'écrit (#30)."""

import sqlite3
from dataclasses import replace
from pathlib import Path

import pytest

from wsb.station.enregistrement import Enregistrement
from wsb.station.tampon import Tampon, TamponError

E = Enregistrement(
    id="a" * 64,
    hash_version=1,
    station_id="maison",
    received_at="2026-10-21T16:00:36.123456Z",
    clock_synced=True,
    monotonic_ns=123,
    boot_id="boot",
    method="GET",
    path="/weatherstation/updateweatherstation.php",
    query="ID=TEST01&PASSWORD=***",
    body="",
)


@pytest.fixture
def chemin(tmp_path: Path) -> Path:
    return tmp_path / "tampon.db"


def test_premiere_reception_gardee(chemin: Path) -> None:
    t = Tampon(chemin)
    assert t.inserer(E) is True
    assert t.inserer(replace(E, received_at="2026-10-21T16:00:42.000000Z")) is False
    assert t.en_attente() == 1
    t.fermer()
    row = sqlite3.connect(chemin).execute("SELECT received_at, sent_at FROM mesures").fetchone()
    assert row == (E.received_at, None)


def test_wal_et_persistance(chemin: Path) -> None:
    Tampon(chemin).inserer(E)
    t = Tampon(chemin)
    assert t.en_attente() == 1
    assert t._cx.execute("PRAGMA journal_mode").fetchone()[0] == "wal"
    assert t._cx.execute("PRAGMA synchronous").fetchone()[0] == 2  # FULL


def _cx(chemin: Path) -> sqlite3.Connection:
    Tampon(chemin).inserer(E)
    return sqlite3.connect(chemin, isolation_level=None)


@pytest.mark.parametrize(
    "colonne", ["id", "station_id", "received_at", "clock_synced", "query", "body"]
)
def test_contenu_immuable(chemin: Path, colonne: str) -> None:
    cx = _cx(chemin)
    with pytest.raises(sqlite3.IntegrityError, match="append-only"):
        cx.execute(f"UPDATE mesures SET {colonne} = 0")


@pytest.mark.parametrize(
    "requete",
    [
        "INSERT OR REPLACE INTO mesures VALUES ({v})",
        "REPLACE INTO mesures VALUES ({v})",
        "INSERT INTO mesures VALUES ({v}) ON CONFLICT (id) DO UPDATE SET query = 'HACK'",
    ],
)
@pytest.mark.parametrize("acquittee", [False, True])
def test_remplacement_impossible(chemin: Path, requete: str, acquittee: bool) -> None:
    cx = _cx(chemin)
    if acquittee:
        cx.execute("UPDATE mesures SET sent_at = '2026-10-21T17:00:00.000000Z'")
    avant = cx.execute("SELECT * FROM mesures").fetchall()
    valeurs = f"'{E.id}', 1, 'x', 'r', 0, 0, 'b', 'GET', 'p', 'HACK', '', NULL"
    cx.execute(requete.format(v=valeurs))
    assert cx.execute("SELECT * FROM mesures").fetchall() == avant


def test_sent_at_ecrit_une_seule_fois(chemin: Path) -> None:
    cx = _cx(chemin)
    cx.execute("UPDATE mesures SET sent_at = '2026-10-21T17:00:00.000000Z'")
    with pytest.raises(sqlite3.IntegrityError, match="append-only"):
        cx.execute("UPDATE mesures SET sent_at = NULL")


def test_suppression_seulement_apres_accuse(chemin: Path) -> None:
    cx = _cx(chemin)
    with pytest.raises(sqlite3.IntegrityError, match="non acquittée"):
        cx.execute("DELETE FROM mesures")
    cx.execute("UPDATE mesures SET sent_at = '2026-10-21T17:00:00.000000Z'")
    cx.execute("DELETE FROM mesures")


def test_schema_inconnu_refuse(chemin: Path) -> None:
    sqlite3.connect(chemin).execute("PRAGMA user_version = 99")
    with pytest.raises(TamponError, match="99"):
        Tampon(chemin)
