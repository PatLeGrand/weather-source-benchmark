"""Tampon SQLite du Pi : append-only, dédoublonnage par id, seule `sent_at` s'écrit (#30)."""

import sqlite3
from dataclasses import replace
from datetime import UTC, datetime, timedelta, timezone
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


EST = timezone(timedelta(hours=-5))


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


def _t(jour: int, heure: int = 0) -> datetime:
    return datetime(2026, 11, jour, heure, tzinfo=UTC)


def _remplir(t: Tampon, n: int) -> list[Enregistrement]:
    lignes = [
        replace(E, id=f"{i:064x}", received_at=f"2026-11-01T00:00:{n - i:02d}.000000Z")
        for i in range(n)
    ]
    for e in lignes:
        t.inserer(e)
    return lignes


def test_a_envoyer_ordre_limite_et_exclusion(chemin: Path) -> None:
    t = Tampon(chemin)
    lignes = _remplir(t, 4)
    attendu = sorted(lignes, key=lambda e: e.received_at)
    assert t.a_envoyer(10) == attendu
    assert t.a_envoyer(2) == attendu[:2]
    t.marquer_envoyes([attendu[0].id], _t(2))
    assert t.a_envoyer(10) == attendu[1:]


def test_marquer_envoyes_ecrase_jamais(chemin: Path) -> None:
    t = Tampon(chemin)
    a, b = _remplir(t, 2)
    assert t.marquer_envoyes([a.id, "inconnu"], _t(2)) == 1
    assert t.marquer_envoyes([a.id, b.id], _t(3)) == 1
    t.fermer()
    rows = sqlite3.connect(chemin).execute("SELECT id, sent_at FROM mesures ORDER BY id").fetchall()
    assert rows == [(a.id, "2026-11-02T00:00:00.000000Z"), (b.id, "2026-11-03T00:00:00.000000Z")]


NON_UTC = [datetime(2026, 11, 2), datetime(2026, 11, 2, tzinfo=EST)]  # noqa: DTZ001


@pytest.mark.parametrize("instant", NON_UTC)
def test_instant_non_utc_refuse(chemin: Path, instant: datetime) -> None:
    t = Tampon(chemin)
    (a,) = _remplir(t, 1)
    with pytest.raises(ValueError):
        t.marquer_envoyes([a.id], instant)
    with pytest.raises(ValueError):
        t.purger(instant)
    assert t.en_attente() == 1


def test_purger(chemin: Path) -> None:
    t = Tampon(chemin)
    vieille, recente, en_attente = _remplir(t, 3)
    t.marquer_envoyes([vieille.id], _t(1))
    t.marquer_envoyes([recente.id], _t(20))
    assert t.purger(_t(10)) == 1
    t.fermer()
    ids = {r[0] for r in sqlite3.connect(chemin).execute("SELECT id FROM mesures")}
    assert ids == {recente.id, en_attente.id}
