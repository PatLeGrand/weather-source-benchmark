"""Normalisation des observations station (#56), selon `config/variables.yaml` (#29).

Payloads WU bruts → lignes horaires de `observations` (unités canoniques, UTC, `payload_id`).
L'horloge est `received_at` (= `raw_payloads.fetched_at`) ; un échantillon reçu sans horloge
synchronisée ou mis en quarantaine est ignoré. Les triples envois de la console sont déjà
dédoublonnés par le sha256 de l'archive.

Rejouable : une heure H n'est calculée qu'une fois close, c.-à-d. quand un échantillon reçu
à H + CLOTURE ou après est archivé (l'expéditeur envoie dans l'ordre). Les lignes sont
insérées en `ON CONFLICT DO NOTHING` ; relancer ne change rien.

Source API PWS de WU (#150, `wu-pws/<code>`) : relevés 5 min de `all/1day` et `history/all`,
traduits vers les mêmes champs WU (moyennes, rafale max, cumul journalier). L'horloge est
`obsTimeUtc`, tenu pour la fin de l'intervalle de 5 min. Un relevé daté à moins de
`WU_INTERVALLE` de son `fetched_at` est ignoré (intervalle possiblement ouvert) ; un même
`obsTimeUtc` présent dans plusieurs réponses est pris dans la première archivée. Si une
station a des payloads `wu-pws/<code>`, c'est cette source qui est normalisée.
"""

import json
import math
from bisect import bisect_left, bisect_right
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime, time, timedelta
from decimal import ROUND_HALF_EVEN, Decimal, InvalidOperation
from itertools import pairwise
from pathlib import Path
from typing import Any
from urllib.parse import parse_qsl
from zoneinfo import ZoneInfo

from sqlalchemy import Connection, func, insert, select
from sqlalchemy.dialects.postgresql import insert as pg_insert

from wsb.archive import lire_blob
from wsb.pipeline.qc import hors_plage
from wsb.schema import observations, qc_events, raw_payloads, stations, variables
from wsb.units import f_to_c, inhg_to_hpa, mph_to_ms

ALGORITHME = "obs-1"
HEURE = timedelta(hours=1)
# Une heure H dépend des baisses du compteur de pluie jusqu'à H + 30 min (zone suspecte),
# confirmées par l'échantillon suivant au plus 15 min plus tard.
CLOTURE = timedelta(minutes=45)
# Contexte relu avant la première heure à calculer : fenêtre 1 h + zone 30 min + 15 min, puis
# quelques payloads de plus pour reprendre le compteur de pluie (il converge en 2 échantillons).
RETOUR = timedelta(hours=2)
AVANT = 10

TOLERANCE = timedelta(minutes=5)
DIX_MIN = timedelta(minutes=10)
SEUIL_CALME_MS = 0.5


@dataclass(frozen=True)
class Profil:
    """Nombre minimal d'échantillons pour qu'une fenêtre ne soit pas INCOMPLETE."""

    min_10min: int
    min_1h: int
    # Écart au-delà duquel une remise à zéro du compteur de pluie a pu perdre de la pluie.
    ecart_remise: timedelta


# Console : un envoi toutes les ~78 s (≈ 7,7 par 10 min, ≈ 46 par heure).
CONSOLE = Profil(min_10min=5, min_1h=35, ecart_remise=timedelta(minutes=5))
# API PWS : un relevé par ~5 min, écarts réels de 2,5 à 6,5 min (≈ 12 par heure). Chaque
# relevé est déjà une moyenne sur 5 min : un seul dans la fenêtre 10 min suffit (en exiger 2
# marquait ≈ 19 % des heures INCOMPLETE, revue #153). Sur 1 h, environ 75 % comme la console.
# Remise : un relevé manqué (≈ 10 min) reste acceptable.
WU_PWS = Profil(min_10min=1, min_1h=9, ecart_remise=timedelta(minutes=10, seconds=59))
WU_INTERVALLE = timedelta(minutes=5)

