"""Archive brute immuable (#39).

Chaque réponse reçue est conservée telle quelle : une ligne dans `raw_payloads`
(métadonnées) et un blob gzip du corps brut, sous
`<WSB_RAW_DIR>/<source>/<AAAA>/<MM>/<JJ>/<sha256>.json.gz` (date UTC de `fetched_at` ;
`station:sta-01` donne `station/sta-01`). Le corps est stocké octet pour octet, même pour
une réponse en erreur ; « .json » décrit le cas normal, pas une garantie.

Ordre d'écriture (docs/collecte.md) : si le sha256 est déjà en base, rien n'est écrit.
Sinon le blob est écrit dans un fichier temporaire, `fsync`, renommé atomiquement, puis son
dossier est `fsync` ; la ligne est insérée ensuite. L'appelant committe, et n'acquitte
qu'après. Un blob sans ligne (plantage entre les deux) est remplacé au rejeu ; un blob qui
a sa ligne n'est jamais réécrit.

Points d'entrée, chacun avec son contrôle avant toute écriture, blob compris :
`archiver_payload` (fournisseurs, `check_archivable` #82), `archiver_station` (envois de
la console via l'endpoint #45, masquage de #43), `archiver_wu_pws` (API PWS),
`archiver_climatologie` (normales ECCC) et `archiver_voisine` (observations horaires ECCC
des stations voisines #169, API publique sans clé : contrôle de l'hôte et du chemin).
"""

import gzip
import hashlib
import logging
import os
import re
import uuid
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import datetime, timedelta
from pathlib import Path, PurePosixPath

from sqlalchemy import Connection, func, insert, select

from wsb.providers.base import RawPayload, SecretError, check_archivable, contient_secret
from wsb.registry import CONFIG_DIR, Registre
from wsb.schema import SOURCE_RE, raw_payloads
from wsb.station.enregistrement import MasquageError, secret_dans_texte

RAW_DIR_ENV = "WSB_RAW_DIR"
DEFAULT_RAW_DIR = CONFIG_DIR.parent / "data" / "raw"

log = logging.getLogger(__name__)


def raw_dir() -> Path:
    """Racine des blobs : `WSB_RAW_DIR`, sinon `data/raw` à la racine du dépôt."""
    valeur = os.environ.get(RAW_DIR_ENV)
    return Path(valeur) if valeur else DEFAULT_RAW_DIR


@dataclass(frozen=True)
class Entree:
    """Ce qui est archivé ; le sha256 est calculé par le producteur (fournisseur ou station)."""

    sha256: str
    hash_version: int
    source: str
    location: str | None
    fetched_at: datetime
    url: str
    http_status: int
    body: bytes
    quarantine_reason: str | None = None

    def __post_init__(self) -> None:
        if not re.fullmatch(r"[0-9a-f]{64}", self.sha256):
            raise ValueError(f"sha256 invalide : {self.sha256!r}")
        if not re.fullmatch(SOURCE_RE, self.source):
            raise ValueError(f"source invalide : {self.source!r}")
        if self.fetched_at.utcoffset() != timedelta(0):
            raise ValueError(f"fetched_at doit être en UTC : {self.fetched_at!r}")
        if not 100 <= self.http_status <= 599:
            raise ValueError(f"statut HTTP invalide : {self.http_status}")

    @property
    def blob_path(self) -> PurePosixPath:
        t = self.fetched_at
        return PurePosixPath(
            *re.split(r"[/:]", self.source),
            f"{t.year:04d}",
            f"{t.month:02d}",
            f"{t.day:02d}",
            f"{self.sha256}.json.gz",
        )


def _sha256(corps: bytes) -> str:
    return hashlib.sha256(corps).hexdigest()


