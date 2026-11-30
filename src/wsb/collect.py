"""Collecte des fournisseurs (#54) : un appel par (source, lieu actif), archivé tel que reçu.

Idempotente à l'heure UTC près (un 200 déjà archivé dans l'heure saute l'appel). Chaque requête
HTTP est comptée dans `provider_calls` et committée avant l'envoi : le quota du jour survit à
un plantage. Un échec devient un incident et la collecte continue. Rien n'est parsé ici.
"""

from collections.abc import Callable, Collection, Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import UTC, datetime

import httpx
from sqlalchemy import Connection, Engine, func, insert, select
from tenacity import (
    Retrying,
    retry_if_exception,
    stop_after_attempt,
    wait_exponential,
)
from tenacity.wait import wait_base

from wsb.archive import archiver_payload
from wsb.providers import (
    FetchError,
    Location,
    SecretError,
    adapter_for,
    make_client,
    missing_adapters,
)
from wsb.registry import Registre, Source
from wsb.schema import locations, provider_calls, provider_incidents, providers, raw_payloads

TENTATIVES = 3


@dataclass
class Bilan:
    nouveaux: int = 0
    connus: int = 0
    sautes: int = 0
    incidents: int = 0
    sans_adaptateur: list[str] = field(default_factory=list)


class _QuotaError(RuntimeError):
    pass


class _HttpError(RuntimeError):
    def __init__(self, statut: int, payload_id: int) -> None:
        super().__init__(f"HTTP {statut}")
        self.statut = statut
        self.payload_id = payload_id


def _reessayer(e: BaseException) -> bool:
    if isinstance(e, _HttpError):
        return e.statut == 429 or e.statut >= 500
    return isinstance(e, FetchError)


@contextmanager
def _transaction(db: Engine | Connection) -> Iterator[Connection]:
    if isinstance(db, Engine):
        with db.begin() as conn:
            yield conn
    else:
        with db.begin_nested():
            yield db


def _maintenant() -> datetime:
    return datetime.now(UTC)


def _classer(e: Exception) -> tuple[str, str, int | None]:
    if isinstance(e, SecretError):
        return "secret", str(e), None
    if isinstance(e, FetchError):
        return "fetch_error", str(e), None
    if isinstance(e, _HttpError):
        return "http_error", str(e), e.payload_id
    if isinstance(e, _QuotaError):
        return "quota", str(e), None
    return "erreur", type(e).__name__, None


def _tenter(
    db: Engine | Connection,
    registre: Registre,
    source: Source,
    lieu: Location,
    provider_id: int,
    http: httpx.Client,
    now: Callable[[], datetime],
    bilan: Bilan,
) -> None:
    erreur: _HttpError | None = None
    payloads = adapter_for(source, http, now=now).fetch(lieu)
    with _transaction(db) as conn:
        for payload in payloads:
            if archiver_payload(conn, payload, registre):
                bilan.nouveaux += 1
            else:
                bilan.connus += 1
            if payload.http_status != 200 and erreur is None:
                payload_id = conn.execute(
                    select(raw_payloads.c.id).where(raw_payloads.c.sha256 == payload.sha256)
                ).scalar_one()
                erreur = _HttpError(payload.http_status, payload_id)
    if erreur is not None:
        raise erreur


def collecter(
    db: Engine | Connection,
    registre: Registre,
    *,
    client: httpx.Client | None = None,
    now: Callable[[], datetime] = _maintenant,
    wait: wait_base | None = None,
    seulement: Collection[str] | None = None,
) -> Bilan:
    """Collecte chaque source avec adaptateur et fournisseur actif, pour chaque lieu actif.

    `seulement` restreint la collecte à ces identifiants de source (planification, #65).
    """
    bilan = Bilan(sans_adaptateur=missing_adapters(registre))
    with _transaction(db) as conn:
        lieux = conn.execute(
            select(locations.c.id, locations.c.code, locations.c.lat, locations.c.lon).where(
                locations.c.active
            )
        ).all()
        ids = dict(
            conn.execute(select(providers.c.code, providers.c.id).where(providers.c.active)).all()
        )
    sources = [
        s
        for s in registre.sources()
        if s.fournisseur_id in ids
        and s.fournisseur_id not in bilan.sans_adaptateur
        and (seulement is None or s.id in seulement)
    ]
    courant = 0
    quota: int | None = None
    code = ""

    def compter(_: httpx.Request) -> None:
        with _transaction(db) as conn:
            if quota is not None:
                minuit = now().replace(hour=0, minute=0, second=0, microsecond=0)
                appels = conn.execute(
                    select(func.count())
                    .select_from(provider_calls)
                    .where(
                        provider_calls.c.provider_id == courant,
                        provider_calls.c.called_at >= minuit,
                    )
                ).scalar_one()
                if appels >= quota:
                    raise _QuotaError(f"{code} : quota journalier atteint")
            conn.execute(insert(provider_calls).values(provider_id=courant, called_at=now()))

    http = client or make_client()
    http.event_hooks["request"].append(compter)
    try:
        for source in sources:
            courant = ids[source.fournisseur_id]
            quota = source.fournisseur.quota.par_jour
            code = source.fournisseur_id
            for lieu in lieux:
                point = Location(id=lieu.code, lat=lieu.lat, lon=lieu.lon)
                debut_heure = now().replace(minute=0, second=0, microsecond=0)
                with _transaction(db) as conn:
                    fait = conn.execute(
                        select(raw_payloads.c.id)
                        .where(
                            raw_payloads.c.source == source.id,
                            raw_payloads.c.location == lieu.code,
                            raw_payloads.c.http_status == 200,
                            raw_payloads.c.fetched_at >= debut_heure,
                        )
                        .limit(1)
                    ).first()
                if fait is not None:
                    bilan.sautes += 1
                    continue
                try:
                    for tentative in Retrying(
                        stop=stop_after_attempt(TENTATIVES),
                        wait=wait or wait_exponential(multiplier=1, min=1, max=30),
                        retry=retry_if_exception(_reessayer),
                        reraise=True,
                    ):
                        with tentative:
                            _tenter(db, registre, source, point, courant, http, now, bilan)
                except Exception as e:
                    kind, message, payload_id = _classer(e)
                    with _transaction(db) as conn:
                        conn.execute(
                            insert(provider_incidents).values(
                                provider_id=courant,
                                location_id=lieu.id,
                                payload_id=payload_id,
                                occurred_at=now(),
                                kind=kind,
                                message=message,
                            )
                        )
                    bilan.incidents += 1
    finally:
        http.event_hooks["request"].remove(compter)
        if client is None:
            http.close()
    return bilan