# (champ WU d'envoi, chemin dans un relevé `all/1day`, agrégat). `rainin` n'a pas
# d'équivalent : `precipRate` est une intensité instantanée, pas un cumul sur 1 h.
WU_CHAMPS: tuple[tuple[str, tuple[str, ...]], ...] = (
    ("tempf", ("imperial", "tempAvg")),
    ("humidity", ("humidityAvg",)),
    ("dewptf", ("imperial", "dewptAvg")),
    ("windspeedmph", ("imperial", "windspeedAvg")),
    ("winddir", ("winddirAvg",)),
    ("windgustmph", ("imperial", "windgustHigh")),
    ("dailyrainin", ("imperial", "precipTotal")),
    # `all/1day` ne donne que le maximum 5 min du rayonnement (pas de moyenne) : la moyenne
    # 10 min station est donc, pour cette source, une moyenne de maxima 5 min (#171).
    ("solarRadiation", ("solarRadiationHigh",)),
)

ECART_MAX = timedelta(minutes=15)
ZONE = timedelta(minutes=30)
REMISE_MAX_CENTIEMES = 2
INTENSITE_MAX_MM_H = 200.0
DELTA_INTENSITE_MM = 1.0

# (variable canonique, champ WU, conversion vers l'unité canonique, règle de variables.yaml)
STATION: tuple[tuple[str, str, Callable[[float], float], str], ...] = (
    ("temperature_2m", "tempf", f_to_c, "plus_proche"),
    ("relative_humidity_2m", "humidity", float, "plus_proche"),
    ("dew_point_2m", "dewptf", f_to_c, "plus_proche"),
    # baromin = pression réduite au niveau de la mer (REL). La pression station (ABS) n'est
    # pas transmise : aucune variable produite.
    ("pressure_msl", "baromin", inhg_to_hpa, "plus_proche"),
    ("wind_speed_10m", "windspeedmph", mph_to_ms, "moyenne_10min"),
    ("wind_direction_10m", "winddir", float, "moyenne_vectorielle_10min"),
    ("wind_gusts_10m", "windgustmph", mph_to_ms, "max_1h"),
    ("precipitation_1h", "dailyrainin", float, "cumul_journalier_differencie"),
    # Rayonnement global en W/m² (unité du protocole WU), sert au QC RADIATION_ERROR (#171).
    ("shortwave_radiation", "solarRadiation", float, "moyenne_10min"),
)


@dataclass(frozen=True)
class Echantillon:
    payload_id: int
    recu: datetime
    champs: Mapping[str, str]


@dataclass(frozen=True)
class Ligne:
    variable: str
    valid_time: datetime
    value: float
    window_start: datetime | None
    window_end: datetime | None
    qc_flags: tuple[str, ...]
    payload_id: int


@dataclass(frozen=True)
class Calme:
    """Direction indéfinie (pas de ligne : `value` est NOT NULL) ; tracée en `qc_events`."""

    valid_time: datetime
    vitesse_vectorielle_ms: float


@dataclass
class Bilan:
    observations: int = 0
    calmes: int = 0
    stations: list[str] = field(default_factory=list)


def _heure(t: datetime) -> datetime:
    """Heure de fin de la fenêtre ]H-1h, H] qui contient t."""
    h = t.replace(minute=0, second=0, microsecond=0)
    return h if h == t else h + HEURE


def _nombre(e: Echantillon, champ: str) -> float | None:
    try:
        v = float(e.champs[champ])
    except (KeyError, ValueError):
        return None
    return v if math.isfinite(v) else None


def _centiemes(e: Echantillon) -> int | None:
    try:
        d = Decimal(e.champs["dailyrainin"]) * 100
    except (KeyError, InvalidOperation):
        return None
    if not d.is_finite() or d < 0:
        return None
    return int(d.to_integral_value(ROUND_HALF_EVEN))


def _remise_locale(t: datetime, fuseau: ZoneInfo | None) -> bool:
    if fuseau is None:
        return False
    local = t.astimezone(fuseau).time()
    return local >= time(23) or local <= time(1)


@dataclass
class _Pluie:
    temps: list[datetime]
    payloads: list[int]
    deltas: list[int]  # centièmes de pouce
    rainin_mm: list[float | None]
    anormales: set[datetime]
    incompletes: set[datetime]


