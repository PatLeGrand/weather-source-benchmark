"""Contrôle qualité niveau 1 des observations horaires (#58).

Contrôles déterministes, sans suppression ni modification de valeur :
- `HORS_PLAGE` : valeur hors de `plage_valide` (`config/variables.yaml`) ; posé en flag
  initial sur `observations.qc_flags` par la normalisation et tracé dans `qc_events`.
- `SAUT` : écart absolu (ou circulaire pour `wind_direction_10m`) avec l'observation de
  `H - 1h` strictement supérieur au saut horaire maximal de la variable.
- `VALEUR_FIGEE` : N heures consécutives (`pas = 1h`) strictement égales. Pour la pluie et le
  vent (moyenne et rafale), la valeur `0` (temps sec / calme) est légitime et n'est pas figée.
- `TROU` : écart `> 1h` entre deux observations successives d'une variable (`observation_id`
  `NULL`, période `]t_précédent, t_suivant[` bornée aux heures manquantes `[t_précédent + 1h,
  t_suivant - 1h]`).
- `PRECIP_SOLIDE_POSSIBLE` (`precipitation_1h`) : `temperature_2m <= +2 °C` à `H`, ou
  `<= 0 °C` dans `[H - 72h, H]`.
- `RADIATION_ERROR` (`temperature_2m`, #171) : surchauffe de l'abri par ensoleillement. À `H`,
  rayonnement `>= SEUIL_RAYONNEMENT_WM2`, vent `<= SEUIL_VENT_MS` et température station
  supérieure d'au moins `SEUIL_BIAIS_CHAUD_C` à une température de référence (médiane des
  modèles, ou des stations voisines quand une source les fournira, voir `SOURCES_REFERENCE`).
  Informatif : n'exclut pas des scores.
- `SENSOR_DRIFT` (`temperature_2m`, #170) : dérive du capteur face aux stations officielles
  voisines (#169). Écart journalier station - médiane des voisines, CUSUM bilatéral contre une
  référence glissante de 30 jours, allocation = moitié du plancher d'incertitude (#168).
  Exclut des scores : la référence est indépendante des sources évaluées (docs/qc.md).

Les tables `observations` et `qc_events` sont en ajout seul (#40). `controler` est idempotent
par `(station_id, variable_id, observation_id, window_start, window_end, flag,
algorithm_version)`. `flags_observation` combine `observations.qc_flags` et les événements
`qc_events` de la version courante ; `observation_valide` indique si aucun flag excluant n'est
présent.
"""

from bisect import bisect_left, bisect_right
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field, replace
from datetime import UTC, date, datetime, time, timedelta
from pathlib import Path
from statistics import fmean, median
from typing import Any

from sqlalchemy import Connection, func, insert, select
from sqlalchemy.dialects.postgresql import distinct_on

from wsb import voisines
from wsb.referentiel import Plage, load_referentiel
from wsb.registry import CONFIG_DIR
from wsb.schema import (
    forecast_runs,
    forecasts,
    observations,
    observations_external,
    qc_events,
    rebasages_derive,
    station_neighbours,
    stations,
    uncertainty_floors,
    variables,
)

ALGORITHME = "qc-1"
HEURE = timedelta(hours=1)
FENETRE_GEL = timedelta(hours=72)
SEUIL_TEMP_PLUIE_C = 2.0
SEUIL_GEL_C = 0.0

# RADIATION_ERROR reste informatif tant que sa référence vient des modèles évalués : exclure
# les heures où la station s'écarte d'eux avantagerait les sources proches de leur médiane et
# pourrait inverser le classement (docs/qc.md).
# CLOCK_DRIFT (#212) : quelques minutes d'écart d'horloge ne changent pas l'heure appariée ; le
# flag signale la journée sans retirer d'heures (docs/qc.md).
FLAGS_INFORMATIFS: frozenset[str] = frozenset(
    {"PLUIE_INCOHERENTE", "RADIATION_ERROR", "CLOCK_DRIFT"}
)
# Journées UTC closes réévaluées pour CLOCK_DRIFT à chaque passage (rattrapage d'un QC arrêté).
JOURS_HORLOGE = 3
FLAGS_EXCLUS: frozenset[str] = frozenset(
    {
        "HORS_PLAGE",
        "INCOMPLETE",
        "CALME",
        "COMPTEUR_ANORMAL",
        "PRECIP_SOLIDE_POSSIBLE",
        "SAUT",
        "VALEUR_FIGEE",
        "TROU",
        # Référence = stations officielles voisines, indépendante des sources évaluées : la
        # retirer ne favorise aucune source, contrairement à RADIATION_ERROR (docs/qc.md).
        "SENSOR_DRIFT",
    }
)

# Saut maximal horaire (entre H-1h et H, en unité canonique).
SAUT_MAX_1H: Mapping[str, float] = {
    "temperature_2m": 10.0,
    "dew_point_2m": 10.0,
    "relative_humidity_2m": 50.0,
    "pressure_msl": 10.0,
    "wind_speed_10m": 20.0,
    "wind_gusts_10m": 30.0,
    "wind_direction_10m": 180.0,  # jamais atteint par écart circulaire ≤ 180°
    "precipitation_1h": 100.0,
    # Un nuage fait passer le rayonnement de ~1000 à ~100 W/m² en une minute : pas de saut
    # physiquement suspect, seuil = plage complète (jamais atteint).
    "shortwave_radiation": 1600.0,
}

# (N heures consécutives identiques déclenchant VALEUR_FIGEE, valeur zéro exemptée).
FIGE_CONFIG: Mapping[str, tuple[int, bool]] = {
    "temperature_2m": (6, False),
    "dew_point_2m": (6, False),
    "relative_humidity_2m": (6, False),
    "pressure_msl": (6, False),
    "wind_speed_10m": (6, True),
    "wind_gusts_10m": (6, True),
    "wind_direction_10m": (6, False),
    "precipitation_1h": (12, True),
    "shortwave_radiation": (6, True),  # 0 la nuit
}

