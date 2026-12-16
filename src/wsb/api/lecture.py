"""API de lecture seule pour le front (#18). Toutes les dates sortent en UTC, suffixe `Z`.

Aucun calcul ici : on lit ce que les jobs ont écrit. Aucune valeur de classement sans IC.

Contrat :
- `/api/sources`, `statut` : « erreur » si un incident est plus récent que le dernier
  succès ; « inconnu » sans succès ; « ok » si le dernier payload HTTP 200 (hors quarantaine)
  a moins de `cadence_snapshot_h` (registre, recopié en base par le seed) + 1 h ; sinon
  « retard ».
- `/api/stations` (#264) : stations actives, `source` normalisée (`wu-pws/<id>` ou
  `station:<code>`), `derniere_collecte` (dernière réponse HTTP 200 hors quarantaine),
  `derniere_observation` (dernière heure valide : QC et mise en service, comme l'appariement).
  Heure attendue = dernière heure close (`maintenant - CLOTURE`, tronquée à l'heure) ;
  `statut` « ok » si la dernière observation date au plus d'une heure avant, sinon « retard » ;
  « inconnu » avant la mise en service ou sans observation valide. `completude_24h` : heures
  avec au moins une observation valide sur les 24 heures closes, rapportées aux heures
  postérieures à la mise en service (`null` s'il n'y en a aucune).
- `/api/previsions`, `exclues` : sources actives sans valeur comparable pour la variable,
  `[{source, raison}]`, raison « variable non servie » ou « sémantique non tranchée »
  (`semantique: inconnue` dans le registre). Champ additif, trié par `source` ; une source
  exclue n'apparaît jamais dans `series`.
- `/api/observations` (#177) : mesures de la station du lieu, unité canonique, sur
  `]maintenant - heures, maintenant]`. Rien n'est filtré : chaque point porte `valide`
  (QC sans flag excluant **et** station en service, mêmes règles que l'appariement).
  `raison` explique l'absence de données exploitables, sinon `null`.
- `/api/scores` (#203) : filtres facultatifs `variable`, `lead_bin`, `fenetre` (`30j`, `90j`,
  `cumul`). `{disponible, raison, paires, cellules}` ; `disponible` vrai dès qu'une cellule
  existe, sinon `raison` (`cellules` vide). Une cellule = (variable, tranche, fenêtre), dernière
  période de `metric_aggregates` (strate `toutes`), avec `sources` triées par code (pas un
  rang) : `mae`, `rmse`, `biais` = `{valeur, ic_bas, ic_haut}` (IC `null` sans IC 95 %), `n`,
  `statut`, `p_meilleur` (`reliability_scores`, `null` sans IC du MAE ou sans calcul), `classee`
  (vrai seulement si `statut` ok, IC et P(meilleur) présents). Pas de lieu : les scores
  agrègent les stations.
- `/api/selections` (#203) : mêmes filtres. `{disponible, raison, decisions}` ; dernière décision
  par cellule (`wsb.pipeline.selections`) : `statut` (`selected`, `tied`, `insufficient_data`),
  `source` (code, `null` hors `selected`), `p_meilleur`, `candidats` (`source`, `n`, `mae`,
  `mae_ic_bas/haut`, `p_meilleur`), `motif`, `periode_debut/fin`, `decide_le`,
  `valide_jusqu_au`, `algorithm_version`, `expiree` (`valide_jusqu_au` < maintenant).
  `score` (`mae` ou `ets`) et `seuil` (mm, ETS seulement) ; pour la pluie (#257, score `ets`),
  chaque candidat ajoute `ets`, `d_ets` (premier moins la source), `d_ets_ic_bas/haut` et
  `p_bh`, et `mae*` valent `null`.
- `/api/meteo` (#266) : `lieu`, `heures` (défaut 48). Prévision composée selon la règle de
  `wsb.api.meteo` (fenêtre `90j`) pour les variables `VARIABLES_METEO` (pas de pression ni de
  direction du vent). Par variable : `points` (`t`, `v`, `lead_bin`, `statut` de la cellule ou
  `null` sans décision, `expiree`, `mode` `source_retenue` | `mediane_indiscernables` |
  `mediane_toutes`, `sources` utilisées, `repli` = pourquoi la règle n'a pas pu s'appliquer),
  `decisions` (tranche → décision au format de `/api/selections`, pour le « pourquoi » : MAE,
  IC 95 %, P(meilleur)), `a_part` (sources sans heure d'émission, jamais classées ni dans une
  médiane, `collecte_le`) et `exclues` (comme `/api/previsions`).
"""