def _pluie(echs: Sequence[Echantillon], fuseau: ZoneInfo | None, profil: Profil) -> _Pluie:
    """Étape 2 de la règle `cumul_journalier_differencie` sur la série continue."""
    serie = [(e, d) for e in echs if (d := _centiemes(e)) is not None]
    p = _Pluie(
        [e.recu for e, _ in serie],
        [e.payload_id for e, _ in serie],
        [],
        [
            v_in * 25.4 if (v_in := _nombre(e, "rainin")) is not None and v_in >= 0 else None
            for e, _ in serie
        ],
        set(),
        set(),
    )
    baisses: list[tuple[datetime, bool]] = []  # (instant, l'heure de la baisse est suspecte)
    r: int | None = None
    for i, (e, d) in enumerate(serie):
        t = e.recu
        if r is None:
            delta, r = 0, d
        elif d >= r:
            delta, r = d - r, d
        else:
            suivant = serie[i + 1] if i + 1 < len(serie) else None
            if suivant is not None and suivant[0].recu - t > ECART_MAX:
                suivant = None
            if suivant is not None and suivant[1] >= r:
                delta = 0
                baisses.append((t, True))
            elif suivant is not None and _remise_locale(t, fuseau) and d <= REMISE_MAX_CENTIEMES:
                delta, r = d, d
                baisses.append((t, False))
                if t - serie[i - 1][0].recu > profil.ecart_remise:
                    # Pluie perdue entre l'échantillon précédent et la remise à zéro.
                    p.incompletes.update({_heure(serie[i - 1][0].recu), _heure(t)})
            else:
                delta, r = 0, d
                baisses.append((t, True))
                if suivant is None:
                    p.incompletes.add(_heure(t))
        p.deltas.append(delta)
        if i and delta:
            mm = delta * 0.254
            heures = (t - serie[i - 1][0].recu).total_seconds() / 3600
            if mm > DELTA_INTENSITE_MM and mm > INTENSITE_MAX_MM_H * heures:
                p.anormales.add(_heure(t))
    for t, suspecte in baisses:
        if suspecte:
            p.anormales.add(_heure(t))
        lo, hi = bisect_left(p.temps, t - ZONE), bisect_right(p.temps, t + ZONE)
        p.anormales.update(_heure(p.temps[j]) for j in range(lo, hi) if p.deltas[j] > 0)
    return p


def _ligne_pluie(p: _Pluie, h: datetime) -> Ligne | None:
    lo, hi = bisect_right(p.temps, h - HEURE), bisect_right(p.temps, h)
    if lo == hi:
        return None
    flags = []
    if h in p.anormales:
        flags.append("COMPTEUR_ANORMAL")
    # Bornes comprises : dernier échantillon avant la fenêtre et premier après.
    bornes = p.temps[max(lo - 1, 0) : hi + 1]
    trou = lo == 0 or hi == len(p.temps)
    trou = trou or any(b - a > ECART_MAX for a, b in pairwise(bornes))
    if trou or h in p.incompletes:
        flags.append("INCOMPLETE")
    mm = sum(p.deltas[lo:hi]) * 254 / 1000
    # Contrôle informatif contre `rainin` à H (échantillon le plus proche dans [H-5min, H+5min]).
    proches_rain = [
        (abs(p.temps[j] - h), p.temps[j], r_mm)
        for j in range(
            bisect_left(p.temps, h - TOLERANCE),
            bisect_right(p.temps, h + TOLERANCE),
        )
        if (r_mm := p.rainin_mm[j]) is not None
    ]
    if proches_rain:
        _, _, rainin_h = min(proches_rain)
        if abs(rainin_h - mm) > max(0.5, 0.2 * mm):
            flags.append("PLUIE_INCOHERENTE")
    return Ligne("precipitation_1h", h, mm, h - HEURE, h, tuple(flags), p.payloads[hi - 1])


