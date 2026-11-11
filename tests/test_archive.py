"""Archive brute (#39) : blob + ligne, idempotence, immuabilité, anti-fuite des clés (#82)."""

import gzip
import hashlib
import json
from dataclasses import asdict
from datetime import UTC, datetime, timedelta, timezone
from pathlib import Path

import pytest
from sqlalchemy import Connection, delete, func, select, text, update
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.exc import DBAPIError

from wsb.archive import Entree, archiver_payload, archiver_station, lire_blob
from wsb.providers.base import RawPayload, SecretError
from wsb.registry import load_registry
from wsb.schema import raw_payloads, variables
from wsb.station.enregistrement import (
    Enregistrement,
    MasquageError,
    enregistrer,
    secret_dans_texte,
)

CLE = "cle-owm-de-test-0123456789"
ENV = {"OWM_API_KEY": CLE}
REGISTRE = load_registry()
URL = "https://api.openweathermap.org/data/2.5/forecast?units=metric&lat=45.5&lon=-73.57&appid=***"
QUAND = datetime(2026, 11, 4, 12, 30, tzinfo=UTC)


def _payload(**kw: object) -> RawPayload:
    champs: dict[str, object] = {
        "source_id": "openweathermap/forecast5",
        "location_id": "sta-test",
        "fetched_at": QUAND,
        "url": URL,
        "http_status": 200,
        "body": b'{"list": []}',
    }
    champs.update(kw)
    return RawPayload.model_validate(champs)


def _fichiers(racine: Path) -> list[Path]:
    return sorted(p for p in racine.rglob("*") if p.is_file())


# --- Sans base -------------------------------------------------------------------------


def test_chemin_du_blob() -> None:
    p = _payload()
    e = Entree(
        sha256=p.sha256,
        hash_version=1,
        source="station:sta-01",
        location=None,
        fetched_at=datetime(2026, 1, 5, 23, 59, tzinfo=UTC),
        url="/weatherstation/updateweatherstation.php?ID=x&PASSWORD=***",
        http_status=200,
        body=b"{}",
    )
    assert str(e.blob_path) == f"station/sta-01/2026/01/05/{p.sha256}.json.gz"


@pytest.mark.parametrize(
    ("champ", "valeur", "message"),
    [
        ("fetched_at", datetime(2026, 11, 4, 8, tzinfo=timezone(timedelta(hours=-4))), "UTC"),
        ("source", "../etc", "source invalide"),
        ("source", "station:STA", "source invalide"),
        ("sha256", "abc", "sha256 invalide"),
        ("http_status", 0, "statut HTTP"),
    ],
)
def test_entree_invalide(champ: str, valeur: object, message: str) -> None:
    champs: dict[str, object] = {
        "sha256": "0" * 64,
        "hash_version": 1,
        "source": "open-meteo/gfs_global",
        "location": "sta-test",
        "fetched_at": QUAND,
        "url": "https://x",
        "http_status": 200,
        "body": b"",
    }
    champs[champ] = valeur
    with pytest.raises(ValueError, match=message):
        Entree(**champs)  # type: ignore[arg-type]


@pytest.mark.parametrize(
    "chemin", ["../secret.json.gz", "a/../../x", "/etc/passwd", r"..\x", "C:/x", "C:x"]
)
def test_lire_blob_refuse_de_sortir_de_l_archive(tmp_path: Path, chemin: str) -> None:
    with pytest.raises(ValueError, match="hors de l'archive"):
        lire_blob(chemin, tmp_path)


# --- Avec base ---------------------------------------------------------------------------


@pytest.mark.db
def test_archive_puis_relit(conn: Connection, tmp_path: Path) -> None:
    p = _payload()
    assert archiver_payload(conn, p, REGISTRE, racine=tmp_path, env=ENV)

    ligne = conn.execute(select(raw_payloads).where(raw_payloads.c.sha256 == p.sha256)).one()
    assert ligne.source == "openweathermap/forecast5"
    assert ligne.location == "sta-test"
    assert ligne.fetched_at == QUAND
    assert ligne.body_bytes == len(p.body)
    assert ligne.quarantine_reason is None
    assert ligne.blob_path == f"openweathermap/forecast5/2026/11/04/{p.sha256}.json.gz"
    assert lire_blob(ligne.blob_path, tmp_path) == p.body
    # Aucun fichier temporaire laissé derrière.
    assert _fichiers(tmp_path) == [tmp_path / ligne.blob_path]


