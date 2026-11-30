"""API Pi → VPS : authentification, contrôle du lot et archivage durable (#45)."""

import hashlib
import hmac
import json
import os
import re
import threading
import time
from collections import deque
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Annotated, Any

from fastapi import FastAPI, HTTPException, Request
from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator
from sqlalchemy import Engine
from sqlalchemy.exc import SQLAlchemyError
from starlette.concurrency import run_in_threadpool

from wsb.archive import Entree, archiver_station
from wsb.db import create_engine_utc
from wsb.station.enregistrement import (
    HASH_VERSION,
    MasquageError,
    identifiant,
    masquer_corps,
    secret_dans_texte,
)

MAX_BODY = 1_000_000
STATION_RE = r"[a-z0-9]+(?:[-_][a-z0-9]+)*"


class Record(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    id: Annotated[str, Field(pattern=r"^[0-9a-f]{64}$")]
    received_at: str
    clock_synced: bool
    monotonic_ns: Annotated[int, Field(ge=0)]
    boot_id: Annotated[str, Field(min_length=1)]
    method: Annotated[str, Field(pattern=r"^(GET|POST)$")]
    path: Annotated[str, Field(pattern=r"^/weatherstation/updateweatherstation\.php$")]
    query: str
    body: str

    @field_validator("received_at")
    @classmethod
    def utc(cls, value: str) -> str:
        instant = datetime.fromisoformat(value)
        if instant.utcoffset() != timedelta(0):
            raise ValueError("received_at doit être en UTC")
        return value


class Lot(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    station_id: Annotated[str, Field(pattern=f"^{STATION_RE}$", max_length=100)]
    hash_version: int
    records: Annotated[list[dict[str, Any]], Field(min_length=0, max_length=500)]


def _canonique(value: Any) -> bytes:
    return json.dumps(
        value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False
    ).encode("utf-8")


def _masquer(value: Any) -> Any:
    # Inclut les champs inconnus d'un enregistrement invalide, avant toute écriture.
    if isinstance(value, dict):
        return {
            k: "***" if k.strip().casefold() in {"password", "passkey", "key"} else _masquer(v)
            for k, v in value.items()
        }
    if isinstance(value, list):
        return [_masquer(v) for v in value]
    return masquer_corps(value) if isinstance(value, str) else value


def _entree(lot: Lot, raw: dict[str, Any], maintenant: datetime) -> Entree:
    masque = _masquer(raw)
    raison = None
    try:
        record = Record.model_validate(raw)
        sha = identifiant(
            lot.station_id,
            record.method,
            record.path,
            masque["query"],
            masque["body"],
            record.received_at,
        )
        recu = datetime.fromisoformat(record.received_at)
        url = record.path + ("?" + masque["query"] if masque["query"] else "")
        if sha != record.id:
            raison = "hash_mismatch"
        if masque != raw:
            raison = "secret_masked"
    except (ValidationError, ValueError):
        sha = hashlib.sha256(
            _canonique({"station_id": lot.station_id, "record": masque})
        ).hexdigest()
        recu, url, raison = maintenant, "/weatherstation/updateweatherstation.php", "invalid_record"
    corps = _canonique({**masque, "station_id": lot.station_id, "hash_version": lot.hash_version})
    if secret_dans_texte(corps.decode()):
        raise MasquageError("masquage impossible")
    return Entree(
        sha, lot.hash_version, f"station:{lot.station_id}", None, recu, url, 200, corps, raison
    )


def _charger_jetons(path: Path) -> dict[str, list[str]]:
    data = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(data, dict) or not data:
        raise ValueError("Fichier de hash de jetons vide ou invalide")
    for station, hashes in data.items():
        if (
            not re.fullmatch(STATION_RE, station)
            or not isinstance(hashes, list)
            or not hashes
            or any(not isinstance(h, str) or not re.fullmatch(r"[0-9a-f]{64}", h) for h in hashes)
        ):
            raise ValueError("Configuration des hash de jetons invalide")
    return data


def creer_app(
    *,
    engine: Engine | None = None,
    jetons: dict[str, list[str]] | None = None,
    racine: Path | None = None,
) -> FastAPI:
    """Fabrique ASGI ; la configuration réelle est chargée au démarrage, jamais à l'import."""
    moteur = engine
    hashes = jetons
    limites: dict[str, deque[float]] = {}
    verrou = threading.Lock()

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        nonlocal moteur, hashes
        if hashes is None:
            hashes = _charger_jetons(Path(os.environ["WSB_STATION_TOKENS_FILE"]))
        if moteur is None:
            moteur = create_engine_utc()
        try:
            yield
        finally:
            if engine is None:
                moteur.dispose()

    app = FastAPI(
        lifespan=lifespan, docs_url=None, redoc_url=None, openapi_url=None, redirect_slashes=False
    )

    def archiver(lot: Lot, entrees: list[Entree]) -> dict[str, Any]:
        assert moteur is not None
        resultat: dict[str, Any] = {
            "acked": [],
            "accepted": [],
            "already_known": [],
            "quarantined": [],
        }
        # Ordre stable des verrous PostgreSQL : deux lots concurrents ne s'interbloquent pas.
        with moteur.begin() as conn:
            for raw, entree in sorted(
                zip(lot.records, entrees, strict=True), key=lambda pair: pair[1].sha256
            ):
                nouveau = archiver_station(conn, entree, racine=racine)
                ident = raw["id"]
                resultat["acked"].append(ident)
                resultat["accepted" if nouveau else "already_known"].append(ident)
                if nouveau and entree.quarantine_reason:
                    resultat["quarantined"].append(
                        {"id": ident, "reason": entree.quarantine_reason}
                    )
        return resultat  # Le commit a réussi : les identifiants peuvent être acquittés.

    @app.post("/ingest/station")
    async def ingest(request: Request) -> dict[str, Any]:
        authorization = request.headers.get("authorization", "")
        scheme, _, token = authorization.partition(" ")
        if scheme.lower() != "bearer" or not token or len(token) > 1024:
            raise HTTPException(401, "Jeton requis", headers={"WWW-Authenticate": "Bearer"})
        digest = hashlib.sha256(token.encode()).hexdigest()
        autorisees = {
            s for s, hs in (hashes or {}).items() if sum(hmac.compare_digest(digest, h) for h in hs)
        }
        if not autorisees:
            raise HTTPException(401, "Jeton invalide", headers={"WWW-Authenticate": "Bearer"})
        corps = bytearray()
        async for chunk in request.stream():
            corps.extend(chunk)
            if len(corps) > MAX_BODY:
                raise HTTPException(413, "Lot trop volumineux")
        try:
            lot = Lot.model_validate_json(corps)
            if any(
                not isinstance(r.get("id"), str) or not re.fullmatch(r"[0-9a-f]{64}", r["id"])
                for r in lot.records
            ):
                raise ValueError("id absent ou invalide")
        except (ValidationError, ValueError):
            raise HTTPException(400, "Lot illisible ou enveloppe invalide") from None
        if lot.station_id not in autorisees:
            raise HTTPException(403, "Jeton incompatible avec la station")
        if lot.hash_version != HASH_VERSION:
            raise HTTPException(422, "Version de hash inconnue")
        with verrou:
            now = time.monotonic()
            queue = limites.setdefault(lot.station_id, deque())
            while queue and queue[0] <= now - 60:
                queue.popleft()
            if len(queue) >= 60:
                raise HTTPException(429, "Débit dépassé", headers={"Retry-After": "60"})
            queue.append(now)
        if not lot.records:
            return {"acked": [], "quarantined": []}
        try:
            entrees = [_entree(lot, r, datetime.now(UTC)) for r in lot.records]
        except (MasquageError, ValueError, RecursionError):
            raise HTTPException(400, "Enregistrement impossible à masquer ou encoder") from None
        try:
            return await run_in_threadpool(archiver, lot, entrees)
        except (SQLAlchemyError, OSError):
            # Ne jamais exposer les paramètres SQL ni le corps dans les erreurs ou journaux.
            raise HTTPException(503, "Archivage indisponible, réessayer le lot") from None

    return app
