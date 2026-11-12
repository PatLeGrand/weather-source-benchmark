"""Normales mensuelles ECCC 1991-2020, baseline constante par mois UTC."""

import csv
import io
import math
import re
from datetime import UTC, datetime, timedelta
from html import unescape
from pathlib import Path
from urllib.parse import urljoin

import httpx
from sqlalchemy import Connection, Engine, select
from sqlalchemy.dialects.postgresql import insert

from wsb.archive import archiver_climatologie
from wsb.providers.base import PayloadError, RawPayload
from wsb.referentiel import Referentiel
from wsb.schema import climate_normals, locations, raw_payloads, variables
from wsb.units import convert

BASE = "https://climate.weather.gc.ca/climate_normals/"
MONTHS = ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"]


def parser_normales(body: bytes, nom: str) -> list[float]:
    """Extrait uniquement la moyenne mensuelle de température, sans désagrégation."""
    try:
        rows = list(csv.DictReader(io.StringIO(body.decode("utf-8-sig"))))
        matches = [
            r
            for r in rows
            if r.get("PERIOD_OF_RECORD") == "Normal"
            and r.get("NORMALS_ELEMENT") == "Daily Average (°C)"
            and r.get("ELEMENT_GROUP") == "Temperature"
        ]
        if len(matches) != 1 or matches[0]["LOCATION_NAME"] != nom:
            raise ValueError("station ou température mensuelle absente/ambiguë")
        values = [convert(float(matches[0][m]), "degC", "degC") for m in MONTHS]
        if not all(math.isfinite(v) and -90 <= v <= 60 for v in values):
            raise ValueError("température invalide")
        return values
    except (ValueError, KeyError, TypeError) as e:
        raise PayloadError(f"normales ECCC non conformes : {e}") from None


def station_proche(body: bytes) -> str:
    """Premier résultat du catalogue national ECCC trié par proximité."""
    texte = body.decode("utf-8")
    if (
        "1991-2020 Canadian Climate Normals Locations" not in texte
        or "nearest to farthest" not in texte
    ):
        raise PayloadError("recherche ECCC non conforme")
    liens = re.findall(r'href="([^"]*results_1991_2020_e.html\?[^"]+)"', texte)
    if not liens:
        raise PayloadError("aucune station de normales dans un rayon de 200 km")
    return urljoin(BASE, unescape(liens[0]))


def url_csv(body: bytes) -> tuple[str, str, str]:
    texte = body.decode("utf-8")
    form = re.search(r'<form[^>]+id="dl-data"[^>]*>(.*?)</form>', texte, re.S)
    if form is None:
        raise PayloadError("formulaire de normales ECCC absent")
    champs = dict(
        (name, unescape(value))
        for value, name in re.findall(r'<input[^>]+value="([^"]*)"[^>]+name="([^"]+)"', form[1])
    )
    if champs.get("yr") != "1991":
        raise PayloadError("période ECCC différente de 1991-2020")
    try:
        return (
            str(httpx.URL(BASE + "bulk_data_e.html", params=champs)),
            champs["stnname"],
            champs["climate_id"],
        )
    except KeyError:
        raise PayloadError("station ECCC absente du formulaire") from None


def valeur_climatologique(
    conn: Connection, location: str, variable: str, valid_time: datetime
) -> float | None:
    """Valeur canonique du mois UTC ; None pour variable/station non couverte."""
    if valid_time.utcoffset() != timedelta(0):
        raise ValueError("valid_time doit être en UTC")
    value = conn.execute(
        select(climate_normals.c.value)
        .join(locations, locations.c.id == climate_normals.c.location_id)
        .join(variables, variables.c.id == climate_normals.c.variable_id)
        .where(
            locations.c.code == location,
            variables.c.code == variable,
            climate_normals.c.month == valid_time.month,
        )
    ).scalar_one_or_none()
    return float(value) if value is not None else None


def ingerer(
    engine: Engine, ref: Referentiel, client: httpx.Client, *, racine: Path | None = None
) -> int:
    """Archive chaque réponse avant interprétation, puis insère douze normales par station."""

    def recevoir(url: str, lieu: str) -> RawPayload:
        response = client.get(url, follow_redirects=False)
        payload = RawPayload(
            source_id="eccc/normales-1991-2020",
            location_id=lieu,
            fetched_at=datetime.now(UTC),
            url=str(response.request.url),
            http_status=response.status_code,
            body=response.content,
        )
        with engine.begin() as conn:
            archiver_climatologie(conn, payload, racine=racine)
        if response.status_code != 200:
            raise PayloadError(f"normales ECCC : HTTP {response.status_code}")
        return payload

    count = 0
    for station in ref.stations:
        p = dict(
            searchType="stnProx",
            txtRadius="200",
            optProxType="decimal",
            txtLatDecDeg=str(station.emplacement.lat),
            txtLongDecDeg=str(station.emplacement.lon),
            txtCentralLatMin="0",
            txtCentralLatSec="0",
            txtCentralLongMin="0",
            txtCentralLongSec="0",
        )
        recherche = recevoir(
            str(httpx.URL(BASE + "station_select_1991_2020_e.html", params=p)), station.id
        )
        resultat = recevoir(station_proche(recherche.body), station.id)
        url, nom, climate_id = url_csv(resultat.body)
        payload = recevoir(url, station.id)
        values = parser_normales(payload.body, nom)
        with engine.begin() as conn:
            lieu = conn.execute(
                select(locations.c.id).where(locations.c.code == station.id)
            ).scalar_one()
            var = conn.execute(
                select(variables.c.id).where(variables.c.code == "temperature_2m")
            ).scalar_one()
            raw = conn.execute(
                select(raw_payloads.c.id).where(raw_payloads.c.sha256 == payload.sha256)
            ).scalar_one()
            for month, value in enumerate(values, 1):
                result = conn.execute(
                    insert(climate_normals)
                    .values(
                        location_id=lieu,
                        variable_id=var,
                        month=month,
                        value=value,
                        climate_id=climate_id,
                        station_name=nom,
                        payload_id=raw,
                        selection_payload_id=conn.execute(
                            select(raw_payloads.c.id).where(
                                raw_payloads.c.sha256 == recherche.sha256
                            )
                        ).scalar_one(),
                    )
                    .on_conflict_do_nothing()
                    .returning(climate_normals.c.month)
                )
                count += len(result.all())
    return count