@pytest.mark.db
def test_cle_absente_de_l_url_et_du_blob(conn: Connection, tmp_path: Path) -> None:
    # Critère reporté de #82.
    p = _payload(body=b'{"city": {"name": "Montreal"}, "list": [{"dt": 1}]}')
    archiver_payload(conn, p, REGISTRE, racine=tmp_path, env=ENV)
    url = conn.execute(select(raw_payloads.c.url)).scalar_one()
    assert CLE not in url
    (blob,) = _fichiers(tmp_path)
    assert CLE.encode() not in gzip.decompress(blob.read_bytes())
    assert CLE.encode() not in blob.read_bytes()


@pytest.mark.db
@pytest.mark.parametrize(
    "fuite",
    [
        {"body": f'{{"echo": "{CLE}"}}'.encode()},
        {"url": URL.replace("appid=***", f"appid={CLE}")},
        {"url": URL.replace("appid=***", "APPID=***&appid=x")},
    ],
)
def test_fuite_refusee_sans_rien_ecrire(
    conn: Connection, tmp_path: Path, fuite: dict[str, object]
) -> None:
    with pytest.raises(SecretError):
        archiver_payload(conn, _payload(**fuite), REGISTRE, racine=tmp_path, env=ENV)
    assert conn.execute(select(func.count()).select_from(raw_payloads)).scalar_one() == 0
    assert _fichiers(tmp_path) == []


@pytest.mark.db
def test_meme_payload_deux_fois_une_ligne(conn: Connection, tmp_path: Path) -> None:
    p = _payload()
    assert archiver_payload(conn, p, REGISTRE, racine=tmp_path, env=ENV)
    (blob,) = _fichiers(tmp_path)
    avant = blob.stat().st_mtime_ns
    # Même contenu reçu plus tard (autre jour même) : même sha256, rien n'est réécrit.
    plus_tard = _payload(fetched_at=QUAND + timedelta(days=1))
    assert plus_tard.sha256 == p.sha256
    assert not archiver_payload(conn, plus_tard, REGISTRE, racine=tmp_path, env=ENV)
    assert conn.execute(select(func.count()).select_from(raw_payloads)).scalar_one() == 1
    assert _fichiers(tmp_path) == [blob]
    assert blob.stat().st_mtime_ns == avant


@pytest.mark.db
def test_blob_orphelin_remplace(conn: Connection, tmp_path: Path) -> None:
    # Plantage entre l'écriture du blob et le commit : le rejeu remplace le blob.
    p = _payload()
    orphelin = tmp_path / f"openweathermap/forecast5/2026/11/04/{p.sha256}.json.gz"
    orphelin.parent.mkdir(parents=True)
    orphelin.write_bytes(b"tronque")
    assert archiver_payload(conn, p, REGISTRE, racine=tmp_path, env=ENV)
    assert gzip.decompress(orphelin.read_bytes()) == p.body


@pytest.mark.db
def test_reponse_en_erreur_archivee(conn: Connection, tmp_path: Path) -> None:
    p = _payload(http_status=429, body=b"Too Many Requests")
    assert archiver_payload(conn, p, REGISTRE, racine=tmp_path, env=ENV)
    assert conn.execute(select(raw_payloads.c.http_status)).scalar_one() == 429


@pytest.mark.db
@pytest.mark.parametrize(
    "modification",
    [
        update(raw_payloads).values(url="https://autre"),
        delete(raw_payloads),
        # Les tables normalisées (#40) référencent désormais l'archive : CASCADE permet
        # d'atteindre le trigger plutôt que le refus préalable dû aux clés étrangères.
        text("TRUNCATE raw_payloads CASCADE"),
    ],
    ids=["update", "delete", "truncate"],
)
def test_trigger_refuse_toute_modification(
    conn: Connection, tmp_path: Path, modification: object
) -> None:
    archiver_payload(conn, _payload(), REGISTRE, racine=tmp_path, env=ENV)
    with pytest.raises(DBAPIError, match="ajout seul"), conn.begin_nested():
        conn.execute(modification)  # type: ignore[call-overload]
    assert conn.execute(select(func.count()).select_from(raw_payloads)).scalar_one() == 1


