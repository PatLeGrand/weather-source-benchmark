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

Les tables `observations` et `qc_events` sont en ajout seul (#40). `controler` est idempotent
par `(station_id, variable_id, observation_id, window_start, window_end, flag,
algorithm_version)`. `flags_observation` combine `observations.qc_flags` et les événements
`qc_events` de la version courante ; `observation_valide` indique si aucun flag excluant n'est
présent.
"""

from bisect import bisect_left, bisect_right
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

from sqlalchemy import Connection, func, insert, select

from wsb.referentiel import Plage, load_referentiel
from wsb.registry import CONFIG_DIR
from wsb.schema import observations, qc_events, stations, variables

ALGORITHME = "qc-1"
HEURE = timedelta(hours=1)
FENETRE_GEL = timedelta(hours=72)
SEUIL_TEMP_PLUIE_C = 2.0
SEUIL_GEL_C = 0.0

FLAGS_INFORMATIFS: frozenset[str] = frozenset({"PLUIE_INCOHERENTE"})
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
}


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


def controler_station(conn: Connection, station_id: int, code_station: str) -> int:
    """Exécute les contrôles QC niveau 1 sur une station et insère les `qc_events` manquants."""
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
    if not evenements:
        return 0

    existants = {
        (r.variable_id, r.observation_id, r.window_start, r.window_end, r.flag)
        for r in conn.execute(
            select(
                qc_events.c.variable_id,
                qc_events.c.observation_id,
                qc_events.c.window_start,
                qc_events.c.window_end,
                qc_events.c.flag,
            ).where(
                qc_events.c.station_id == station_id,
                qc_events.c.algorithm_version == ALGORITHME,
            )
        ).all()
    }

    a_inserer = []
    for ev in evenements:
        vid = id_par_code[ev.variable]
        cle = (vid, ev.observation_id, ev.window_start, ev.window_end, ev.flag)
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


def controler(conn: Connection) -> BilanQC:
    """Exécute le moteur QC niveau 1 sur chaque station active ; l'appelant committe."""
    bilan = BilanQC()
    rows = conn.execute(
        select(stations.c.id, stations.c.code).where(stations.c.active).order_by(stations.c.code)
    ).all()
    for sid, code in rows:
        bilan.evenements += controler_station(conn, sid, code)
        bilan.stations.append(code)
    return bilan
