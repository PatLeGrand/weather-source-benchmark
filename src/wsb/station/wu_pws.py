"""Collecte brute de l'API PWS Weather Underground, sans interprétation des mesures."""

import hashlib
import logging
import os
import re
from collections import Counter
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

import httpx
from sqlalchemy import Engine, select

from wsb.archive import Entree, archiver_wu_pws
from wsb.providers.base import HASH_VERSION, FetchError, SecretError
from wsb.schema import SOURCE_RE, raw_payloads, stations

BASE = "https://api.weather.com/v2/pws/"


class _SansRequetesWu(logging.Filter):
    """Écarte les messages HTTPX contenant l'URL PWS, qui peut porter la clé."""

    def filter(self, record: logging.LogRecord) -> bool:
        return BASE not in record.getMessage()


logging.getLogger("httpx").addFilter(_SansRequetesWu())


def configuration(env: Mapping[str, str] = os.environ) -> tuple[str, str]:
    """Valide les variables avant toute ouverture réseau."""
    valeurs = []
    for nom in ("WU_API_KEY", "WU_STATION_ID"):
        valeur = env.get(nom, "")
        if not valeur.strip():
            raise SecretError(f"Variable d'environnement {nom} manquante ou vide")
        if valeur != valeur.strip():
            raise SecretError(f"Variable d'environnement {nom} bordée d'espaces")
        valeurs.append(valeur)
    return valeurs[0], valeurs[1]


def jours_rattrapage(dernier: datetime | None, maintenant: datetime, fuseau: str) -> list[date]:
    """Dates locales inclusives, au plus les sept jours précédant aujourd'hui."""
    if dernier is None:
        return []
    zone = ZoneInfo(fuseau)
    aujourd_hui = maintenant.astimezone(zone).date()
    debut = max(dernier.astimezone(zone).date(), aujourd_hui - timedelta(days=7))
    return [debut + timedelta(days=i) for i in range((aujourd_hui - debut).days)]


def recevoir(
    client: httpx.Client,
    station: str,
    secret: str,
    code: str,
    *,
    jour: date | None = None,
    now: Callable[[], datetime] = lambda: datetime.now(UTC),
) -> Entree:
    """Un appel, erreurs HTTP comprises ; exceptions réseau sans URL ni clé."""
    if not re.fullmatch(SOURCE_RE, "wu-pws/" + code):
        raise ValueError("Code de station invalide")
    chemin = "history/all" if jour else "observations/all/1day"
    params = {
        "stationId": station,
        "format": "json",
        "units": "e",
        "numericPrecision": "decimal",
    }
    if jour:
        params["date"] = jour.strftime("%Y%m%d")
    try:
        reponse = client.get(
            BASE + chemin,
            params={**params, "apiKey": secret},
            follow_redirects=False,
            timeout=30.0,
            headers={"Accept-Encoding": "identity"},
        )
    except (httpx.HTTPError, httpx.InvalidURL) as erreur:
        raise FetchError(f"WU PWS : {type(erreur).__name__}") from None
    url = str(httpx.URL(BASE + chemin, params=params)) + "&apiKey=***"
    source = "wu-pws/" + code
    # Convention RawPayload v1 : champs préfixés par leur longueur, lieu NULL = vide.
    h = hashlib.sha256()
    for part in (
        str(HASH_VERSION).encode(),
        source.encode(),
        b"",
        url.encode(),
        str(reponse.status_code).encode(),
        reponse.content,
    ):
        h.update(len(part).to_bytes(8, "big"))
        h.update(part)
    return Entree(
        sha256=h.hexdigest(),
        hash_version=HASH_VERSION,
        source=source,
        location=None,
        fetched_at=now(),
        url=url,
        http_status=reponse.status_code,
        body=reponse.content,
    )


@dataclass
class Bilan:
    appels: int = 0
    nouveaux: int = 0
    statuts: Counter[int] = field(default_factory=Counter)


def collecter(
    engine: Engine,
    client: httpx.Client,
    code: str = "sta-01",
    *,
    env: Mapping[str, str] = os.environ,
    now: Callable[[], datetime] = lambda: datetime.now(UTC),
    racine: Path | None = None,
) -> Bilan:
    """Lit le curseur puis committe chaque réponse, sans transaction pendant le réseau."""
    secret, station = configuration(env)
    with engine.connect() as conn:
        fuseau = (
            conn.execute(
                select(stations.c.console_timezone).where(stations.c.code == code)
            ).scalar_one_or_none()
            or "America/Toronto"
        )
        dernier = conn.execute(
            select(raw_payloads.c.fetched_at)
            .where(raw_payloads.c.source == "wu-pws/" + code, raw_payloads.c.http_status == 200)
            .order_by(raw_payloads.c.fetched_at.desc())
            .limit(1)
        ).scalar_one_or_none()
    jours = jours_rattrapage(dernier, now(), fuseau)
    bilan = Bilan()
    for jour in [*jours, None]:
        entree = recevoir(client, station, secret, code, jour=jour, now=now)
        with engine.begin() as conn:
            nouveau = archiver_wu_pws(conn, entree, secret=secret, racine=racine)
        bilan.appels += 1
        bilan.nouveaux += nouveau
        bilan.statuts[entree.http_status] += 1
    return bilan
