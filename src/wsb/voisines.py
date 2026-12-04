"""Observations horaires des stations officielles voisines (#169) : ECCC, climat horaire.

Source : collection `climate-hourly` de l'API OGC d'ECCC (Licence du gouvernement ouvert,
Canada), une requête par station et par heure. Fiche : docs/providers/eccc-climat-horaire.md.

Ordre des opérations, comme pour les autres sources : la réponse brute (HTTP ≠ 200 compris)
est archivée et committée AVANT toute interprétation ; `parser` est pur (aucun réseau, aucun
état) ; `convertir` passe des unités ECCC aux variables canoniques ; l'insertion dans
`observations_external` est idempotente.

Mapping (unités ECCC → canoniques) :
- TEMP, DEW_POINT_TEMP (°C) et RELATIVE_HUMIDITY (%) : instantanées, sans fenêtre ;
- WIND_SPEED (km/h → m/s) : sans fenêtre, car la période de moyenne ECCC varie de 1 à 10 min
  selon la station ; WIND_DIRECTION (dizaines de degrés, 1..36 → degrés) : 36 devient 0°
  (360 normalisé en 0, comme pour la station locale). 0 signifie « calme » et non nord :
  aucune ligne de direction (ni quand la vitesse est 0) ;
- PRECIP_AMOUNT (mm) : cumul de l'heure se terminant à H, fenêtre [H - 1 h, H] ;
- STATION_PRESSURE n'est pas retenue : c'est la pression au niveau de la station, alors que la
  variable canonique est `pressure_msl` et qu'aucune réduction n'est faite ici.

Une valeur absente (flag M) ne donne aucune ligne. Une valeur présente avec un flag ECCC non
nul garde ce flag (`ECCC_<FLAG>`) ; hors de la plage valide de la variable, elle reçoit en plus
`HORS_PLAGE`, mais n'est jamais supprimée. La table est en ajout seul : la première valeur
reçue pour (station, variable, heure) est conservée, une révision ultérieure d'ECCC ne
l'écrase pas (le brut révisé reste dans l'archive).
"""

import hashlib
import json
import logging
import math
import re
from collections import Counter
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import httpx
from sqlalchemy import Connection, Engine, select
from sqlalchemy.dialects.postgresql import insert

from wsb import archive
from wsb.archive import Entree
from wsb.providers.base import USER_AGENT, FetchError, PayloadError
from wsb.schema import external_stations, observations_external, raw_payloads, variables
from wsb.units import kmh_to_ms

log = logging.getLogger(__name__)

SOURCE = "eccc/climat-horaire"
HASH_VERSION = 1  # voir `empreinte`
BASE = "https://api.weather.gc.ca/collections/climate-hourly/items"
FENETRE = timedelta(hours=48)
# Plus grand écart UTC - heure normale locale au Canada (Pacifique, UTC-8).
DECALAGE_LOCAL_MAX = timedelta(hours=8)

_IDENTIFIANT = re.compile(r"[0-9A-Za-z]+")
_UTC_DATE = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:00:00")

# Champ ECCC → variable canonique, pour les valeurs instantanées sans conversion.
_INSTANTANEES = (
    ("TEMP", "temperature_2m"),
    ("DEW_POINT_TEMP", "dew_point_2m"),
    ("RELATIVE_HUMIDITY", "relative_humidity_2m"),
)
CHAMPS = (
    "TEMP",
    "DEW_POINT_TEMP",
    "RELATIVE_HUMIDITY",
    "WIND_SPEED",
    "WIND_DIRECTION",
    "PRECIP_AMOUNT",
)
VARIABLES = (
    "temperature_2m",
    "dew_point_2m",
    "relative_humidity_2m",
    "wind_speed_10m",
    "wind_direction_10m",
    "precipitation_1h",
)

Valeur = tuple[float | None, str | None]  # (valeur ECCC, flag ECCC)


@dataclass(frozen=True)
class Heure:
    """Une heure UTC d'une station, dans les unités ECCC."""

    valid_time: datetime
    champs: Mapping[str, Valeur]


@dataclass(frozen=True)
class Observation:
    """Une ligne prête pour `observations_external`, dans l'unité canonique."""

    variable: str
    valid_time: datetime
    value: float
    window_start: datetime | None
    window_end: datetime | None
    qc_flags: tuple[str, ...]


@dataclass
class Bilan:
    appels: int = 0
    nouveaux: int = 0  # payloads archivés pour la première fois
    statuts: Counter[int] = field(default_factory=Counter)
    inserees: int = 0
    echecs_parse: int = 0
    echecs_reseau: int = 0