import os
from collections.abc import Callable, Iterator, Mapping, Sequence
from datetime import UTC, date, datetime, time, timedelta
from typing import Annotated, Any, Literal, get_args

from fastapi import APIRouter, Depends, FastAPI, HTTPException, Query
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from sqlalchemy import Connection, Engine, RowMapping, Select, and_, func, select, text
from sqlalchemy.exc import SQLAlchemyError

from wsb.api.meteo import (
    FENETRE_METEO,
    VARIABLES_METEO,
    Cellule,
    Point,
    Serie,
    composer,
    indiscernables_du_motif,
)
from wsb.db import create_engine_utc
from wsb.pipeline.appariement import ALGORITHME, en_service, qc_valide
from wsb.pipeline.fiabilite import ALGORITHME as ALGORITHME_FIABILITE
from wsb.pipeline.metriques import ALGORITHME as ALGORITHME_METRIQUES
from wsb.pipeline.observations import CLOTURE, source_station
from wsb.pipeline.rapport import groupes_modeles
from wsb.pipeline.selections import DecisionJournalisee, dernieres_decisions
from wsb.registry import Registre, load_registry
from wsb.schema import (
    FENETRES_DECISION,
    LEAD_BINS,
    job_runs,
    locations,
    metric_aggregates,
    models,
    observations,
    pairs,
    provider_models,
    providers,
    raw_payloads,
    reliability_scores,
    sensors,
    stations,
    variables,
)

LeadBin = Literal["0-6", "6-24", "24-48", "48-72", "72+"]
FenetreScore = Literal["30j", "90j", "cumul"]
assert get_args(LeadBin) == LEAD_BINS
assert get_args(FenetreScore) == FENETRES_DECISION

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
HEURES_COMPLETUDE = 24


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


def heure_attendue(maintenant: datetime) -> datetime:
    """Dernière heure normalisable : l'heure H n'est close qu'à H + `CLOTURE`."""
    return (maintenant - CLOTURE).astimezone(UTC).replace(minute=0, second=0, microsecond=0)


def en_service_le(mise_en_service: date | None, instant: datetime) -> bool:
    """Vrai dès 00:00 UTC le jour de la mise en service (date UTC)."""
    return mise_en_service is not None and datetime.combine(mise_en_service, time(), UTC) <= instant


def statut_station(
    derniere_observation: datetime | None, mise_en_service: date | None, maintenant: datetime
) -> str:
    """« ok » si la dernière heure observée valide date au plus d'une heure avant l'attendue.

    « inconnu » avant la mise en service ou sans aucune heure valide.
    """
    if not en_service_le(mise_en_service, maintenant) or derniere_observation is None:
        return "inconnu"
    return "ok" if derniere_observation >= heure_attendue(maintenant) - MARGE_RETARD else "retard"


