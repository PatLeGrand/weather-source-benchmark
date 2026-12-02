"""API de lecture seule pour le front (#18). Toutes les dates sortent en UTC, suffixe `Z`.

Aucun score ni classement n'est exposé : sans observations station, `/api/scores` le dit.

Contrat :
- `/api/sources`, `statut` : « erreur » si un incident est plus récent que le dernier
  succès ; « inconnu » sans succès ; « ok » si le dernier payload HTTP 200 (hors quarantaine)
  a moins de `cadence_snapshot_h` (registre, recopié en base par le seed) + 1 h ; sinon
  « retard ».
- `/api/previsions`, `exclues` : sources actives sans valeur comparable pour la variable,
  `[{source, raison}]`, raison « variable non servie » ou « sémantique non tranchée »
  (`semantique: inconnue` dans le registre). Champ additif, trié par `source` ; une source
  exclue n'apparaît jamais dans `series`.
- `/api/observations` (#177) : mesures de la station du lieu, unité canonique, sur
  `]maintenant - heures, maintenant]`. Rien n'est filtré : chaque point porte `valide`
  (QC sans flag excluant **et** station en service, mêmes règles que l'appariement).
  `raison` explique l'absence de données exploitables, sinon `null`.
"""

import os
from collections.abc import Callable, Iterator
from datetime import UTC, date, datetime, time, timedelta
from typing import Annotated, Any

from fastapi import APIRouter, Depends, FastAPI, HTTPException, Query
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from sqlalchemy import Connection, Engine, and_, func, select, text
from sqlalchemy.exc import SQLAlchemyError

from wsb.db import create_engine_utc
from wsb.pipeline.appariement import ALGORITHME, en_service, qc_valide
from wsb.registry import Registre, load_registry
from wsb.schema import (
    job_runs,
    locations,
    observations,
    pairs,
    sensors,
    stations,
    variables,
)

ORIGINES_DEV = ["http://localhost:5173"]
# Marge au-delà de la cadence de collecte (`cadence_snapshot_h` du registre) avant « retard ».
MARGE_RETARD = timedelta(hours=1)
RAISON_NON_SERVIE = "variable non servie"
RAISON_SEMANTIQUE = "sémantique non tranchée"
HEURES_MAX = 240
# `/api/observations` : pourquoi aucune donnée exploitable n'est affichable.
SANS_STATION = "aucune station pour ce lieu"
NON_MESUREE = "variable non mesurée par la station"
PAS_EN_SERVICE = "station pas encore en service"
SANS_OBSERVATION = "aucune observation valide sur la période"


def iso_utc(dt: datetime | None) -> str | None:
    """ISO 8601 UTC à la seconde, suffixe `Z`. Refuse une date naïve plutôt que de deviner."""
    if dt is None:
        return None
    if dt.tzinfo is None:
        raise ValueError("date sans fuseau")
    return dt.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def statut_source(
    dernier_succes: datetime | None,
    dernier_incident: datetime | None,
    maintenant: datetime,
    cadence_h: int,
) -> str:
    """« ok » tant que le dernier succès date de moins de `cadence_h` + 1 h."""
    if dernier_incident is not None and (
        dernier_succes is None or dernier_incident > dernier_succes
    ):
        return "erreur"
    if dernier_succes is None:
        return "inconnu"
    seuil = timedelta(hours=cadence_h) + MARGE_RETARD
    return "ok" if maintenant - dernier_succes < seuil else "retard"


def raison_observations(
    station: str | None,
    mesuree: bool,
    mise_en_service: date | None,
    maintenant: datetime,
    valides: int,
) -> str | None:
    """Raison de l'absence d'observation exploitable, la plus en amont d'abord ; `None` sinon.

    `mise_en_service` est une date UTC : la station est en service dès 00:00 UTC ce jour-là.
    """
    if station is None:
        return SANS_STATION
    if not mesuree:
        return NON_MESUREE
    if mise_en_service is None or datetime.combine(mise_en_service, time(), UTC) > maintenant:
        return PAS_EN_SERVICE
    return SANS_OBSERVATION if valides == 0 else None


def sources_exclues(registre: Registre, actives: set[str], variable: str) -> list[dict[str, str]]:
    """Sources actives sans valeur comparable pour `variable`, triées, avec la raison."""
    exclues = []
    for s in registre.sources():
        if s.id not in actives:
            continue
        servie = s.variables.get(variable)
        if servie is None:
            exclues.append({"source": s.id, "raison": RAISON_NON_SERVIE})
        elif servie.semantique == "inconnue":
            exclues.append({"source": s.id, "raison": RAISON_SEMANTIQUE})
    return sorted(exclues, key=lambda e: e["source"])