# RADIATION_ERROR (#171) : seuils et justification dans docs/qc.md. Bornes incluses (>=, <=).
# Rayonnement : l'erreur d'un abri à ventilation naturelle croît avec le rayonnement et devient
# de l'ordre du degré au-delà de ~600 W/m² (soleil franc, mi-journée de mai à août au Québec).
SEUIL_RAYONNEMENT_WM2 = 600.0
# Vent (moyenne 10 min station) : sous ~2 m/s la ventilation naturelle ne suffit plus.
SEUIL_VENT_MS = 2.0
# Biais chaud vs référence : 3 °C dépasse l'erreur usuelle d'une prévision de T à 2 m (EQM
# ~1,5-2 °C à courte échéance) et le plancher d'incertitude de T (~1,6 °C, planchers.yaml).
SEUIL_BIAIS_CHAUD_C = 3.0
# Référence « modèles » : au moins 2 modèles, chacun par son dernier run récupéré avant H et
# au plus 48 h avant H (prévision connue à H : le résultat ne dépend pas de l'heure du QC).
MIN_MODELES = 2
ANCIENNETE_MAX_RUN = timedelta(hours=48)
VARIABLE_TEMPERATURE = "temperature_2m"
VARIABLE_RAYONNEMENT = "shortwave_radiation"
VARIABLE_VENT = "wind_speed_10m"


@dataclass(frozen=True)
class ObservationQC:
    id: int | None
    variable: str
    valid_time: datetime
    value: float
    window_start: datetime | None = None
    window_end: datetime | None = None
    qc_flags: tuple[str, ...] = ()


@dataclass(frozen=True)
class EvenementQC:
    variable: str
    observation_id: int | None
    window_start: datetime
    window_end: datetime
    flag: str
    details: Mapping[str, Any] = field(default_factory=dict)


@dataclass
class BilanQC:
    evenements: int = 0
    stations: list[str] = field(default_factory=list)


def plages_depuis_config(config_dir: Path = CONFIG_DIR) -> dict[str, Plage]:
    """Plages physiques valides indexées par code de variable canonique."""
    ref = load_referentiel(config_dir)
    return {v.code: v.plage_valide for v in ref.variables}


def hors_plage(valeur: float, min_val: float, max_val: float, *, circulaire: bool = False) -> bool:
    """Vrai si `valeur` sort de `[min_val, max_val]` (`[min_val, max_val[` si circulaire)."""
    if circulaire:
        return valeur < min_val or valeur >= max_val
    return valeur < min_val or valeur > max_val


def ecart_circulaire(a: float, b: float) -> float:
    """Écart angulaire minimal dans `[0, 180]` degrés."""
    diff = (a - b + 180.0) % 360.0 - 180.0
    return abs(diff)


def _fenetre_obs(obs: ObservationQC) -> tuple[datetime, datetime]:
    if obs.window_start is not None and obs.window_end is not None:
        return obs.window_start, obs.window_end
    return obs.valid_time, obs.valid_time


def _bornes_plage(p: Plage | tuple[float, float]) -> tuple[float, float]:
    if isinstance(p, Plage):
        return p.min, p.max
    return p