def url_requete(identifiant: str, debut: datetime) -> str:
    """URL de la requête d'une station : observations depuis `debut` (heure UTC arrondie).

    Piège : le filtre `datetime` de cette collection porte sur LOCAL_DATE (heure normale
    locale, sans heure d'été : UTC-5 au Québec), pas sur l'UTC. `LOCAL_DATE >= X` équivaut à
    `UTC_DATE >= X + décalage` ; la borne envoyée est donc `debut - DECALAGE_LOCAL_MAX` pour
    que la réponse couvre au moins depuis `debut` UTC, quel que soit le fuseau canadien. Le
    recouvrement d'une heure à l'autre est voulu (rattrapage du délai de publication d'ECCC,
    environ 8 h constaté) ; l'insertion est idempotente."""
    if not _IDENTIFIANT.fullmatch(identifiant):
        raise ValueError(f"identifiant ECCC invalide : {identifiant!r}")
    if debut.utcoffset() != timedelta(0):
        raise ValueError("debut doit être en UTC")
    borne_locale = debut - DECALAGE_LOCAL_MAX
    return (
        f"{BASE}?f=json&CLIMATE_IDENTIFIER={identifiant}"
        f"&datetime={borne_locale:%Y-%m-%dT%H:%M:%S}/..&sortby=UTC_DATE&limit=500"
    )


def debut_fenetre(maintenant: datetime) -> datetime:
    """`maintenant` moins `FENETRE`, arrondi à l'heure, en UTC."""
    if maintenant.utcoffset() is None:
        raise ValueError("maintenant doit être horodaté avec fuseau (UTC)")
    return (maintenant - FENETRE).astimezone(UTC).replace(minute=0, second=0, microsecond=0)


def empreinte(code: str, http_status: int, corps: bytes) -> str:
    """sha256 d'identification : même station, même statut, même corps → même payload.

    Champs préfixés par leur longueur, comme `RawPayload.sha256`. L'URL est exclue (sa
    fenêtre glisse d'une heure à l'autre) ; la station et le statut sont inclus, pour qu'un
    même corps d'erreur reçu de deux stations soit archivé deux fois."""
    h = hashlib.sha256()
    for part in (str(HASH_VERSION).encode(), SOURCE.encode(), code.encode(), b"%d" % http_status):
        h.update(len(part).to_bytes(8, "big"))
        h.update(part)
    h.update(len(corps).to_bytes(8, "big"))
    h.update(corps)
    return h.hexdigest()


def recevoir(
    client: httpx.Client,
    code: str,
    identifiant: str,
    debut: datetime,
    horloge: Callable[[], datetime] = lambda: datetime.now(UTC),
) -> Entree:
    """Un appel (seul chemin réseau), réponse HTTP ≠ 200 comprise, prête à archiver.

    Exceptions httpx converties en `FetchError`, sans l'URL ; jamais de redirection suivie."""
    url = url_requete(identifiant, debut)
    try:
        reponse = client.get(url, headers={"User-Agent": USER_AGENT}, follow_redirects=False)
    except httpx.HTTPError as e:
        raise FetchError(f"{SOURCE} : {type(e).__name__}") from None
    corps = reponse.content
    return Entree(
        sha256=empreinte(code, reponse.status_code, corps),
        hash_version=HASH_VERSION,
        source=SOURCE,
        location=code,
        fetched_at=horloge(),
        url=url,
        http_status=reponse.status_code,
        body=corps,
    )


def _nombre(valeur: object, champ: str) -> float | None:
    if valeur is None:
        return None
    if isinstance(valeur, bool) or not isinstance(valeur, int | float):
        raise PayloadError(f"{SOURCE}.{champ} : valeur non numérique {valeur!r}")
    if not math.isfinite(valeur):
        raise PayloadError(f"{SOURCE}.{champ} : valeur non finie")
    return float(valeur)


def _entier(valeur: object, nom: str) -> int:
    if isinstance(valeur, bool) or not isinstance(valeur, int):
        raise PayloadError(f"{SOURCE} : {nom} n'est pas un entier : {valeur!r}")
    return valeur


def _heure(properties: Mapping[str, Any]) -> datetime:
    """UTC_DATE, jamais LOCAL_DATE, vérifiée contre UTC_YEAR/MONTH/DAY."""
    brut = properties.get("UTC_DATE")
    if not isinstance(brut, str) or not _UTC_DATE.fullmatch(brut):
        raise PayloadError(f"{SOURCE} : UTC_DATE mal formé : {brut!r}")
    try:
        t = datetime.strptime(brut, "%Y-%m-%dT%H:%M:%S").replace(tzinfo=UTC)
    except ValueError:
        raise PayloadError(f"{SOURCE} : UTC_DATE invalide : {brut!r}") from None
    attendu = (t.year, t.month, t.day)
    recu = tuple(_entier(properties.get(k), k) for k in ("UTC_YEAR", "UTC_MONTH", "UTC_DAY"))
    if recu != attendu:
        raise PayloadError(f"{SOURCE} : UTC_DATE {brut} incohérent avec UTC_YEAR/MONTH/DAY")
    return t