def _fsync_dossier(dossier: Path) -> None:
    # Rend durable l'entrée du fichier dans son dossier. Sans objet sous Windows.
    if os.name != "posix":
        return
    fd = os.open(dossier, os.O_RDONLY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def _ecrire_blob(racine: Path, relatif: PurePosixPath, corps: bytes) -> None:
    dest = racine.joinpath(*relatif.parts)
    nouveaux = [p for p in reversed(dest.parents) if not p.exists()]
    dest.parent.mkdir(parents=True, exist_ok=True)
    tmp = dest.with_name(f".{dest.name}.{uuid.uuid4().hex}.tmp")
    try:
        with open(tmp, "wb") as f:
            # mtime=0 : même corps → mêmes octets, le blob est reproductible.
            f.write(gzip.compress(corps, mtime=0))
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, dest)
    except BaseException:
        tmp.unlink(missing_ok=True)
        raise
    # Le dossier du blob, puis chaque dossier créé dans son parent.
    _fsync_dossier(dest.parent)
    for p in nouveaux:
        _fsync_dossier(p.parent)


def _archiver(conn: Connection, racine: Path, e: Entree) -> bool:
    """Écrit blob puis ligne ; False si le sha256 est déjà archivé.

    Privé : n'appeler qu'après le contrôle de secrets propre à la source (`archiver_payload`,
    `archiver_station`). Suppose READ COMMITTED (défaut) : sous REPEATABLE READ, le SELECT
    après le verrou pourrait ne pas voir la ligne d'un archiveur concurrent, et l'INSERT
    échouerait sur l'unicité du sha256 (erreur, jamais de doublon)."""
    # Deux archiveurs du même contenu passent l'un après l'autre.
    conn.execute(select(func.pg_advisory_xact_lock(func.hashtextextended(e.sha256, 0))))
    deja = conn.execute(
        select(raw_payloads.c.blob_path, raw_payloads.c.body_sha256).where(
            raw_payloads.c.sha256 == e.sha256
        )
    ).first()
    if deja is not None:
        # Blob perdu (disque) : restauré seulement si le corps reçu est exactement celui
        # d'origine. Le sha256 d'identité ne le garantit pas (station : deux réceptions de la
        # même mesure ont le même identifiant mais des enregistrements différents). Un blob
        # présent n'est jamais réécrit.
        if not _chemin_sur(racine, deja.blob_path).exists():
            if _sha256(e.body) == deja.body_sha256:
                log.warning("blob manquant restauré : %s", deja.blob_path)
                _ecrire_blob(racine, PurePosixPath(deja.blob_path), e.body)
            else:
                log.error(
                    "blob manquant, contenu d'origine introuvable (corps reçu différent) : %s",
                    deja.blob_path,
                )
        return False
    _ecrire_blob(racine, e.blob_path, e.body)
    conn.execute(
        insert(raw_payloads).values(
            sha256=e.sha256,
            hash_version=e.hash_version,
            source=e.source,
            location=e.location,
            fetched_at=e.fetched_at,
            url=e.url,
            http_status=e.http_status,
            body_bytes=len(e.body),
            body_sha256=_sha256(e.body),
            blob_path=str(e.blob_path),
            quarantine_reason=e.quarantine_reason,
        )
    )
    return True


def archiver_payload(
    conn: Connection,
    payload: RawPayload,
    registre: Registre,
    *,
    racine: Path | None = None,
    env: Mapping[str, str] = os.environ,
) -> bool:
    """Archive une réponse fournisseur ; True si nouvelle, False si déjà connue.

    `SecretError` (rien d'écrit) si une clé pourrait y être figée. `env` est la source des
    variables de clé (OWM_API_KEY…) cherchées dans l'URL et le corps ; sans elles, cette
    recherche ne voit rien. La racine des blobs, elle, vient de `racine` ou de WSB_RAW_DIR."""
    check_archivable(payload, registre, env)
    entree = Entree(
        sha256=payload.sha256,
        hash_version=payload.hash_version,
        source=payload.source_id,
        location=payload.location_id,
        fetched_at=payload.fetched_at,
        url=payload.url,
        http_status=payload.http_status,
        body=payload.body,
    )
    return _archiver(conn, racine or raw_dir(), entree)