def evaluer_serie(
    obs_list: Sequence[ObservationQC],
    *,
    plages: Mapping[str, Plage | tuple[float, float]],
    circulaires: frozenset[str] = frozenset({"wind_direction_10m"}),
) -> list[EvenementQC]:
    """Évalue tous les contrôles QC niveau 1 sur une série d'observations d'une station."""
    par_var: dict[str, list[ObservationQC]] = {}
    for obs in obs_list:
        par_var.setdefault(obs.variable, []).append(obs)
    for liste in par_var.values():
        liste.sort(key=lambda o: o.valid_time)

    evenements: list[EvenementQC] = []
    t_plage = _bornes_plage(plages["temperature_2m"]) if "temperature_2m" in plages else None
    temperatures = [
        t
        for t in par_var.get("temperature_2m", [])
        if "HORS_PLAGE" not in t.qc_flags
        and (t_plage is None or not hors_plage(t.value, t_plage[0], t_plage[1]))
    ]
    temp_temps = [t.valid_time for t in temperatures]

    for code, serie in sorted(par_var.items()):
        min_v, max_v = _bornes_plage(plages[code])
        est_circ = code in circulaires
        saut_max = SAUT_MAX_1H.get(code)
        fige_n, zero_exempt = FIGE_CONFIG.get(code, (6, False))

        run_debut = 0
        for i, obs in enumerate(serie):
            w_start, w_end = _fenetre_obs(obs)

            # 1. Plage physique
            if hors_plage(obs.value, min_v, max_v, circulaire=est_circ) or (
                "HORS_PLAGE" in obs.qc_flags
            ):
                evenements.append(
                    EvenementQC(
                        variable=code,
                        observation_id=obs.id,
                        window_start=w_start,
                        window_end=w_end,
                        flag="HORS_PLAGE",
                        details={"value": obs.value, "min": min_v, "max": max_v},
                    )
                )

            if i > 0:
                prec = serie[i - 1]
                dt = obs.valid_time - prec.valid_time

                # 2. Trou de données (au moins une heure entière manquante entre deux mesures)
                if dt >= 2 * HEURE:
                    heures_manquantes = int(dt // HEURE) - 1
                    evenements.append(
                        EvenementQC(
                            variable=code,
                            observation_id=None,
                            window_start=prec.valid_time + HEURE,
                            window_end=obs.valid_time - HEURE,
                            flag="TROU",
                            details={"heures_manquantes": heures_manquantes},
                        )
                    )

                # 3. Saut maximal entre deux mesures horaires consécutives (H-1h et H)
                if dt == HEURE and saut_max is not None:
                    delta = (
                        ecart_circulaire(obs.value, prec.value)
                        if est_circ
                        else abs(obs.value - prec.value)
                    )
                    if delta > saut_max:
                        evenements.append(
                            EvenementQC(
                                variable=code,
                                observation_id=obs.id,
                                window_start=w_start,
                                window_end=w_end,
                                flag="SAUT",
                                details={
                                    "delta": round(delta, 4),
                                    "seuil": saut_max,
                                    "precedente": prec.value,
                                    "actuelle": obs.value,
                                },
                            )
                        )

                # 4. Valeur figée (N heures consécutives identiques)
                meme_valeur = (
                    dt == HEURE
                    and obs.value == prec.value
                    and not (zero_exempt and obs.value == 0.0)
                )
                if not meme_valeur:
                    run_debut = i

            longueur_run = i - run_debut + 1
            if not (zero_exempt and obs.value == 0.0) and longueur_run >= fige_n:
                debut_run_obs = serie[run_debut]
                if longueur_run == fige_n:
                    # Lorsqu'on atteint N heures, les N-1 premières reçoivent aussi l'événement.
                    for j in range(run_debut, i + 1):
                        cible = serie[j]
                        cs, ce = _fenetre_obs(cible)
                        evenements.append(
                            EvenementQC(
                                variable=code,
                                observation_id=cible.id,
                                window_start=cs,
                                window_end=ce,
                                flag="VALEUR_FIGEE",
                                details={
                                    "value": cible.value,
                                    "heures_identiques": j - run_debut + 1,
                                    "depuis": debut_run_obs.valid_time.isoformat(),
                                },
                            )
                        )
                else:
                    evenements.append(
                        EvenementQC(
                            variable=code,
                            observation_id=obs.id,
                            window_start=w_start,
                            window_end=w_end,
                            flag="VALEUR_FIGEE",
                            details={
                                "value": obs.value,
                                "heures_identiques": longueur_run,
                                "depuis": debut_run_obs.valid_time.isoformat(),
                            },
                        )
                    )

            # 5. Précipitation solide possible (T <= +2 °C à H ou T <= 0 °C dans [H-72h, H])
            if code == "precipitation_1h":
                lo = bisect_left(temp_temps, obs.valid_time - FENETRE_GEL)
                hi = bisect_right(temp_temps, obs.valid_time)
                fenetre_t = temperatures[lo:hi]
                t_h = (
                    fenetre_t[-1].value
                    if fenetre_t and fenetre_t[-1].valid_time == obs.valid_time
                    else None
                )
                t_min_72h = min((t.value for t in fenetre_t), default=None)
                froid_h = t_h is not None and t_h <= SEUIL_TEMP_PLUIE_C
                gel_72h = t_min_72h is not None and t_min_72h <= SEUIL_GEL_C
                if froid_h or gel_72h or "PRECIP_SOLIDE_POSSIBLE" in obs.qc_flags:
                    evenements.append(
                        EvenementQC(
                            variable=code,
                            observation_id=obs.id,
                            window_start=w_start,
                            window_end=w_end,
                            flag="PRECIP_SOLIDE_POSSIBLE",
                            details={
                                "temp_h_c": t_h,
                                "temp_min_72h_c": t_min_72h,
                            },
                        )
                    )

    return evenements


@dataclass(frozen=True)
class ReferenceTemperature:
    """Température de référence à `H` (°C) contre laquelle juger le biais chaud de la station."""

    valeur: float
    source: str  # "modeles" ; "voisines" quand #169 fournira une source
    n: int  # nombre de modèles (ou de stations) combinés


# (connexion, station_id, heures candidates UTC) → référence par heure. Les sources sont
# essayées dans l'ordre de `SOURCES_REFERENCE` : la première qui couvre une heure l'emporte.
SourceReference = Callable[
    [Connection, int, Sequence[datetime]], Mapping[datetime, ReferenceTemperature]
]


def _exploitable(obs: ObservationQC, plage: tuple[float, float]) -> bool:
    """Valeur utilisable comme indice : aucun flag initial excluant et dans la plage."""
    return all(f in FLAGS_INFORMATIFS for f in obs.qc_flags) and not hors_plage(
        obs.value, plage[0], plage[1]
    )


def _conditions_radiation(
    obs_list: Sequence[ObservationQC],
    plages: Mapping[str, Plage | tuple[float, float]],
) -> list[tuple[ObservationQC, float, float]]:
    """(température, rayonnement, vent) des heures ensoleillées et calmes, dans l'ordre."""
    if not {VARIABLE_TEMPERATURE, VARIABLE_RAYONNEMENT, VARIABLE_VENT} <= plages.keys():
        return []
    bornes = {
        v: _bornes_plage(plages[v])
        for v in (VARIABLE_TEMPERATURE, VARIABLE_RAYONNEMENT, VARIABLE_VENT)
    }
    par_heure: dict[str, dict[datetime, ObservationQC]] = {
        VARIABLE_TEMPERATURE: {},
        VARIABLE_RAYONNEMENT: {},
        VARIABLE_VENT: {},
    }
    for obs in obs_list:
        if obs.variable in par_heure and _exploitable(obs, bornes[obs.variable]):
            par_heure[obs.variable][obs.valid_time] = obs
    retenues = []
    for h, t in sorted(par_heure[VARIABLE_TEMPERATURE].items()):
        r = par_heure[VARIABLE_RAYONNEMENT].get(h)
        v = par_heure[VARIABLE_VENT].get(h)
        if r is None or v is None:
            continue
        if r.value >= SEUIL_RAYONNEMENT_WM2 and v.value <= SEUIL_VENT_MS:
            retenues.append((t, r.value, v.value))
    return retenues


def heures_candidates_radiation(
    obs_list: Sequence[ObservationQC],
    plages: Mapping[str, Plage | tuple[float, float]],
) -> list[datetime]:
    """Heures où rayonnement et vent permettent une surchauffe ; seules à chercher en référence."""
    return [t.valid_time for t, _, _ in _conditions_radiation(obs_list, plages)]


def evaluer_radiation(
    obs_list: Sequence[ObservationQC],
    *,
    plages: Mapping[str, Plage | tuple[float, float]],
    references: Mapping[datetime, ReferenceTemperature],
) -> list[EvenementQC]:
    """`RADIATION_ERROR` sur `temperature_2m` : soleil fort, vent faible et biais chaud.

    Une heure sans référence (pas assez de modèles, pas de voisines) n'est jamais flaggée :
    faute de preuve, rien n'est signalé. La température n'est jamais modifiée.
    """
    evenements: list[EvenementQC] = []
    for t, rayonnement, vent in _conditions_radiation(obs_list, plages):
        ref = references.get(t.valid_time)
        if ref is None:
            continue
        biais = t.value - ref.valeur
        if biais < SEUIL_BIAIS_CHAUD_C:
            continue
        w_start, w_end = _fenetre_obs(t)
        evenements.append(
            EvenementQC(
                variable=VARIABLE_TEMPERATURE,
                observation_id=t.id,
                window_start=w_start,
                window_end=w_end,
                flag="RADIATION_ERROR",
                details={
                    "temperature_c": t.value,
                    "reference_c": round(ref.valeur, 4),
                    "reference_source": ref.source,
                    "reference_n": ref.n,
                    "biais_c": round(biais, 4),
                    "rayonnement_wm2": rayonnement,
                    "vent_ms": vent,
                    "seuils": {
                        "biais_c": SEUIL_BIAIS_CHAUD_C,
                        "rayonnement_wm2": SEUIL_RAYONNEMENT_WM2,
                        "vent_ms": SEUIL_VENT_MS,
                    },
                },
            )
        )
    return evenements


def references_modeles(
    conn: Connection, station_id: int, heures: Sequence[datetime]
) -> dict[datetime, ReferenceTemperature]:
    """Médiane des `temperature_2m` prévues à l'emplacement de la station, par heure.

    Par modèle (`provider_model_id`), on prend le dernier run récupéré (`fetched_at`) avant
    `H` et au plus `ANCIENNETE_MAX_RUN` avant : une prévision réellement disponible à `H`,
    donc un résultat qui ne dépend pas du moment où le QC tourne. Moins de `MIN_MODELES`
    modèles : pas de référence pour l'heure.
    """
    if not heures:
        return {}
    run_recent = (
        select(
            forecasts.c.valid_time,
            forecast_runs.c.provider_model_id,
            forecasts.c.value,
        )
        .select_from(forecasts)
        .join(forecast_runs, forecast_runs.c.id == forecasts.c.run_id)
        .join(stations, stations.c.location_id == forecast_runs.c.location_id)
        .join(variables, variables.c.id == forecasts.c.variable_id)
        .where(
            stations.c.id == station_id,
            variables.c.code == VARIABLE_TEMPERATURE,
            forecasts.c.valid_time.in_(list(heures)),
            forecasts.c.probability.is_(None),
            forecast_runs.c.fetched_at <= forecasts.c.valid_time,
            forecast_runs.c.fetched_at >= forecasts.c.valid_time - ANCIENNETE_MAX_RUN,
        )
        .ext(distinct_on(forecasts.c.valid_time, forecast_runs.c.provider_model_id))
        .order_by(
            forecasts.c.valid_time,
            forecast_runs.c.provider_model_id,
            forecast_runs.c.fetched_at.desc(),
            forecast_runs.c.id.desc(),
        )
    )
    par_heure: dict[datetime, list[float]] = {}
    for valid_time, _, valeur in conn.execute(run_recent):
        par_heure.setdefault(valid_time, []).append(float(valeur))
    return {
        h: ReferenceTemperature(valeur=median(vals), source="modeles", n=len(vals))
        for h, vals in par_heure.items()
        if len(vals) >= MIN_MODELES
    }


# Ordre de préférence des références. Les stations voisines (#169), plus proches du point de
# mesure que la maille d'un modèle, viendront en tête sans que les modèles soient retirés.
SOURCES_REFERENCE: tuple[SourceReference, ...] = (references_modeles,)


def references_temperature(
    conn: Connection,
    station_id: int,
    heures: Sequence[datetime],
    sources: Sequence[SourceReference] = SOURCES_REFERENCE,
) -> dict[datetime, ReferenceTemperature]:
    """Référence par heure : la première source (dans l'ordre) qui couvre l'heure l'emporte."""
    refs: dict[datetime, ReferenceTemperature] = {}
    for source in sources:
        restantes = [h for h in heures if h not in refs]
        if not restantes:
            break
        for h, ref in source(conn, station_id, restantes).items():
            refs.setdefault(h, ref)
    return refs


# --- SENSOR_DRIFT (#170) : dérive du capteur face aux stations voisines ---------------------
# Seuils et justification dans docs/qc.md. Variable surveillée → écart-type minimal du bruit
# journalier (unité de la variable), pour qu'une référence trop régulière (série synthétique,
# voisines quasi identiques) ne ramène pas le seuil d'alarme à zéro.
VARIABLES_DERIVE: Mapping[str, float] = {"temperature_2m": 0.1}
MIN_VOISINES = 2  # voisines valides à H pour une médiane (2 → moyenne, 3 → médiane robuste)
MIN_HEURES_JOUR = 18  # heures appariées pour un écart journalier (75 % de la journée UTC)
MIN_HEURES_QUART = 3  # heures appariées requises dans chaque quart de 6 h du jour UTC
MIN_HEURES_COMMUNES = 168  # heures communes (une semaine) pour estimer l'écart d'une paire
# Trace la méthode dans les détails du flag : les SENSOR_DRIFT posés avant le recentrage des
# voisines (#235) portent « cusum-voisines » et restent distinguables (journal en ajout seul).
METHODE_DERIVE = "cusum-voisines-recentrees"
JOURS_REFERENCE = 30  # fenêtre glissante de la référence, en jours calendaires UTC
MIN_JOURS_REFERENCE = 20  # écarts journaliers valides requis dans cette fenêtre
H_CUSUM = 5.0  # seuil d'alarme, en écarts-types robustes du bruit journalier
MAD_NORMALE = 1.4826  # MAD → écart-type pour un bruit gaussien
JOUR = timedelta(days=1)
# Une heure d'une voisine n'est plus recherchée au-delà de la fenêtre de collecte ECCC : un
# jour n'est évalué qu'une fois ses données définitives, pour qu'un flag posé (ajout seul) ne
# dépende pas de l'heure à laquelle le QC a tourné.
DELAI_CONSOLIDATION = voisines.FENETRE


@dataclass(frozen=True)
class EcartJour:
    """Moyenne sur un jour UTC de `station(H) - médiane des voisines(H)`."""

    jour: date
    ecart: float
    heures: int


@dataclass(frozen=True)
class PeriodeDerive:
    """Jours UTC `[debut, fin[` en dérive ; `detection` = jour de l'alarme CUSUM."""

    debut: date
    fin: date
    detection: date
    sens: int  # +1 : station trop haute ; -1 : trop basse
    reference: float  # écart normal station - voisines (médiane des 30 j avant la dérive)
    sigma: float
    seuil_h: float
    plancher: float
    ecart_detection: float  # écart moyen à la référence, de `debut` à `detection`


def recentrer_voisines(
    voisines_obs: Sequence[Mapping[datetime, float]],
    *,
    min_heures_communes: int = MIN_HEURES_COMMUNES,
) -> list[dict[datetime, float]]:
    """Retire à chaque voisine son décalage habituel par rapport aux autres voisines.

    Décalage de la voisine i = médiane sur j (j = i compris, écart nul) de `D_ij`, l'écart
    médian `v_i(H) - v_j(H)` sur leurs heures communes. Les écarts par paire ne dépendent pas
    des autres voisines présentes à chaque heure. Une fois recentrées, toutes les voisines
    donnent la même référence à une heure normale : la médiane ne saute plus quand l'une
    d'elles manque (panne, valeur flaggée), alors que les décalages de site diffèrent souvent
    de plusieurs dixièmes de degré. Le calcul n'utilise jamais la station contrôlée : sa propre
    dérive ne contamine pas la référence. Une paire de moins de `min_heures_communes` heures
    communes est ignorée ; une voisine sans aucune paire garde un décalage nul. Recalculé sur
    tout l'historique à chaque passage : les écarts passés peuvent légèrement bouger.
    """
    decalages = []
    for vi in voisines_obs:
        paires = [0.0]
        for vj in voisines_obs:
            if vj is vi:
                continue
            communes = [vi[h] - vj[h] for h in vi if h in vj]
            if len(communes) >= min_heures_communes:
                paires.append(median(communes))
        decalages.append(median(paires))
    return [{h: x - d for h, x in v.items()} for v, d in zip(voisines_obs, decalages, strict=True)]


def _jour_couvert(heures_du_jour: Sequence[datetime], min_heures: int) -> bool:
    """Assez d'heures, réparties sur la journée : au moins `MIN_HEURES_QUART` par quart de 6 h.

    Sans ce contrôle, 18 heures dont les 6 manquantes sont toutes nocturnes feraient entrer le
    biais diurne station - voisines (exposition, abri) dans l'écart du jour.
    """
    if len(heures_du_jour) < min_heures:
        return False
    quarts = [0, 0, 0, 0]
    for h in heures_du_jour:
        quarts[h.astimezone(UTC).hour // 6] += 1
    return min(quarts) >= MIN_HEURES_QUART


def ecarts_journaliers(
    station: Mapping[datetime, float],
    voisines_obs: Sequence[Mapping[datetime, float]],
    *,
    min_voisines: int = MIN_VOISINES,
    min_heures: int = MIN_HEURES_JOUR,
) -> list[EcartJour]:
    """Écarts journaliers sur les heures où la station et assez de voisines ont une valeur.

    Les voisines sont d'abord recentrées (`recentrer_voisines`). Les heures sans assez de
    voisines sont ignorées ; un jour sous `min_heures`, ou dont un quart de 6 h a moins de
    `MIN_HEURES_QUART` heures, n'a pas d'écart (aucune interpolation). Jours UTC.
    """
    recentrees = recentrer_voisines(voisines_obs)
    par_jour: dict[date, list[tuple[datetime, float]]] = {}
    for h, valeur in station.items():
        refs = [v[h] for v in recentrees if h in v]
        if len(refs) < min_voisines:
            continue
        par_jour.setdefault(h.astimezone(UTC).date(), []).append((h, valeur - median(refs)))
    return [
        EcartJour(j, fmean(x for _, x in e), len(e))
        for j, e in sorted(par_jour.items())
        if _jour_couvert([h for h, _ in e], min_heures)
    ]


def _plancher_du_jour(planchers: Sequence[tuple[datetime, float]], jour: date) -> float | None:
    """Version en vigueur au début du jour ; la première vaut aussi pour le passé (#168)."""
    if not planchers:
        return None
    debut = datetime.combine(jour, time(), UTC)
    valeur = planchers[0][1]
    for valid_from, floor in planchers:
        if valid_from <= debut:
            valeur = floor
    return valeur


def detecter_derive(
    ecarts: Sequence[EcartJour],
    planchers: Sequence[tuple[datetime, float]],
    *,
    sigma_min: float,
    rebasages: Sequence[date] = (),
) -> list[PeriodeDerive]:
    """Périodes de dérive par CUSUM bilatéral (Page) sur les écarts journaliers.

    Rebasage (#237, décision humaine) : au premier jour >= une date de `rebasages`, une période
    ouverte est close comme en fin de série, la surveillance repart de zéro et la référence ne
    prend plus que des jours >= cette date (il en faut de nouveau `MIN_JOURS_REFERENCE`).

    Surveillance : référence `mu` = médiane des écarts des `JOURS_REFERENCE` jours précédant
    l'excursion en cours (hors jours déjà en dérive), au moins `MIN_JOURS_REFERENCE` ;
    `sigma` = MAD * 1,4826 (au moins `sigma_min`). `S+ = max(0, S+ + (x - mu) - k)`,
    symétrique pour `S-`, avec `k` = plancher / 2 : un décalage inférieur à la moitié du
    plancher ne s'accumule pas. Alarme si `S > h = max(H_CUSUM * sigma, 2k)` ; la dérive commence au
    premier jour de l'excursion (estimation CUSUM du point de rupture).

    En dérive : `mu` et `h` sont figés ; un second CUSUM `R = max(0, R + k - sens(x - mu))`
    détecte le retour. La période finit après le dernier jour où `R = 0`. Encore ouverte en
    fin de série, elle s'arrête au dernier jour où `R = 0` : les jours d'un retour en cours
    ne sont flaggés que si le retour est démenti, et un flag posé n'est jamais contredit.
    """
    tries = sorted(ecarts, key=lambda e: e.jour)
    jours = [e.jour for e in tries]
    en_derive: set[date] = set()
    periodes: list[PeriodeDerive] = []

    s_plus = s_moins = 0.0
    debut_plus: date | None = None
    debut_moins: date | None = None
    courante: PeriodeDerive | None = None
    r = 0.0
    dernier_zero = date.min
    bases = sorted(set(rebasages))
    base: date | None = None  # rebasage en vigueur

    for e in tries:
        en_vigueur = [b for b in bases if b <= e.jour]
        if en_vigueur and en_vigueur[-1] != base:
            base = en_vigueur[-1]
            if courante is not None:
                periodes.append(replace(courante, fin=dernier_zero + JOUR))
                courante = None
            r, s_plus, s_moins = 0.0, 0.0, 0.0
            debut_plus = debut_moins = None
        plancher = _plancher_du_jour(planchers, e.jour)
        if plancher is None:
            continue
        k = plancher / 2

        if courante is not None:
            r = max(0.0, r + k - courante.sens * (e.ecart - courante.reference))
            if r == 0.0:
                dernier_zero = e.jour
            elif r > courante.seuil_h:
                fin = dernier_zero + JOUR
                periodes.append(replace(courante, fin=fin))
                en_derive.update(_jours(courante.debut, fin))
                courante, r = None, 0.0
            continue

        debuts = [d for d in (debut_plus, debut_moins) if d is not None]
        ancre = (min(debuts) if debuts else e.jour) - JOUR
        debut_ref = ancre - (JOURS_REFERENCE - 1) * JOUR
        if base is not None:
            debut_ref = max(debut_ref, base)
        lo = bisect_left(jours, debut_ref)
        hi = bisect_right(jours, ancre)
        ref = [x.ecart for x in tries[lo:hi] if x.jour not in en_derive]
        if len(ref) < MIN_JOURS_REFERENCE:
            continue
        mu = median(ref)
        sigma = max(sigma_min, MAD_NORMALE * median(abs(x - mu) for x in ref))
        # Au moins 2k (= le plancher) : un seul jour atypique ne déclenche ni ne clôt une dérive.
        h = max(H_CUSUM * sigma, 2 * k)

        d = e.ecart - mu
        s_plus = max(0.0, s_plus + d - k)
        s_moins = max(0.0, s_moins - d - k)
        debut_plus = None if s_plus == 0.0 else (debut_plus or e.jour)
        debut_moins = None if s_moins == 0.0 else (debut_moins or e.jour)
        if s_plus <= h and s_moins <= h:
            continue

        sens = 1 if s_plus >= s_moins else -1
        debut = (debut_plus if sens > 0 else debut_moins) or e.jour
        excursion = [x.ecart - mu for x in tries if debut <= x.jour <= e.jour]
        courante = PeriodeDerive(
            debut=debut,
            fin=e.jour + JOUR,
            detection=e.jour,
            sens=sens,
            reference=mu,
            sigma=sigma,
            seuil_h=h,
            plancher=plancher,
            ecart_detection=fmean(excursion),
        )
        r, dernier_zero = 0.0, e.jour
        s_plus = s_moins = 0.0
        debut_plus = debut_moins = None

    if courante is not None:
        periodes.append(replace(courante, fin=dernier_zero + JOUR))
    return periodes


def _jours(debut: date, fin: date) -> list[date]:
    return [debut + i * JOUR for i in range((fin - debut).days)]


def evaluer_derive(
    obs_list: Sequence[ObservationQC], variable: str, periodes: Sequence[PeriodeDerive]
) -> list[EvenementQC]:
    """Un `SENSOR_DRIFT` par observation de `variable` dont le jour UTC tombe dans une période.

    Toutes les observations du jour sont flaggées, même celles qui n'ont pas servi au calcul
    (heure sans voisines) : c'est le capteur qui dérive. Aucune valeur n'est modifiée.
    """
    evenements: list[EvenementQC] = []
    for obs in obs_list:
        if obs.variable != variable:
            continue
        jour = obs.valid_time.astimezone(UTC).date()
        for p in periodes:
            if not p.debut <= jour < p.fin:
                continue
            w_start, w_end = _fenetre_obs(obs)
            evenements.append(
                EvenementQC(
                    variable=variable,
                    observation_id=obs.id,
                    window_start=w_start,
                    window_end=w_end,
                    flag="SENSOR_DRIFT",
                    details={
                        "methode": METHODE_DERIVE,
                        "debut_derive": p.debut.isoformat(),
                        "detection": p.detection.isoformat(),
                        "sens": p.sens,
                        "ecart_detection": round(p.ecart_detection, 4),
                        "reference": round(p.reference, 4),
                        "sigma": round(p.sigma, 4),
                        "seuil_h": round(p.seuil_h, 4),
                        "plancher": p.plancher,
                        "k": p.plancher / 2,
                    },
                )
            )
            break
    return evenements


def dernier_jour_consolide(derniere_observation: datetime) -> date:
    """Dernier jour UTC dont toutes les heures des voisines ont pu être collectées."""
    return (derniere_observation - DELAI_CONSOLIDATION).astimezone(UTC).date() - JOUR


def observations_voisines(
    conn: Connection, station_id: int, variable_id: int
) -> list[dict[datetime, float]]:
    """Séries des voisines actives de la station ; une valeur portant un flag est écartée."""
    oe = observations_external
    sn = station_neighbours
    lignes = conn.execute(
        select(oe.c.external_station_id, oe.c.valid_time, oe.c.value)
        .join(sn, sn.c.external_station_id == oe.c.external_station_id)
        .where(
            sn.c.station_id == station_id,
            sn.c.active,
            oe.c.variable_id == variable_id,
            func.cardinality(oe.c.qc_flags) == 0,
        )
    ).all()
    series: dict[int, dict[datetime, float]] = {}
    for ext_id, valid_time, valeur in lignes:
        series.setdefault(ext_id, {})[valid_time] = float(valeur)
    return [series[k] for k in sorted(series)]


def planchers_station(
    conn: Connection, station_id: int, variable_id: int
) -> list[tuple[datetime, float]]:
    """Versions `(valid_from, floor)` du plancher d'incertitude (#168), dans l'ordre."""
    t = uncertainty_floors
    return [
        (r.valid_from, float(r.floor))
        for r in conn.execute(
            select(t.c.valid_from, t.c.floor)
            .where(t.c.station_id == station_id, t.c.variable_id == variable_id)
            .order_by(t.c.valid_from, t.c.id)
        )
    ]


def enregistrer_rebasage(
    conn: Connection,
    station: str,
    variable: str,
    depuis: date,
    motif: str,
    maintenant: datetime,
) -> str:
    """Journalise une décision de rebasage (#237) ; `ValueError` si elle est invalide."""
    if maintenant.utcoffset() != timedelta(0):
        raise ValueError("maintenant doit être en UTC")
    motif = motif.strip()
    if not motif:
        raise ValueError("motif obligatoire (capteur remplacé, station déplacée…)")
    if variable not in VARIABLES_DERIVE:
        surveillees = ", ".join(sorted(VARIABLES_DERIVE))
        raise ValueError(f"variable non surveillée par SENSOR_DRIFT : {variable} ({surveillees})")
    if depuis > maintenant.astimezone(UTC).date():
        raise ValueError(f"jour de reprise dans le futur : {depuis} (UTC)")
    ligne = conn.execute(
        select(stations.c.id, stations.c.commissioned_on).where(stations.c.code == station)
    ).first()
    if ligne is None:
        raise ValueError(f"station inconnue : {station}")
    sid, mise_en_service = ligne
    # Garde-fou contre une faute de frappe : la décision est en ajout seul, donc définitive.
    if mise_en_service is not None and depuis < mise_en_service:
        raise ValueError(
            f"jour de reprise {depuis} antérieur à la mise en service de {station}"
            f" ({mise_en_service})"
        )
    vid = conn.execute(select(variables.c.id).where(variables.c.code == variable)).scalar_one()
    if depuis in rebasages_station(conn, sid, vid):
        raise ValueError(f"rebasage déjà enregistré pour {station} {variable} au {depuis}")
    conn.execute(
        insert(rebasages_derive).values(station_id=sid, variable_id=vid, depuis=depuis, motif=motif)
    )
    return (
        f"Surveillance de dérive de {station} ({variable}) relancée au {depuis} UTC : "
        f"nouvelle référence après {MIN_JOURS_REFERENCE} jours valides ; les flags d'un épisode "
        "antérieur n'excluent plus les heures à partir de ce jour (effet sur les scores au "
        "prochain appariement)."
    )


def rebasages_station(conn: Connection, station_id: int, variable_id: int) -> list[date]:
    """Dates UTC de rebasage de la surveillance de dérive (#237), dans l'ordre."""
    t = rebasages_derive
    return list(
        conn.execute(
            select(t.c.depuis)
            .where(t.c.station_id == station_id, t.c.variable_id == variable_id)
            .order_by(t.c.depuis)
        ).scalars()
    )


def valeurs_derive(
    obs_var: Sequence[ObservationQC], deja: Sequence[EvenementQC]
) -> dict[datetime, float]:
    """Heures d'une variable utilisables pour la dérive, jusqu'au dernier jour consolidé.

    Seuls les flags excluants (initiaux ou événements de ce passage) écartent une heure. Les
    informatifs restent : `RADIATION_ERROR` est déclenché par un biais chaud, celui-là même
    qu'une dérive produit, et l'écarter masquerait la dérive par beau temps.
    """
    if not obs_var:
        return {}
    exclues = {e.observation_id for e in deja if e.flag not in FLAGS_INFORMATIFS}
    borne = dernier_jour_consolide(max(o.valid_time for o in obs_var))
    return {
        o.valid_time: o.value
        for o in obs_var
        if observation_valide(o.qc_flags)
        and (o.id is None or o.id not in exclues)
        and o.valid_time.astimezone(UTC).date() <= borne
    }


def _evenements_derive(
    conn: Connection,
    station_id: int,
    serie: Sequence[ObservationQC],
    deja: Sequence[EvenementQC],
    id_par_code: Mapping[str, int],
) -> list[EvenementQC]:
    """`SENSOR_DRIFT` d'une station, sur les heures retenues par `valeurs_derive`."""
    evenements: list[EvenementQC] = []
    for variable, sigma_min in VARIABLES_DERIVE.items():
        vid = id_par_code.get(variable)
        obs_var = [o for o in serie if o.variable == variable]
        if vid is None or not obs_var:
            continue
        planchers = planchers_station(conn, station_id, vid)
        voisines_obs = observations_voisines(conn, station_id, vid)
        if not planchers or len(voisines_obs) < MIN_VOISINES:
            continue
        ecarts = ecarts_journaliers(valeurs_derive(obs_var, deja), voisines_obs)
        rebasages = rebasages_station(conn, station_id, vid)
        periodes = detecter_derive(ecarts, planchers, sigma_min=sigma_min, rebasages=rebasages)
        evenements += evaluer_derive(obs_var, variable, periodes)
    return evenements


def evenements_horloge(
    conn: Connection,
    code_station: str,
    variables_station: Sequence[str],
    maintenant: datetime,
    racine: Path | None = None,
) -> list[EvenementQC]:
    """`CLOCK_DRIFT` informatif sur les `JOURS_HORLOGE` dernières journées UTC closes (#212).

    Un événement par variable observée de la station, fenêtre [00:00, 24:00[ UTC.
    """
    from wsb.pipeline import horloge  # import local : horloge → observations → qc

    if maintenant.utcoffset() != timedelta(0):
        raise ValueError("maintenant doit être en UTC")
    marge = horloge.seuil()
    aujourd_hui = datetime.combine(maintenant.astimezone(UTC).date(), time(), UTC)
    evenements = []
    for recul in range(JOURS_HORLOGE, 0, -1):
        debut = aujourd_hui - timedelta(days=recul)
        fin = debut + timedelta(days=1)
        derive = horloge.evaluer(horloge.ecarts(conn, code_station, debut, fin, racine), marge)
        if derive is None:
            continue
        details = {
            "mediane_s": derive.mediane.total_seconds(),
            "heures_mesurees": derive.n,
            "seuil_s": derive.seuil.total_seconds(),
        }
        evenements += [
            EvenementQC(v, None, debut, fin, horloge.FLAG, details) for v in variables_station
        ]
    return evenements


def observation_valide(flags: Sequence[str] | set[str] | frozenset[str]) -> bool:
    """Vrai si aucun flag n'exclut l'observation des scores (seuls les informatifs passent)."""
    return all(f in FLAGS_INFORMATIFS for f in flags)


def flags_observation(
    conn: Connection,
    observation_id: int,
    *,
    algorithm_version: str = ALGORITHME,
) -> frozenset[str]:
    """Combine `observations.qc_flags` et les `qc_events` de `algorithm_version`."""
    initiaux = conn.execute(
        select(observations.c.qc_flags).where(observations.c.id == observation_id)
    ).scalar_one()
    ev_flags = (
        conn.execute(
            select(qc_events.c.flag).where(
                qc_events.c.observation_id == observation_id,
                qc_events.c.algorithm_version == algorithm_version,
            )
        )
        .scalars()
        .all()
    )
    return frozenset([*initiaux, *ev_flags])


def controler_station(
    conn: Connection,
    station_id: int,
    code_station: str,
    maintenant: datetime | None = None,
    racine: Path | None = None,
) -> int:
    """Exécute les contrôles QC niveau 1 sur une station et insère les `qc_events` manquants."""
    maintenant = maintenant or datetime.now(UTC)
    conn.execute(select(func.pg_advisory_xact_lock(func.hashtext(f"wsb-qc:{code_station}"))))

    var_rows = conn.execute(
        select(
            variables.c.id,
            variables.c.code,
            variables.c.valid_min,
            variables.c.valid_max,
            variables.c.circular,
        )
    ).all()
    if not var_rows:
        return 0

    id_par_code = {r.code: r.id for r in var_rows}
    code_par_id = {r.id: r.code for r in var_rows}
    plages = {r.code: (float(r.valid_min), float(r.valid_max)) for r in var_rows}
    circulaires = frozenset(r.code for r in var_rows if r.circular)

    obs_rows = conn.execute(
        select(
            observations.c.id,
            observations.c.variable_id,
            observations.c.valid_time,
            observations.c.value,
            observations.c.window_start,
            observations.c.window_end,
            observations.c.qc_flags,
        )
        .where(observations.c.station_id == station_id)
        .order_by(observations.c.variable_id, observations.c.valid_time)
    ).all()

    serie = [
        ObservationQC(
            id=r.id,
            variable=code_par_id[r.variable_id],
            valid_time=r.valid_time,
            value=float(r.value),
            window_start=r.window_start,
            window_end=r.window_end,
            qc_flags=tuple(r.qc_flags),
        )
        for r in obs_rows
    ]

    evenements = evaluer_serie(serie, plages=plages, circulaires=circulaires)
    candidates = heures_candidates_radiation(serie, plages)
    if candidates:
        references = references_temperature(conn, station_id, candidates)
        evenements += evaluer_radiation(serie, plages=plages, references=references)
    evenements += _evenements_derive(conn, station_id, serie, evenements, id_par_code)
    observees = sorted({o.variable for o in serie})
    evenements += evenements_horloge(conn, code_station, observees, maintenant, racine)
    if not evenements:
        return 0

    # Époque de rebasage dans la clé (#237) : après un rebasage, un nouvel épisode sur une heure
    # déjà flaggée par l'ancien est un nouvel événement (sinon il serait neutralisé avec
    # l'ancien). L'époque, et non `debut_derive` brut, reste stable si ce début bouge un peu.
    bases: dict[int, list[date]] = {}
    for vid_r, depuis in conn.execute(
        select(rebasages_derive.c.variable_id, rebasages_derive.c.depuis)
        .where(rebasages_derive.c.station_id == station_id)
        .order_by(rebasages_derive.c.depuis)
    ):
        bases.setdefault(vid_r, []).append(depuis)

    def epoque(vid: int, debut: str | None) -> date | None:
        if debut is None:
            return None
        jour = date.fromisoformat(debut)
        # Strict, comme la neutralisation (`debut <= depuis`) : un épisode commencé le jour
        # même d'un rebasage appartient à l'époque d'avant.
        return max((b for b in bases.get(vid, []) if b < jour), default=None)

    existants = {
        (
            r.variable_id,
            r.observation_id,
            r.window_start,
            r.window_end,
            r.flag,
            epoque(r.variable_id, r.debut),
        )
        for r in conn.execute(
            select(
                qc_events.c.variable_id,
                qc_events.c.observation_id,
                qc_events.c.window_start,
                qc_events.c.window_end,
                qc_events.c.flag,
                qc_events.c.details["debut_derive"].astext.label("debut"),
            ).where(
                qc_events.c.station_id == station_id,
                qc_events.c.algorithm_version == ALGORITHME,
            )
        ).all()
    }

    a_inserer = []
    for ev in evenements:
        vid = id_par_code[ev.variable]
        debut = ev.details.get("debut_derive")
        cle = (vid, ev.observation_id, ev.window_start, ev.window_end, ev.flag, epoque(vid, debut))
        if cle not in existants:
            existants.add(cle)
            a_inserer.append(
                {
                    "station_id": station_id,
                    "variable_id": vid,
                    "observation_id": ev.observation_id,
                    "window_start": ev.window_start,
                    "window_end": ev.window_end,
                    "flag": ev.flag,
                    "details": dict(ev.details),
                    "algorithm_version": ALGORITHME,
                }
            )

    for k in range(0, len(a_inserer), 2000):
        conn.execute(insert(qc_events).values(a_inserer[k : k + 2000]))
    return len(a_inserer)


def controler(
    conn: Connection, maintenant: datetime | None = None, racine: Path | None = None
) -> BilanQC:
    """Exécute le moteur QC niveau 1 sur chaque station active ; l'appelant committe."""
    bilan = BilanQC()
    rows = conn.execute(
        select(stations.c.id, stations.c.code).where(stations.c.active).order_by(stations.c.code)
    ).all()
    for sid, code in rows:
        bilan.evenements += controler_station(conn, sid, code, maintenant, racine)
        bilan.stations.append(code)
    return bilan