def _flag(valeur: object, champ: str) -> str | None:
    if valeur is None:
        return None
    if not isinstance(valeur, str):
        raise PayloadError(f"{SOURCE}.{champ}_FLAG : flag non textuel {valeur!r}")
    return valeur.strip() or None


def parser(corps: bytes, identifiant: str) -> list[Heure]:
    """Extrait les heures d'une réponse `climate-hourly`, dans les unités ECCC.

    Pur : aucun réseau, aucun état. Tout écart (réponse paginée ou incomplète, autre station,
    UTC_DATE mal formé ou en double, valeur non numérique, direction hors 0..36) lève
    `PayloadError`, sans extraction partielle."""
    try:
        doc = json.loads(corps)
    except (ValueError, RecursionError):
        raise PayloadError(f"{SOURCE} : corps non JSON") from None
    if not isinstance(doc, dict) or doc.get("type") != "FeatureCollection":
        raise PayloadError(f"{SOURCE} : ce n'est pas une FeatureCollection")
    features = doc.get("features")
    if not isinstance(features, list):
        raise PayloadError(f"{SOURCE} : `features` absent")
    trouvees = _entier(doc.get("numberMatched"), "numberMatched")
    retournees = _entier(doc.get("numberReturned"), "numberReturned")
    if not trouvees == retournees == len(features):
        raise PayloadError(
            f"{SOURCE} : réponse paginée ou incomplète "
            f"(matched {trouvees}, returned {retournees}, features {len(features)})"
        )
    heures: dict[datetime, Heure] = {}
    for feature in features:
        properties = feature.get("properties") if isinstance(feature, dict) else None
        if not isinstance(properties, dict):
            raise PayloadError(f"{SOURCE} : feature sans `properties`")
        if properties.get("CLIMATE_IDENTIFIER") != identifiant:
            raise PayloadError(
                f"{SOURCE} : CLIMATE_IDENTIFIER {properties.get('CLIMATE_IDENTIFIER')!r} "
                f"au lieu de {identifiant!r}"
            )
        t = _heure(properties)
        if t in heures:
            raise PayloadError(f"{SOURCE} : UTC_DATE en double {t.isoformat()}")
        champs: dict[str, Valeur] = {}
        for champ in CHAMPS:
            if champ not in properties or f"{champ}_FLAG" not in properties:
                raise PayloadError(f"{SOURCE} : champ {champ} ou son flag absent")
            champs[champ] = (
                _nombre(properties[champ], champ),
                _flag(properties[f"{champ}_FLAG"], champ),
            )
        direction = champs["WIND_DIRECTION"][0]
        if direction is not None and not 0 <= direction <= 36:
            raise PayloadError(f"{SOURCE}.WIND_DIRECTION : {direction} hors 0..36")
        heures[t] = Heure(t, champs)
    return list(heures.values())


def convertir(heures: list[Heure], plages: Mapping[str, tuple[float, float]]) -> list[Observation]:
    """Variables canoniques à partir des valeurs ECCC ; `plages` = (valid_min, valid_max)."""
    sorties: list[Observation] = []

    def ajouter(
        variable: str, t: datetime, valeur: float, flag: str | None, fenetre: bool = False
    ) -> None:
        flags = [f"ECCC_{flag}"] if flag else []
        bas, haut = plages[variable]
        if not bas <= valeur <= haut:
            flags.append("HORS_PLAGE")
        debut = t - timedelta(hours=1) if fenetre else None
        sorties.append(
            Observation(variable, t, valeur, debut, t if fenetre else None, tuple(flags))
        )

    for h in heures:
        t = h.valid_time
        for champ, variable in _INSTANTANEES:
            valeur, flag = h.champs[champ]
            if valeur is not None:
                ajouter(variable, t, valeur, flag)
        vitesse, flag_vitesse = h.champs["WIND_SPEED"]
        if vitesse is not None:
            ajouter("wind_speed_10m", t, kmh_to_ms(vitesse), flag_vitesse)
        direction, flag_direction = h.champs["WIND_DIRECTION"]
        # 0 = calme (ou vitesse nulle) : la direction n'existe pas, 0° serait le nord. Vitesse
        # absente (flag M) et direction présente : la direction mesurée est gardée.
        if direction is not None and direction > 0 and vitesse != 0:
            ajouter("wind_direction_10m", t, direction * 10.0 % 360.0, flag_direction)
        cumul, flag_cumul = h.champs["PRECIP_AMOUNT"]
        if cumul is not None:
            ajouter("precipitation_1h", t, cumul, flag_cumul, fenetre=True)
    return sorties