# Une source = un couple fournisseur/modèle actif. Les appels sont journalisés par fournisseur
# (compteur partagé par ses modèles). Un incident avec payload (erreur HTTP) vise la source de
# ce payload ; sans payload (réseau, délai), il vise tous les modèles du fournisseur.
# Complétude 24 h glissantes, même règle que `wsb.completude` : un créneau de cadence couvert
# par lieu actif.
_SOURCES = text("""
    WITH src AS (
        SELECT p.id AS provider_id, p.code || '/' || m.code AS source,
               p.name || ' - ' || m.name AS nom, m.snapshot_every_h
        FROM provider_models m JOIN providers p ON p.id = m.provider_id
        WHERE m.active AND p.active
    ),
    inc AS (
        SELECT i.provider_id, i.occurred_at, r.source
        FROM provider_incidents i LEFT JOIN raw_payloads r ON r.id = i.payload_id
        WHERE i.occurred_at <= :maintenant
    )
    SELECT s.source, s.nom, s.snapshot_every_h,
        (SELECT max(r.fetched_at) FROM raw_payloads r
         WHERE r.source = s.source AND r.http_status = 200 AND r.quarantine_reason IS NULL
           AND r.fetched_at <= :maintenant) AS dernier_succes,
        (SELECT max(i.occurred_at) FROM inc i WHERE i.provider_id = s.provider_id
           AND (i.source IS NULL OR i.source = s.source)) AS dernier_incident,
        (SELECT count(*) FROM provider_calls c WHERE c.provider_id = s.provider_id
           AND c.called_at > :debut AND c.called_at <= :maintenant) AS appels,
        (SELECT count(*) FROM inc i WHERE i.provider_id = s.provider_id
           AND (i.source IS NULL OR i.source = s.source) AND i.occurred_at > :debut)
            AS incidents,
        (SELECT count(DISTINCT (r.location, floor(extract(epoch FROM (r.fetched_at - :debut))
                                                   / (s.snapshot_every_h * 3600.0))))
         FROM raw_payloads r JOIN locations l ON l.code = r.location AND l.active
         WHERE r.source = s.source AND r.http_status = 200 AND r.quarantine_reason IS NULL
           AND r.fetched_at >= :debut AND r.fetched_at < :maintenant) AS creneaux,
        (SELECT count(*) FROM locations l WHERE l.active)
            * ceil(24.0 / s.snapshot_every_h) AS attendus
    FROM src s
    ORDER BY s.source
""")

# Dernier run de chaque source qui contient la variable (un run plus récent sans elle ne
# masque pas la série ; `emis_le` reste celle du run affiché). Émission inconnue (snapshot) :
# le contrat impose une date, l'heure de collecte en tient lieu.
_PREVISIONS = text("""
    WITH runs AS (
        SELECT DISTINCT ON (r.provider_model_id)
               r.id, r.provider_model_id, coalesce(r.issued_at, r.fetched_at) AS emis_le
        FROM forecast_runs r
        WHERE r.location_id = :lieu AND r.fetched_at <= :maintenant
          AND EXISTS (SELECT 1 FROM forecasts f WHERE f.run_id = r.id
                      AND f.variable_id = :variable)
        ORDER BY r.provider_model_id, coalesce(r.issued_at, r.fetched_at) DESC,
                 r.fetched_at DESC, r.id DESC
    )
    SELECT p.code || '/' || m.code AS source, mo.code AS modele, runs.emis_le,
           f.valid_time, f.value
    FROM runs
    JOIN provider_models m ON m.id = runs.provider_model_id AND m.active
    JOIN providers p ON p.id = m.provider_id AND p.active
    LEFT JOIN models mo ON mo.id = m.model_id
    JOIN forecasts f ON f.run_id = runs.id AND f.variable_id = :variable
        AND f.valid_time >= :maintenant AND f.valid_time <= :fin
    ORDER BY source, f.valid_time
""")


def _derniere_fin(conn: Connection, job: str) -> datetime | None:
    requete = select(func.max(job_runs.c.finished_at)).where(
        job_runs.c.job == job, job_runs.c.status == "succes"
    )
    valeur: datetime | None = conn.execute(requete).scalar_one()
    return valeur


_ACTIVES = text("""
    SELECT p.code || '/' || m.code AS source
    FROM provider_models m JOIN providers p ON p.id = m.provider_id
    WHERE m.active AND p.active
""")