@pytest.mark.db
def test_role_applicatif_ajoute_sans_modifier(conn: Connection, tmp_path: Path) -> None:
    conn.execute(text("SET LOCAL ROLE wsb_app"))
    # Lecture du référentiel et ajout dans l'archive : autorisés.
    conn.execute(select(variables.c.code)).all()
    assert archiver_payload(conn, _payload(), REGISTRE, racine=tmp_path, env=ENV)
    for interdit in (
        update(raw_payloads).values(url="https://autre"),
        delete(raw_payloads),
        text("TRUNCATE raw_payloads"),
        update(variables).values(name="x"),
    ):
        with pytest.raises(DBAPIError, match="permission denied"), conn.begin_nested():
            conn.execute(interdit)


def _station(**kw: object) -> Entree:
    champs: dict[str, object] = {
        "sha256": "a" * 64,
        "hash_version": 1,
        "source": "station:sta-01",
        "location": None,
        "fetched_at": QUAND,
        "url": "/weatherstation/updateweatherstation.php?ID=x&PASSWORD=***&tempf=50",
        "http_status": 200,
        "body": b'{"query": "ID=x&PASSWORD=***"}',
    }
    champs.update(kw)
    return Entree(**champs)  # type: ignore[arg-type]


@pytest.mark.db
def test_station_archivee(conn: Connection, tmp_path: Path) -> None:
    # Préfigure #45 : la station fournit son propre sha256 (docs/collecte.md).
    e = _station()
    assert archiver_station(conn, e, racine=tmp_path)
    assert not archiver_station(conn, e, racine=tmp_path)
    assert lire_blob(str(e.blob_path), tmp_path) == e.body


@pytest.mark.db
@pytest.mark.parametrize(
    "fuite",
    [
        {"url": "/weatherstation/updateweatherstation.php?ID=x&PASSWORD=secret"},
        {"url": "/weatherstation/updateweatherstation.php?ID=x&pass%57ord=secret"},
        {"body": b"ID=x&PASSKEY=secret"},
        {"body": b'{"meta": {"Key": "secret"}}'},
    ],
)
def test_station_secret_refuse_sans_rien_ecrire(
    conn: Connection, tmp_path: Path, fuite: dict[str, object]
) -> None:
    with pytest.raises(MasquageError):
        archiver_station(conn, _station(**fuite), racine=tmp_path)
    assert conn.execute(select(func.count()).select_from(raw_payloads)).scalar_one() == 0
    assert _fichiers(tmp_path) == []


def test_points_d_entree_non_interchangeables(tmp_path: Path) -> None:
    # Un fournisseur ne passe pas par l'entrée station, ni l'inverse.
    with pytest.raises(ValueError, match="non station"):
        archiver_station(None, _station(source="open-meteo/gfs_global"), racine=tmp_path)  # type: ignore[arg-type]
    with pytest.raises(SecretError, match="source inconnue"):
        archiver_payload(
            None,  # type: ignore[arg-type]
            _payload(source_id="station:sta-01"),
            REGISTRE,
            racine=tmp_path,
            env=ENV,
        )


@pytest.mark.db
def test_blob_manquant_restaure(conn: Connection, tmp_path: Path) -> None:
    p = _payload()
    archiver_payload(conn, p, REGISTRE, racine=tmp_path, env=ENV)
    (blob,) = _fichiers(tmp_path)
    blob.unlink()
    assert not archiver_payload(conn, p, REGISTRE, racine=tmp_path, env=ENV)
    assert gzip.decompress(blob.read_bytes()) == p.body
    assert conn.execute(select(func.count()).select_from(raw_payloads)).scalar_one() == 1


@pytest.mark.db
def test_role_applicatif_sans_upsert(conn: Connection, tmp_path: Path) -> None:
    archiver_payload(conn, _payload(), REGISTRE, racine=tmp_path, env=ENV)
    conn.execute(text("SET LOCAL ROLE wsb_app"))
    ligne = conn.execute(select(raw_payloads)).mappings().one()
    valeurs = {k: v for k, v in ligne.items() if k not in ("id", "ingested_at")}
    upsert = (
        pg_insert(raw_payloads)
        .values(valeurs)
        .on_conflict_do_update(index_elements=["sha256"], set_={"url": "https://autre"})
    )
    with pytest.raises(DBAPIError, match="permission denied"), conn.begin_nested():
        conn.execute(upsert)