def archiver_station(conn: Connection, entree: Entree, *, racine: Path | None = None) -> bool:
    """Archive un envoi de la console (endpoint #45) ; True si nouveau.

    `MasquageError` (rien d'écrit) si un PASSWORD, PASSKEY ou KEY non masqué subsiste dans la
    query de l'URL ou dans le corps. Le corps est l'enregistrement complet en JSON
    (docs/collecte.md) : ses chaînes `query`, `body`… sont contrôlées à leur tour."""
    if not entree.source.startswith("station:"):
        raise ValueError(f"source non station : {entree.source!r}")
    query = entree.url.partition("?")[2]
    corps = entree.body.decode("utf-8", errors="backslashreplace")
    if secret_dans_texte(query) or secret_dans_texte(corps):
        raise MasquageError(f"{entree.source} : secret non masqué, rien n'est archivé")
    return _archiver(conn, racine or raw_dir(), entree)


def archiver_wu_pws(
    conn: Connection, entree: Entree, *, secret: str, racine: Path | None = None
) -> bool:
    """Refuse toute fuite de clé avant la moindre écriture, blob compris."""
    if not entree.source.startswith("wu-pws/"):
        raise ValueError("source non WU PWS")
    if not secret or contient_secret(secret, "apiKey", entree.url, entree.body):
        raise SecretError("WU PWS : clé absente ou présente dans l'archive, rien n'est écrit")
    return _archiver(conn, racine or raw_dir(), entree)


def archiver_voisine(conn: Connection, entree: Entree, *, racine: Path | None = None) -> bool:
    """Archive une réponse de l'API ECCC climat horaire (#169) ; True si nouvelle.

    `ValueError` (rien d'écrit) si la source, le schéma, l'hôte ou le chemin de l'URL ne sont
    pas ceux de la collection `climate-hourly`, ou si l'URL porte un fragment."""
    from urllib.parse import urlsplit

    url = urlsplit(entree.url)
    if (
        entree.source != "eccc/climat-horaire"
        or url.scheme != "https"
        or url.netloc != "api.weather.gc.ca"
        or url.path != "/collections/climate-hourly/items"
        or url.fragment
    ):
        raise ValueError("source de climat horaire ECCC invalide")
    return _archiver(conn, racine or raw_dir(), entree)


def _chemin_sur(racine: Path, blob_path: str) -> Path:
    """Chemin du blob sous `racine` ; refuse tout ce qui en sortirait (`..`, chemin absolu,
    barre oblique inverse, lecteur Windows)."""
    relatif = PurePosixPath(blob_path)
    if relatif.is_absolute() or ".." in relatif.parts or "\\" in blob_path or ":" in blob_path:
        raise ValueError(f"blob_path hors de l'archive : {blob_path!r}")
    chemin = racine.joinpath(*relatif.parts)
    if not chemin.resolve().is_relative_to(racine.resolve()):
        raise ValueError(f"blob_path hors de l'archive : {blob_path!r}")
    return chemin


def lire_blob(blob_path: str, racine: Path | None = None) -> bytes:
    """Corps brut d'un payload archivé, depuis son `blob_path`."""
    return gzip.decompress(_chemin_sur(racine or raw_dir(), blob_path).read_bytes())


def archiver_climatologie(
    conn: Connection, payload: RawPayload, *, racine: Path | None = None
) -> bool:
    """Archive les réponses publiques ECCC sans étendre le registre de prévisions."""
    from urllib.parse import urlsplit

    url = urlsplit(payload.url)
    if (
        payload.source_id != "eccc/normales-1991-2020"
        or url.scheme != "https"
        or url.netloc != "climate.weather.gc.ca"
        or url.path
        not in {
            "/climate_normals/station_select_1991_2020_e.html",
            "/climate_normals/results_1991_2020_e.html",
            "/climate_normals/bulk_data_e.html",
        }
        or url.fragment
    ):
        raise ValueError("source de normales ECCC invalide")
    return _archiver(
        conn,
        racine or raw_dir(),
        Entree(
            sha256=payload.sha256,
            hash_version=payload.hash_version,
            source=payload.source_id,
            location=payload.location_id,
            fetched_at=payload.fetched_at,
            url=payload.url,
            http_status=payload.http_status,
            body=payload.body,
        ),
    )