def deriver(
    echs: Sequence[Echantillon],
    heures: Sequence[datetime],
    fuseau: ZoneInfo | None,
    profil: Profil = CONSOLE,
) -> tuple[list[Ligne], list[Calme]]:
    """Lignes des heures demandées ; `echs` triés par (recu, payload_id)."""
    temps = [e.recu for e in echs]

    def entre(debut: datetime, fin: datetime, inclus_debut: bool = False) -> Sequence[Echantillon]:
        lo = (bisect_left if inclus_debut else bisect_right)(temps, debut)
        return echs[lo : bisect_right(temps, fin)]

    pluie = _pluie(echs, fuseau, profil)
    lignes: list[Ligne] = []
    calmes: list[Calme] = []
    for h in heures:
        for code, champ, conv, regle in STATION:
            if regle == "plus_proche":
                proches = [
                    (abs(e.recu - h), e.recu, e.payload_id, v)
                    for e in entre(h - TOLERANCE, h + TOLERANCE, inclus_debut=True)
                    if (v := _nombre(e, champ)) is not None
                ]
                if proches:
                    _, _, pid, v = min(proches)
                    lignes.append(Ligne(code, h, conv(v), None, None, (), pid))
            elif regle == "moyenne_10min":
                vals = [
                    (e, v) for e in entre(h - DIX_MIN, h) if (v := _nombre(e, champ)) is not None
                ]
                if vals:
                    moyenne = conv(sum(v for _, v in vals) / len(vals))
                    flags = ("INCOMPLETE",) if len(vals) < profil.min_10min else ()
                    lignes.append(
                        Ligne(code, h, moyenne, h - DIX_MIN, h, flags, vals[-1][0].payload_id)
                    )
            elif regle == "moyenne_vectorielle_10min":
                vecs = []
                for e in entre(h - DIX_MIN, h):
                    d, s = _nombre(e, champ), _nombre(e, "windspeedmph")
                    if d is not None and s is not None:
                        a = math.radians(d)
                        vecs.append((mph_to_ms(s) * math.sin(a), mph_to_ms(s) * math.cos(a), e))
                if vecs:
                    u = sum(x for x, _, _ in vecs) / len(vecs)
                    v = sum(y for _, y, _ in vecs) / len(vecs)
                    vitesse = math.hypot(u, v)
                    if vitesse < SEUIL_CALME_MS:
                        calmes.append(Calme(h, vitesse))
                    else:
                        direction = math.degrees(math.atan2(u, v)) % 360
                        direction = 0.0 if direction >= 360 else direction
                        flags = ("INCOMPLETE",) if len(vecs) < profil.min_10min else ()
                        lignes.append(
                            Ligne(code, h, direction, h - DIX_MIN, h, flags, vecs[-1][2].payload_id)
                        )
            elif regle == "max_1h":
                vals = [(e, v) for e in entre(h - HEURE, h) if (v := _nombre(e, champ)) is not None]
                if vals:
                    flags = ("INCOMPLETE",) if len(vals) < profil.min_1h else ()
                    maxi = conv(max(v for _, v in vals))
                    lignes.append(Ligne(code, h, maxi, h - HEURE, h, flags, vals[-1][0].payload_id))
            elif regle == "cumul_journalier_differencie":
                if (ligne := _ligne_pluie(pluie, h)) is not None:
                    lignes.append(ligne)
            else:
                raise ValueError(f"règle station inconnue : {regle}")
    return lignes, calmes


def _champs(corps: bytes) -> dict[str, str] | None:
    """Champs WU d'un enregistrement archivé ; None si l'horloge n'était pas synchronisée."""
    record = json.loads(corps)
    if record.get("clock_synced") is not True:
        return None
    champs = dict(parse_qsl(record.get("query", "")))
    champs.update(parse_qsl(record.get("body", "")))
    return champs


def _valeur_wu(releve: Mapping[str, Any], chemin: tuple[str, ...]) -> str | None:
    v: Any = releve
    for cle in chemin:
        if not isinstance(v, Mapping):
            return None
        v = v.get(cle)
    if isinstance(v, bool) or not isinstance(v, int | float) or not math.isfinite(v):
        return None
    return str(v)