# --- Retours de review PR #98 -------------------------------------------------------------


def _entree_station(enr: Enregistrement, corps: bytes | None = None) -> Entree:
    """Comme le fera l'endpoint #45 : le blob est l'enregistrement complet en JSON."""
    return Entree(
        sha256=enr.id,
        hash_version=enr.hash_version,
        source=f"station:{enr.station_id}",
        location=None,
        fetched_at=datetime.fromisoformat(enr.received_at),
        url=f"{enr.path}?{enr.query}",
        http_status=200,
        body=corps if corps is not None else json.dumps(asdict(enr)).encode(),
    )


def _reception(recu_le: datetime) -> Enregistrement:
    return enregistrer(
        station_id="sta-01",
        method="GET",
        path="/weatherstation/updateweatherstation.php",
        query="ID=x&PASSWORD=fixture-secret&dateutc=2026-11-04+12%3A00%3A00&tempf=50",
        body=b"",
        recu_le=recu_le,
        clock_synced=True,
        monotonic_ns=1,
        boot_id="b",
    )


@pytest.mark.db
@pytest.mark.parametrize(
    "corps",
    [
        {"query": "ID=x&PASSWORD=fixture-secret", "body": ""},
        {"query": "ID=x&PASSWORD=***", "body": "PASSKEY=fixture-secret"},
        {"query": "ID=x", "body": '{"meta": {"key": "fixture-secret"}}'},
        {"records": [{"query": "a=1&password=fixture-secret"}]},
    ],
)
def test_station_secret_dans_les_champs_de_l_enregistrement(
    conn: Connection, tmp_path: Path, corps: dict[str, object]
) -> None:
    # URL masquée, mais secret caché dans les chaînes `query` / `body` du JSON archivé.
    e = _station(body=json.dumps(corps).encode())
    with pytest.raises(MasquageError):
        archiver_station(conn, e, racine=tmp_path)
    assert conn.execute(select(func.count()).select_from(raw_payloads)).scalar_one() == 0
    assert _fichiers(tmp_path) == []


@pytest.mark.db
def test_station_enregistrement_masque_accepte(conn: Connection, tmp_path: Path) -> None:
    enr = _reception(QUAND)
    assert "fixture-secret" not in enr.query
    e = _entree_station(enr)
    assert archiver_station(conn, e, racine=tmp_path)
    assert b"fixture-secret" not in lire_blob(str(e.blob_path), tmp_path)


@pytest.mark.db
def test_restauration_station_refusee_si_contenu_different(
    conn: Connection, tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    # Deux réceptions de la même mesure (dateutc exploitable) : même identifiant, mais
    # enregistrements différents (received_at).
    premiere, seconde = _reception(QUAND), _reception(QUAND + timedelta(seconds=6))
    assert premiere.id == seconde.id
    e1, e2 = _entree_station(premiere), _entree_station(seconde)
    assert e1.body != e2.body
    assert archiver_station(conn, e1, racine=tmp_path)
    (blob,) = _fichiers(tmp_path)
    blob.unlink()

    assert not archiver_station(conn, e2, racine=tmp_path)
    assert not blob.exists()  # rien restauré : le contenu d'origine n'est pas établi
    assert "contenu d'origine introuvable" in caplog.text
    ligne = conn.execute(select(raw_payloads.c.fetched_at, raw_payloads.c.body_sha256)).one()
    assert ligne.fetched_at == QUAND

    # Le même enregistrement que l'original, lui, est restauré.
    assert not archiver_station(conn, e1, racine=tmp_path)
    assert gzip.decompress(blob.read_bytes()) == e1.body
    assert hashlib.sha256(e1.body).hexdigest() == ligne.body_sha256


@pytest.mark.parametrize(
    ("texte", "attendu"),
    [
        ('"ID=x&PASSWORD=fixture-secret"', True),  # chaîne JSON racine
        ('"ID=x&PASSWORD=***"', False),
        ("[" * 100_000 + "]" * 100_000, True),  # illisible (récursion) : suspect
        ('{"query": "ID=x&PASSWORD=***", "body": ""}', False),
    ],
)
def test_secret_dans_texte_cas_limites(texte: str, attendu: bool) -> None:
    assert secret_dans_texte(texte) is attendu