def _referentiel_variables(
    conn: Connection,
) -> tuple[dict[str, int], dict[str, tuple[float, float]]]:
    lignes = conn.execute(
        select(
            variables.c.code, variables.c.id, variables.c.valid_min, variables.c.valid_max
        ).where(variables.c.code.in_(VARIABLES))
    ).all()
    ids = {r.code: r.id for r in lignes}
    manquantes = sorted(set(VARIABLES) - set(ids))
    if manquantes:
        raise RuntimeError(f"variables absentes de la base (seed ?) : {manquantes}")
    return ids, {r.code: (r.valid_min, r.valid_max) for r in lignes}


def _inserer(
    conn: Connection, external_station_id: int, payload_id: int, corps: bytes, identifiant: str
) -> int:
    """Parse, convertit et insère ; renvoie le nombre de lignes nouvelles (idempotent)."""
    ids, plages = _referentiel_variables(conn)
    observations = convertir(parser(corps, identifiant), plages)
    if not observations:
        return 0
    requete = (
        insert(observations_external)
        .values(
            [
                {
                    "external_station_id": external_station_id,
                    "variable_id": ids[o.variable],
                    "valid_time": o.valid_time,
                    "value": o.value,
                    "window_start": o.window_start,
                    "window_end": o.window_end,
                    "qc_flags": list(o.qc_flags),
                    "payload_id": payload_id,
                }
                for o in observations
            ]
        )
        .on_conflict_do_nothing(index_elements=["external_station_id", "variable_id", "valid_time"])
        .returning(observations_external.c.id)
    )
    return len(conn.execute(requete).all())


def collecter(
    engine: Engine,
    client: httpx.Client,
    maintenant: datetime,
    *,
    racine: Path | None = None,
    horloge: Callable[[], datetime] = lambda: datetime.now(UTC),
) -> Bilan:
    """Une passe sur les stations ECCC actives : fetch, archive (commit), puis parse + insert.

    Une transaction d'archive par station, avant toute interprétation ; le parse et
    l'insertion sont dans une transaction séparée. Un échec réseau ou de parse d'une station
    est compté et journalisé, sans empêcher les autres."""
    debut = debut_fenetre(maintenant)
    with engine.connect() as conn:
        stations = conn.execute(
            select(
                external_stations.c.id,
                external_stations.c.code,
                external_stations.c.network_station_id,
            )
            .where(external_stations.c.active, external_stations.c.network == "eccc")
            .order_by(external_stations.c.id)
        ).all()
    bilan = Bilan()
    for st in stations:
        bilan.appels += 1
        try:
            entree = recevoir(client, st.code, st.network_station_id, debut, horloge)
        except FetchError as e:
            bilan.echecs_reseau += 1
            log.warning("%s : %s", st.code, e)
            continue
        with engine.begin() as conn:
            bilan.nouveaux += archive.archiver_voisine(conn, entree, racine=racine)
        bilan.statuts[entree.http_status] += 1
        if entree.http_status != 200:
            continue
        try:
            with engine.begin() as conn:
                payload_id = conn.execute(
                    select(raw_payloads.c.id).where(raw_payloads.c.sha256 == entree.sha256)
                ).scalar_one()
                bilan.inserees += _inserer(
                    conn, st.id, payload_id, entree.body, st.network_station_id
                )
        except PayloadError as e:
            bilan.echecs_parse += 1
            log.warning("%s : payload non interprété : %s", st.code, e)
    return bilan


def rejouer(engine: Engine, racine: Path | None = None) -> Bilan:
    """Relit tous les payloads 200 archivés de la source et réinsère (idempotent).

    Le brut n'est jamais modifié : sert après une correction du parseur ou de la conversion."""
    bilan = Bilan()
    with engine.connect() as conn:
        stations = {
            r.code: r
            for r in conn.execute(
                select(
                    external_stations.c.id,
                    external_stations.c.code,
                    external_stations.c.network_station_id,
                )
            )
        }
        payloads = conn.execute(
            select(raw_payloads.c.id, raw_payloads.c.location, raw_payloads.c.blob_path)
            .where(
                raw_payloads.c.source == SOURCE,
                raw_payloads.c.http_status == 200,
                raw_payloads.c.quarantine_reason.is_(None),
            )
            .order_by(raw_payloads.c.id)
        ).all()
    for p in payloads:
        st = stations.get(p.location)
        if st is None:
            bilan.echecs_parse += 1
            log.warning("payload %s : station %r inconnue", p.id, p.location)
            continue
        corps = archive.lire_blob(p.blob_path, racine)
        try:
            with engine.begin() as conn:
                bilan.inserees += _inserer(conn, st.id, p.id, corps, st.network_station_id)
        except PayloadError as e:
            bilan.echecs_parse += 1
            log.warning("payload %s : non interprété : %s", p.id, e)
    return bilan