def _releve_wu(releve: Mapping[str, Any]) -> tuple[datetime, dict[str, str]] | None:
    """(`obsTimeUtc`, champs WU d'envoi) d'un relevé 5 min ; None si l'heure est illisible."""
    try:
        t = datetime.strptime(str(releve["obsTimeUtc"]), "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=UTC)
    except (KeyError, ValueError):
        return None
    champs = {nom: v for nom, chemin in WU_CHAMPS if (v := _valeur_wu(releve, chemin)) is not None}
    pmax = _valeur_wu(releve, ("imperial", "pressureMax"))
    pmin = _valeur_wu(releve, ("imperial", "pressureMin"))
    if pmax is not None and pmin is not None:
        champs["baromin"] = str((float(pmax) + float(pmin)) / 2)
    return t, champs


def source_station(conn: Connection, code: str) -> str:
    """Source normalisée de la station : `wu-pws/<code>` dès qu'une réponse PWS 200 existe."""
    source_wu = f"wu-pws/{code}"
    a_wu = conn.execute(
        select(raw_payloads.c.id)
        .where(
            raw_payloads.c.source == source_wu,
            raw_payloads.c.http_status == 200,
            raw_payloads.c.quarantine_reason.is_(None),
        )
        .limit(1)
    ).first()
    return source_wu if a_wu is not None else f"station:{code}"


def echantillons_wu(
    rows: Sequence[tuple[int, datetime, str]],
    racine: Path | None,
    *,
    blob_illisible_ignore: bool = False,
) -> list[Echantillon]:
    """Relevés des réponses PWS, dans l'ordre d'archivage ; le premier `obsTimeUtc` l'emporte.

    Un blob absent ou corrompu lève, sauf avec `blob_illisible_ignore` (comptage seul) : la
    normalisation ne doit pas clore une heure sans lui.
    """
    vus: dict[datetime, Echantillon] = {}
    for pid, recu, blob in sorted(rows, key=lambda r: (r[1], r[0])):
        try:
            corps = lire_blob(blob, racine)
        except (OSError, EOFError):
            if blob_illisible_ignore:
                continue
            raise
        try:
            doc = json.loads(corps)
        except ValueError:
            continue
        releves = doc.get("observations") if isinstance(doc, dict) else None
        if not isinstance(releves, list):
            continue
        for releve in releves:
            if not isinstance(releve, Mapping) or (lu := _releve_wu(releve)) is None:
                continue
            t, champs = lu
            if t > recu.astimezone(UTC) - WU_INTERVALLE or t in vus:
                continue
            vus[t] = Echantillon(pid, t, champs)
    return sorted(vus.values(), key=lambda e: (e.recu, e.payload_id))


def _echantillons(
    conn: Connection, source: str, dernier: datetime | None, racine: Path | None
) -> list[Echantillon]:
    wu = source.startswith("wu-pws/")
    base = select(raw_payloads.c.id, raw_payloads.c.fetched_at, raw_payloads.c.blob_path).where(
        raw_payloads.c.source == source, raw_payloads.c.quarantine_reason.is_(None)
    )
    if wu:
        # Une réponse `all/1day` ou `history/all` couvre une journée : on relit tout ce qui
        # a été archivé depuis 2 jours avant la borne (rattrapage de `history/all` compris).
        base = base.where(raw_payloads.c.http_status == 200)
        if dernier is not None:
            base = base.where(raw_payloads.c.fetched_at >= dernier - RETOUR - timedelta(days=2))
        rows = [(pid, recu, blob) for pid, recu, blob in conn.execute(base)]
        echs = echantillons_wu(rows, racine)
        if dernier is not None:
            echs = [e for e in echs if e.recu >= dernier - RETOUR] or echs[-AVANT:]
        return echs
    if dernier is None:
        rows = list(conn.execute(base))
    else:
        borne = dernier - RETOUR
        avant = conn.execute(
            base.where(raw_payloads.c.fetched_at < borne)
            .order_by(raw_payloads.c.fetched_at.desc(), raw_payloads.c.id.desc())
            .limit(AVANT)
        )
        rows = [*avant, *conn.execute(base.where(raw_payloads.c.fetched_at >= borne))]
    echs = []
    for pid, recu, blob in rows:
        champs = _champs(lire_blob(blob, racine))
        if champs is not None:
            echs.append(Echantillon(pid, recu.astimezone(UTC), champs))
    return sorted(echs, key=lambda e: (e.recu, e.payload_id))


def normaliser_station(
    conn: Connection,
    station_id: int,
    code: str,
    fuseau: str | None,
    *,
    racine: Path | None = None,
    maintenant: datetime | None = None,
) -> tuple[int, int]:
    """Insère les heures closes non encore normalisées ; renvoie (observations, calmes)."""
    # Un seul normaliseur par station à la fois : qc_events n'a pas de clé unique.
    conn.execute(select(func.pg_advisory_xact_lock(func.hashtext(f"wsb-obs:{code}"))))
    dernier = conn.execute(
        select(func.max(observations.c.valid_time)).where(observations.c.station_id == station_id)
    ).scalar_one()
    source = source_station(conn, code)
    profil = WU_PWS if source.startswith("wu-pws/") else CONSOLE
    echs = _echantillons(conn, source, dernier, racine)
    if not echs:
        return 0, 0
    fin = min(echs[-1].recu, maintenant or datetime.now(UTC)) - CLOTURE
    h = dernier + HEURE if dernier is not None else _heure(echs[0].recu)
    heures = []
    while h <= fin:
        heures.append(h)
        h += HEURE
    lignes, calmes = deriver(echs, heures, ZoneInfo(fuseau) if fuseau else None, profil)

    var_rows = conn.execute(
        select(
            variables.c.code,
            variables.c.id,
            variables.c.valid_min,
            variables.c.valid_max,
            variables.c.circular,
        )
    ).all()
    ids: dict[str, int] = {r.code: r.id for r in var_rows}
    # Une variable de STATION absente de la table : référentiel non synchronisé. On échoue
    # avant d'insérer, sinon ses heures seraient sautées et jamais recalculées (incrémental).
    manquantes = sorted({code for code, *_ in STATION} - ids.keys())
    if manquantes:
        raise RuntimeError(f"variables absentes de la table `variables` : {manquantes} (wsb seed)")
    bornes: dict[str, tuple[float, float, bool]] = {
        r.code: (float(r.valid_min), float(r.valid_max), bool(r.circular)) for r in var_rows
    }
    n = 0
    if lignes:
        valeurs = []
        for li in lignes:
            vmin, vmax, circ = bornes[li.variable]
            flags = list(li.qc_flags)
            if "HORS_PLAGE" not in flags and hors_plage(li.value, vmin, vmax, circulaire=circ):
                flags.append("HORS_PLAGE")
            valeurs.append(
                {
                    "station_id": station_id,
                    "variable_id": ids[li.variable],
                    "valid_time": li.valid_time,
                    "value": li.value,
                    "window_start": li.window_start,
                    "window_end": li.window_end,
                    "qc_flags": flags,
                    "payload_id": li.payload_id,
                }
            )
        inseres = conn.execute(
            pg_insert(observations)
            .values(valeurs)
            .on_conflict_do_nothing(index_elements=["station_id", "variable_id", "valid_time"])
            .returning(observations.c.id)
        ).all()
        n = len(inseres)
    direction = ids["wind_direction_10m"]
    c = 0
    for calme in calmes:
        debut = calme.valid_time - DIX_MIN
        deja = conn.execute(
            select(qc_events.c.id).where(
                qc_events.c.station_id == station_id,
                qc_events.c.variable_id == direction,
                qc_events.c.window_start == debut,
                qc_events.c.window_end == calme.valid_time,
                qc_events.c.flag == "CALME",
                qc_events.c.algorithm_version == ALGORITHME,
            )
        ).first()
        if deja is None:
            conn.execute(
                insert(qc_events).values(
                    station_id=station_id,
                    variable_id=direction,
                    window_start=debut,
                    window_end=calme.valid_time,
                    flag="CALME",
                    details={"vitesse_vectorielle_ms": round(calme.vitesse_vectorielle_ms, 3)},
                    algorithm_version=ALGORITHME,
                )
            )
            c += 1
    return n, c


def normaliser(
    conn: Connection, *, racine: Path | None = None, maintenant: datetime | None = None
) -> Bilan:
    """Normalise chaque station active ; l'appelant committe."""
    bilan = Bilan()
    rows = conn.execute(
        select(stations.c.id, stations.c.code, stations.c.console_timezone)
        .where(stations.c.active)
        .order_by(stations.c.code)
    )
    for sid, code, fuseau in rows.all():
        n, c = normaliser_station(conn, sid, code, fuseau, racine=racine, maintenant=maintenant)
        bilan.observations += n
        bilan.calmes += c
        bilan.stations.append(code)
    return bilan