def heures_attendues(mise_en_service: date | None, fin: datetime) -> int:
    """Heures de `]fin - 24 h, fin]` postérieures à la mise en service (0 à 24)."""
    if mise_en_service is None:
        return 0
    debut = datetime.combine(mise_en_service, time(), UTC)
    return max(0, min(HEURES_COMPLETUDE, int((fin - debut) // timedelta(hours=1))))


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
               r.id, r.provider_model_id, coalesce(r.issued_at, r.fetched_at) AS emis_le,
               r.issued_at IS NOT NULL AS emission_connue
        FROM forecast_runs r
        WHERE r.location_id = :lieu AND r.fetched_at <= :maintenant
          AND EXISTS (SELECT 1 FROM forecasts f WHERE f.run_id = r.id
                      AND f.variable_id = :variable)
        ORDER BY r.provider_model_id, coalesce(r.issued_at, r.fetched_at) DESC,
                 r.fetched_at DESC, r.id DESC
    )
    SELECT p.code || '/' || m.code AS source, mo.code AS modele, runs.emis_le,
           runs.emission_connue, f.valid_time, f.value
    FROM runs
    JOIN provider_models m ON m.id = runs.provider_model_id AND m.active
    JOIN providers p ON p.id = m.provider_id AND p.active
    LEFT JOIN models mo ON mo.id = m.model_id
    JOIN forecasts f ON f.run_id = runs.id AND f.variable_id = :variable
        AND f.valid_time >= :maintenant AND f.valid_time <= :fin
    ORDER BY source, f.valid_time
""")


def _requete_scores(
    variable_id: int | None, lead_bin: str | None, fenetre: str | None
) -> Select[Any]:
    """Dernière période de chaque cellule (variable, tranche, fenêtre glissante), strate
    `toutes`, une ligne par source ; P(meilleur) jointe si `reliability_scores` a la même
    période. Lecture seule : rien n'est calculé ici.

    La dernière période est la plus récente fin, puis le plus récent début à cette fin : des
    lignes de même fin mais de début différent (cumul calculé par source) ne sont pas mêlées.
    """
    ma, rs = metric_aggregates, reliability_scores
    filtres = [
        ma.c.algorithm_version == ALGORITHME_METRIQUES,
        ma.c.strate_type == "toutes",
        ma.c.fenetre.in_(FENETRES_DECISION),
    ]
    if variable_id is not None:
        filtres.append(ma.c.variable_id == variable_id)
    if lead_bin is not None:
        filtres.append(ma.c.lead_bin == lead_bin)
    if fenetre is not None:
        filtres.append(ma.c.fenetre == fenetre)
    fin = (
        select(
            ma.c.variable_id,
            ma.c.lead_bin,
            ma.c.fenetre,
            func.max(ma.c.period_end).label("fin"),
        )
        .where(*filtres)
        .group_by(ma.c.variable_id, ma.c.lead_bin, ma.c.fenetre)
        .subquery()
    )
    derniere = (
        select(
            ma.c.variable_id,
            ma.c.lead_bin,
            ma.c.fenetre,
            ma.c.period_end.label("fin"),
            func.max(ma.c.period_start).label("debut"),
        )
        .join(
            fin,
            and_(
                ma.c.variable_id == fin.c.variable_id,
                ma.c.lead_bin == fin.c.lead_bin,
                ma.c.fenetre == fin.c.fenetre,
                ma.c.period_end == fin.c.fin,
            ),
        )
        .where(*filtres)
        .group_by(ma.c.variable_id, ma.c.lead_bin, ma.c.fenetre, ma.c.period_end)
        .subquery()
    )
    requete = (
        select(
            variables.c.code.label("variable"),
            variables.c.unit.label("unite"),
            ma.c.lead_bin,
            ma.c.fenetre,
            ma.c.period_start,
            ma.c.period_end,
            (providers.c.code + "/" + provider_models.c.code).label("source"),
            models.c.code.label("modele"),
            ma.c.n,
            ma.c.statut,
            ma.c.me,
            ma.c.me_ci_low,
            ma.c.me_ci_high,
            ma.c.mae,
            ma.c.mae_ci_low,
            ma.c.mae_ci_high,
            ma.c.rmse,
            ma.c.rmse_ci_low,
            ma.c.rmse_ci_high,
            rs.c.p_meilleur,
            rs.c.n_instants,
        )
        .select_from(
            ma.join(
                derniere,
                and_(
                    ma.c.variable_id == derniere.c.variable_id,
                    ma.c.lead_bin == derniere.c.lead_bin,
                    ma.c.fenetre == derniere.c.fenetre,
                    ma.c.period_end == derniere.c.fin,
                    ma.c.period_start == derniere.c.debut,
                ),
            )
            .join(variables, variables.c.id == ma.c.variable_id)
            .join(provider_models, provider_models.c.id == ma.c.provider_model_id)
            .join(providers, providers.c.id == provider_models.c.provider_id)
            .outerjoin(models, models.c.id == provider_models.c.model_id)
            .outerjoin(
                rs,
                and_(
                    rs.c.algorithm_version == ALGORITHME_FIABILITE,
                    rs.c.variable_id == ma.c.variable_id,
                    rs.c.lead_bin == ma.c.lead_bin,
                    rs.c.fenetre == ma.c.fenetre,
                    rs.c.period_start == ma.c.period_start,
                    rs.c.period_end == ma.c.period_end,
                    rs.c.provider_model_id == ma.c.provider_model_id,
                ),
            )
        )
        .where(ma.c.algorithm_version == ALGORITHME_METRIQUES, ma.c.strate_type == "toutes")
    )
    if variable_id is not None:
        requete = requete.where(ma.c.variable_id == variable_id)
    if lead_bin is not None:
        requete = requete.where(ma.c.lead_bin == lead_bin)
    if fenetre is not None:
        requete = requete.where(ma.c.fenetre == fenetre)
    return requete


def _metrique(valeur: float, bas: float | None, haut: float | None) -> dict[str, float | None]:
    return {"valeur": valeur, "ic_bas": bas, "ic_haut": haut}


def cellules_scores(lignes: Sequence[Mapping[str, Any]]) -> list[dict[str, Any]]:
    """Regroupe les lignes SQL par cellule. Sans IC du MAE, la P(meilleur) n'est pas exposée
    et la source n'est pas `classee` : aucune valeur de classement sans intervalle.

    Chaque source porte son modèle sous-jacent (`modele`, None = inconnu) et `modele_partage` ;
    `modeles` regroupe les sources de la cellule par modèle (#210) : des sources du même
    modèle ne sont pas des avis indépendants."""
    cellules: dict[tuple[str, str, str], dict[str, Any]] = {}
    for r in lignes:
        cle = (r["variable"], r["lead_bin"], r["fenetre"])
        cellule = cellules.setdefault(
            cle,
            {
                "variable": r["variable"],
                "unite": r["unite"],
                "lead_bin": r["lead_bin"],
                "fenetre": r["fenetre"],
                "periode_debut": iso_utc(r["period_start"]),
                "periode_fin": iso_utc(r["period_end"]),
                "n_instants": r["n_instants"],
                "sources": [],
            },
        )
        if cellule["n_instants"] is None:
            cellule["n_instants"] = r["n_instants"]
        avec_ic = r["mae_ci_low"] is not None and r["mae_ci_high"] is not None
        p = r["p_meilleur"] if avec_ic else None
        cellule["sources"].append(
            {
                "source": r["source"],
                "modele": r.get("modele"),
                "n": int(r["n"]),
                "statut": r["statut"],
                "classee": r["statut"] == "ok" and avec_ic and p is not None,
                "mae": _metrique(r["mae"], r["mae_ci_low"], r["mae_ci_high"]),
                "rmse": _metrique(r["rmse"], r["rmse_ci_low"], r["rmse_ci_high"]),
                "biais": _metrique(r["me"], r["me_ci_low"], r["me_ci_high"]),
                "p_meilleur": p,
            }
        )
    for cellule in cellules.values():
        cellule["sources"].sort(key=lambda s: s["source"])  # ordre alphabétique, pas un rang
        par_source = {s["source"]: s["modele"] for s in cellule["sources"]}
        groupes = groupes_modeles(par_source, par_source)
        partages = {m for m, membres in groupes if m is not None and len(membres) > 1}
        for src in cellule["sources"]:
            src["modele_partage"] = src["modele"] in partages
        cellule["modeles"] = [{"modele": m, "sources": membres} for m, membres in groupes]
    return sorted(
        cellules.values(),
        key=lambda c: (c["variable"], LEAD_BINS.index(c["lead_bin"]), c["fenetre"]),
    )


def expiree(valide_jusqu_au: datetime, maintenant: datetime) -> bool:
    return valide_jusqu_au < maintenant


def decision_json(
    d: DecisionJournalisee,
    variables_codes: Mapping[int, str],
    sources_codes: Mapping[int, str],
    maintenant: datetime,
) -> dict[str, Any]:
    """Une décision du journal telle quelle ; pas de P(meilleur) exposée sans IC.

    Score `mae` : P(meilleur) seulement avec l'IC du MAE. Score `ets` (#257, pluie) : champs
    `ets`, `d_ets` (premier moins la source), son IC et `p_bh` ; P(meilleur) seulement si la
    décision n'est pas `insufficient_data` (chaque différence au premier a alors son IC).
    """
    ets = d.score == "ets"
    candidats = []
    for c in d.candidats:
        candidat: dict[str, Any] = {
            "source": sources_codes.get(c.provider_model_id, str(c.provider_model_id)),
            "n": c.n,
            "mae": c.mae,
            "mae_ic_bas": c.mae_ci_low,
            "mae_ic_haut": c.mae_ci_high,
        }
        if ets:
            avec_ic = d.status != "insufficient_data" and c.ets is not None
            candidat |= {
                "p_meilleur": c.p_meilleur if avec_ic else None,
                "ets": c.ets,
                "d_ets": c.d_ets,
                "d_ets_ic_bas": c.d_ets_ci_low,
                "d_ets_ic_haut": c.d_ets_ci_high,
                "p_bh": c.p_bh,
            }
        else:
            candidat["p_meilleur"] = c.p_meilleur if c.mae_ci_low is not None else None
        candidats.append(candidat)
    retenue = d.provider_model_id
    return {
        "variable": variables_codes.get(d.variable_id, str(d.variable_id)),
        "lead_bin": d.lead_bin,
        "fenetre": d.fenetre,
        "score": d.score,
        "seuil": d.seuil,
        "statut": d.status,
        "source": None if retenue is None else sources_codes.get(retenue, str(retenue)),
        "p_meilleur": d.p_meilleur,
        "candidats": candidats,
        "motif": d.motif,
        "periode_debut": iso_utc(d.period_start),
        "periode_fin": iso_utc(d.period_end),
        "decide_le": iso_utc(d.decide_le),
        "valide_jusqu_au": iso_utc(d.valide_jusqu_au),
        "algorithm_version": d.algorithm_version,
        "expiree": expiree(d.valide_jusqu_au, maintenant),
    }


def cellule_meteo(
    d: DecisionJournalisee, sources_codes: Mapping[int, str], maintenant: datetime
) -> Cellule:
    """Décision du journal → cellule de `wsb.api.meteo` (codes sources, indiscernables)."""
    retenue = d.provider_model_id
    indiscernables = None
    if d.status == "tied":
        candidats = [sources_codes.get(c.provider_model_id, "") for c in d.candidats]
        indiscernables = indiscernables_du_motif(d.motif, candidats)
    return Cellule(
        d.status,
        None if retenue is None else sources_codes.get(retenue, str(retenue)),
        expiree(d.valide_jusqu_au, maintenant),
        indiscernables,
    )


def point_json(p: Point) -> dict[str, Any]:
    return {
        "t": iso_utc(p.t),
        "v": p.valeur,
        "lead_bin": p.lead_bin,
        "statut": p.statut,
        "expiree": p.expiree,
        "mode": p.mode,
        "sources": list(p.sources),
        "repli": p.repli,
    }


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

    @api.get("/stations")
    def liste_stations(conn: Conn) -> list[dict[str, Any]]:
        instant = maintenant()
        fin = heure_attendue(instant)
        valide = and_(qc_valide(), en_service())
        jointure = observations.join(stations, stations.c.id == observations.c.station_id)
        resultat = []
        for st in conn.execute(
            select(stations.c.id, stations.c.code, stations.c.commissioned_on, locations.c.name)
            .join(locations, locations.c.id == stations.c.location_id)
            .where(stations.c.active)
            .order_by(stations.c.code)
        ):
            source = source_station(conn, st.code)
            derniere_collecte = conn.execute(
                select(func.max(raw_payloads.c.fetched_at)).where(
                    raw_payloads.c.source == source,
                    raw_payloads.c.http_status == 200,
                    raw_payloads.c.quarantine_reason.is_(None),
                    raw_payloads.c.fetched_at <= instant,
                )
            ).scalar_one()
            de_la_station = (observations.c.station_id == st.id, valide)
            derniere_observation = conn.execute(
                select(func.max(observations.c.valid_time))
                .select_from(jointure)
                .where(*de_la_station, observations.c.valid_time <= instant)
            ).scalar_one()
            # Une heure compte si au moins une variable y a une observation valide. La fenêtre
            # porte sur l'heure tronquée (en UTC, indépendamment du fuseau de session) : une
            # mesure à H:30 compte pour H, jamais pour une heure hors des 24 attendues.
            heure = func.date_trunc("hour", observations.c.valid_time, "UTC")
            heures = conn.execute(
                select(func.count(func.distinct(heure)))
                .select_from(jointure)
                .where(
                    *de_la_station,
                    heure > fin - timedelta(hours=HEURES_COMPLETUDE),
                    heure <= fin,
                )
            ).scalar_one()
            attendues = heures_attendues(st.commissioned_on, fin)
            resultat.append(
                {
                    "code": st.code,
                    "nom": st.name,
                    "source": source,
                    "mise_en_service": (
                        st.commissioned_on.isoformat() if st.commissioned_on else None
                    ),
                    "statut": statut_station(derniere_observation, st.commissioned_on, instant),
                    "derniere_collecte": iso_utc(derniere_collecte),
                    "derniere_observation": iso_utc(derniere_observation),
                    "completude_24h": (
                        round(min(100.0, 100 * heures / attendues), 1) if attendues else None
                    ),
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
        lignes, exclues = lignes_previsions(conn, lieu_id, var.id, variable, maintenant(), heures)
        series: dict[str, dict[str, Any]] = {}
        for ligne in lignes:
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

    def lignes_previsions(
        conn: Connection,
        lieu_id: int,
        variable_id: int,
        variable: str,
        instant: datetime,
        heures: int,
    ) -> tuple[list[RowMapping], list[dict[str, str]]]:
        """Points du dernier run de chaque source sur `[instant, instant + heures]`, et
        sources exclues par le registre."""
        params = {
            "lieu": lieu_id,
            "variable": variable_id,
            "maintenant": instant,
            "fin": instant + timedelta(hours=heures),
        }
        actives = set(conn.execute(_ACTIVES).scalars())
        exclues = sources_exclues(le_registre(), actives, variable)
        # Le registre fait foi : une source exclue ne figure jamais dans les séries, même si
        # des prévisions plus anciennes existent en base.
        ecartees = {e["source"] for e in exclues}
        lignes = [
            ligne
            for ligne in conn.execute(_PREVISIONS, params).mappings()
            if ligne["source"] not in ecartees
        ]
        return lignes, exclues

    @api.get("/meteo")
    def meteo(
        conn: Conn,
        lieu: Annotated[str, Query(min_length=1)],
        heures: Annotated[int, Query(ge=1, le=HEURES_MAX)] = 48,
    ) -> dict[str, Any]:
        lieu_id = conn.execute(
            select(locations.c.id).where(locations.c.code == lieu, locations.c.active)
        ).scalar_one_or_none()
        if lieu_id is None:
            raise HTTPException(404, f"lieu inconnu : {lieu}")
        instant = maintenant()
        codes_sources = {
            int(r.id): str(r.source)
            for r in conn.execute(
                select(
                    provider_models.c.id,
                    (providers.c.code + "/" + provider_models.c.code).label("source"),
                ).select_from(provider_models.join(providers))
            )
        }
        vars_actives = {
            str(r.code): r
            for r in conn.execute(
                select(variables.c.id, variables.c.code, variables.c.unit).where(
                    variables.c.code.in_(VARIABLES_METEO), variables.c.active
                )
            )
        }
        corps = []
        for code in VARIABLES_METEO:
            var = vars_actives.get(code)
            if var is None:
                continue
            lignes, exclues = lignes_previsions(conn, int(lieu_id), var.id, code, instant, heures)
            decisions = dernieres_decisions(conn, variable_id=var.id, fenetre=FENETRE_METEO)
            cellules = {d.lead_bin: cellule_meteo(d, codes_sources, instant) for d in decisions}
            series: dict[str, dict[str, Any]] = {}
            for ligne in lignes:
                serie = series.setdefault(
                    ligne["source"],
                    {
                        "source": ligne["source"],
                        "modele": ligne["modele"],
                        "emis_le": ligne["emis_le"].astimezone(UTC),
                        "emission_connue": bool(ligne["emission_connue"]),
                        "points": {},
                    },
                )
                serie["points"][ligne["valid_time"].astimezone(UTC)] = float(ligne["value"])
            points = composer(
                [
                    Serie(s["source"], s["emis_le"], s["emission_connue"], s["points"])
                    for s in series.values()
                ],
                cellules,
            )
            codes_variables = {int(var.id): code}
            corps.append(
                {
                    "variable": code,
                    "unite": var.unit,
                    "points": [point_json(p) for p in points],
                    "decisions": {
                        d.lead_bin: decision_json(d, codes_variables, codes_sources, instant)
                        for d in decisions
                    },
                    "a_part": [
                        {
                            "source": s["source"],
                            "modele": s["modele"],
                            "collecte_le": iso_utc(s["emis_le"]),
                            "points": [
                                {"t": iso_utc(t), "v": v} for t, v in sorted(s["points"].items())
                            ],
                        }
                        for s in series.values()
                        if not s["emission_connue"]
                    ],
                    "exclues": exclues,
                }
            )
        return {
            "lieu": lieu,
            "fenetre": FENETRE_METEO,
            "genere_le": iso_utc(instant),
            "variables": corps,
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

    def code_variable(conn: Connection, code: str | None) -> int | None:
        if code is None:
            return None
        ident = conn.execute(select(variables.c.id).where(variables.c.code == code)).scalar()
        if ident is None:
            raise HTTPException(404, f"variable inconnue : {code}")
        return int(ident)

    @api.get("/scores")
    def scores(
        conn: Conn,
        variable: Annotated[str | None, Query(min_length=1)] = None,
        lead_bin: LeadBin | None = None,
        fenetre: FenetreScore | None = None,
    ) -> dict[str, Any]:
        variable_id = code_variable(conn, variable)
        # Paires exploitables seulement : QC valide et station en service (#158).
        # Filtrées comme les cellules (variable, tranche) ; la fenêtre ne s'applique pas ici.
        compte = (
            select(func.count())
            .select_from(pairs)
            .where(pairs.c.algorithm_version == ALGORITHME, pairs.c.qc_ok.is_(True))
        )
        if variable_id is not None:
            compte = compte.where(pairs.c.variable_id == variable_id)
        if lead_bin is not None:
            compte = compte.where(pairs.c.lead_bin == lead_bin)
        n = int(conn.execute(compte).scalar_one())
        resultat = conn.execute(_requete_scores(variable_id, lead_bin, fenetre))
        cellules = cellules_scores([dict(r) for r in resultat.mappings()])
        if cellules:
            return {"disponible": True, "raison": None, "paires": n, "cellules": cellules}
        if conn.execute(select(metric_aggregates.c.n).limit(1)).first() is not None:
            raison = "aucun score pour ces filtres"
        elif n == 0:
            raison = "observations station non disponibles"
        else:
            raison = "agrégats de métriques non calculés"
        return {"disponible": False, "raison": raison, "paires": n, "cellules": []}

    @api.get("/selections")
    def liste_selections(
        conn: Conn,
        variable: Annotated[str | None, Query(min_length=1)] = None,
        lead_bin: LeadBin | None = None,
        fenetre: FenetreScore | None = None,
    ) -> dict[str, Any]:
        instant = maintenant()
        decisions = dernieres_decisions(
            conn, variable_id=code_variable(conn, variable), lead_bin=lead_bin, fenetre=fenetre
        )
        codes_variables = {
            int(r.id): str(r.code) for r in conn.execute(select(variables.c.id, variables.c.code))
        }
        codes_sources = {
            int(r.id): str(r.source)
            for r in conn.execute(
                select(
                    provider_models.c.id,
                    (providers.c.code + "/" + provider_models.c.code).label("source"),
                ).select_from(provider_models.join(providers))
            )
        }
        corps = [decision_json(d, codes_variables, codes_sources, instant) for d in decisions]
        raison = None if corps else "aucune décision journalisée"
        return {"disponible": bool(corps), "raison": raison, "decisions": corps}

    app.include_router(api)
    return app