def creer_app(
    engine: Engine | None = None,
    horloge: Callable[[], datetime] | None = None,
    registre: Registre | None = None,
) -> FastAPI:
    """`engine`, `horloge` et `registre` injectables pour les tests ; sinon `DATABASE_URL`
    et `config/providers.yaml`, chargés au premier appel."""
    docs = os.environ.get("WSB_API_DOCS") == "1"
    app = FastAPI(
        title="wsb — API de lecture",
        docs_url="/docs" if docs else None,
        redoc_url=None,
        openapi_url="/openapi.json" if docs else None,
    )
    app.add_middleware(
        CORSMiddleware, allow_origins=ORIGINES_DEV, allow_methods=["GET"], allow_headers=[]
    )
    etat: dict[str, Engine] = {} if engine is None else {"engine": engine}
    cache_registre: dict[str, Registre] = {} if registre is None else {"r": registre}

    def le_registre() -> Registre:
        if "r" not in cache_registre:
            cache_registre["r"] = load_registry()
        return cache_registre["r"]

    def maintenant() -> datetime:
        instant = horloge() if horloge else datetime.now(UTC)
        return instant.astimezone(UTC)

    def moteur() -> Engine:
        if "engine" not in etat:
            etat["engine"] = create_engine_utc(pool_pre_ping=True)
        return etat["engine"]

    def connexion() -> Iterator[Connection]:
        with moteur().connect() as conn:
            yield conn

    Conn = Annotated[Connection, Depends(connexion)]
    api = APIRouter(prefix="/api")

    @api.get("/sante")
    def sante() -> JSONResponse:
        instant = maintenant()
        corps: dict[str, Any] = {
            "statut": "ok",
            "base": True,
            "derniere_collecte": None,
            "derniere_normalisation": None,
            "genere_le": iso_utc(instant),
        }
        try:
            with moteur().connect() as conn:
                corps["derniere_collecte"] = iso_utc(_derniere_fin(conn, "collecte"))
                corps["derniere_normalisation"] = iso_utc(_derniere_fin(conn, "normalisation"))
        except (SQLAlchemyError, RuntimeError):
            corps.update(statut="erreur", base=False)
            return JSONResponse(corps, status_code=503)
        return JSONResponse(corps)

    @api.get("/sources")
    def sources(conn: Conn) -> list[dict[str, Any]]:
        instant = maintenant()
        params = {"maintenant": instant, "debut": instant - timedelta(hours=24)}
        resultat = []
        for ligne in conn.execute(_SOURCES, params).mappings():
            attendus = float(ligne["attendus"])
            completude = (
                round(min(100.0, 100 * ligne["creneaux"] / attendus), 1) if attendus else None
            )
            resultat.append(
                {
                    "id": ligne["source"],
                    "nom": ligne["nom"],
                    "statut": statut_source(
                        ligne["dernier_succes"],
                        ligne["dernier_incident"],
                        instant,
                        int(ligne["snapshot_every_h"]),
                    ),
                    "derniere_collecte": iso_utc(ligne["dernier_succes"]),
                    "appels_24h": int(ligne["appels"]),
                    "incidents_24h": int(ligne["incidents"]),
                    "completude_24h": completude,
                }
            )
        return resultat

    @api.get("/lieux")
    def lieux(conn: Conn) -> list[dict[str, Any]]:
        requete = (
            select(locations.c.code, locations.c.name, locations.c.lat, locations.c.lon)
            .where(locations.c.active)
            .order_by(locations.c.code)
        )
        return [
            {"code": r.code, "nom": r.name, "lat": r.lat, "lon": r.lon}
            for r in conn.execute(requete)
        ]

    @api.get("/variables")
    def liste_variables(conn: Conn) -> list[dict[str, Any]]:
        requete = (
            select(variables.c.code, variables.c.name, variables.c.unit)
            .where(variables.c.active)
            .order_by(variables.c.code)
        )
        return [{"code": r.code, "nom": r.name, "unite": r.unit} for r in conn.execute(requete)]

    def lieu_et_variable(conn: Connection, lieu: str, variable: str) -> tuple[int, Any]:
        """Id du lieu actif et ligne (id, unit) de la variable active ; 404 sinon."""
        lieu_id = conn.execute(
            select(locations.c.id).where(locations.c.code == lieu, locations.c.active)
        ).scalar_one_or_none()
        if lieu_id is None:
            raise HTTPException(404, f"lieu inconnu : {lieu}")
        var = conn.execute(
            select(variables.c.id, variables.c.unit).where(
                variables.c.code == variable, variables.c.active
            )
        ).one_or_none()
        if var is None:
            raise HTTPException(404, f"variable inconnue : {variable}")
        return int(lieu_id), var

    @api.get("/previsions")
    def previsions(
        conn: Conn,
        lieu: Annotated[str, Query(min_length=1)],
        variable: Annotated[str, Query(min_length=1)],
        heures: Annotated[int, Query(ge=1, le=HEURES_MAX)] = 48,
    ) -> dict[str, Any]:
        lieu_id, var = lieu_et_variable(conn, lieu, variable)
        instant = maintenant()
        params = {
            "lieu": lieu_id,
            "variable": var.id,
            "maintenant": instant,
            "fin": instant + timedelta(hours=heures),
        }
        actives = set(conn.execute(_ACTIVES).scalars())
        exclues = sources_exclues(le_registre(), actives, variable)
        # Le registre fait foi : une source exclue ne figure jamais dans `series`, même si
        # des prévisions plus anciennes existent en base.
        ecartees = {e["source"] for e in exclues}
        series: dict[str, dict[str, Any]] = {}
        for ligne in conn.execute(_PREVISIONS, params).mappings():
            if ligne["source"] in ecartees:
                continue
            serie = series.setdefault(
                ligne["source"],
                {
                    "source": ligne["source"],
                    "modele": ligne["modele"],
                    "emis_le": iso_utc(ligne["emis_le"]),
                    "points": [],
                },
            )
            serie["points"].append({"t": iso_utc(ligne["valid_time"]), "v": ligne["value"]})
        return {
            "lieu": lieu,
            "variable": variable,
            "unite": var.unit,
            "series": list(series.values()),
            "exclues": exclues,
        }

    @api.get("/observations")
    def liste_observations(
        conn: Conn,
        lieu: Annotated[str, Query(min_length=1)],
        variable: Annotated[str, Query(min_length=1)],
        heures: Annotated[int, Query(ge=1, le=HEURES_MAX)] = 48,
    ) -> dict[str, Any]:
        lieu_id, var = lieu_et_variable(conn, lieu, variable)
        instant = maintenant()
        debut = instant - timedelta(hours=heures)
        # Une station par lieu en pratique (le seed crée le lieu depuis la station). Sinon :
        # celle qui a un capteur pour la variable (actif d'abord), puis par code.
        capteur = (
            select(sensors.c.active)
            .where(sensors.c.station_id == stations.c.id, sensors.c.variable_id == var.id)
            .scalar_subquery()
        )
        station = conn.execute(
            select(
                stations.c.id,
                stations.c.code,
                stations.c.commissioned_on,
                capteur.is_not(None).label("mesuree"),
            )
            .where(stations.c.location_id == lieu_id, stations.c.active)
            .order_by(capteur.is_(True).desc(), capteur.is_not(None).desc(), stations.c.code)
            .limit(1)
        ).one_or_none()
        points: list[dict[str, Any]] = []
        mesuree = False
        if station is not None:
            # Un capteur désactivé garde son historique : la variable reste « mesurée ».
            mesuree = bool(station.mesuree)
            # Observations flaggées ou antérieures à la mise en service : renvoyées, marquées.
            requete = (
                select(
                    observations.c.valid_time,
                    observations.c.value,
                    and_(qc_valide(), en_service()).label("valide"),
                )
                .select_from(
                    observations.join(stations, stations.c.id == observations.c.station_id)
                )
                .where(
                    observations.c.station_id == station.id,
                    observations.c.variable_id == var.id,
                    observations.c.valid_time > debut,
                    observations.c.valid_time <= instant,
                )
                .order_by(observations.c.valid_time)
            )
            points = [
                {"t": iso_utc(r.valid_time), "v": r.value, "valide": bool(r.valide)}
                for r in conn.execute(requete)
            ]
        mise_en_service = station.commissioned_on if station is not None else None
        return {
            "lieu": lieu,
            "variable": variable,
            "unite": var.unit,
            "station": station.code if station is not None else None,
            "mise_en_service": mise_en_service.isoformat() if mise_en_service else None,
            "debut": iso_utc(debut),
            "fin": iso_utc(instant),
            "points": points,
            "raison": raison_observations(
                station.code if station is not None else None,
                mesuree or bool(points),
                mise_en_service,
                instant,
                sum(p["valide"] for p in points),
            ),
        }

    @api.get("/scores")
    def scores(conn: Conn) -> dict[str, Any]:
        # Paires exploitables seulement : QC valide et station en service (#158).
        n = int(
            conn.execute(
                select(func.count())
                .select_from(pairs)
                .where(pairs.c.algorithm_version == ALGORITHME, pairs.c.qc_ok.is_(True))
            ).scalar_one()
        )
        # Sans intervalle de confiance (Phase 1), aucun chiffre de score n'est publié.
        raison = (
            "observations station non disponibles"
            if n == 0
            else "intervalles de confiance non disponibles"
        )
        return {"disponible": False, "raison": raison, "paires": n}

    app.include_router(api)
    return app
