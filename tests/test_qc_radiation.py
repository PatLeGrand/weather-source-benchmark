"""QC RADIATION_ERROR (#171) : surchauffe de l'abri par fort rayonnement et vent faible."""

import gzip
import json
from collections.abc import Mapping, Sequence
from datetime import UTC, date, datetime, timedelta
from pathlib import Path

import pytest
from sqlalchemy import Connection, func, insert, select, update

from wsb import schema as s
from wsb.pipeline.appariement import apparier
from wsb.pipeline.observations import normaliser_station
from wsb.pipeline.qc import (
    ALGORITHME,
    FLAGS_EXCLUS,
    SEUIL_BIAIS_CHAUD_C,
    SEUIL_RAYONNEMENT_WM2,
    SEUIL_VENT_MS,
    ObservationQC,
    ReferenceTemperature,
    controler,
    evaluer_radiation,
    evaluer_serie,
    heures_candidates_radiation,
    observation_valide,
    plages_depuis_config,
    references_temperature,
)
from wsb.referentiel import load_referentiel
from wsb.seed import seed

# 2027-06-21 17:00 UTC = 13:00 heure avancée de l'Est : soleil au plus haut au Québec.
MIDI = datetime(2027, 6, 21, 17, tzinfo=UTC)
HEURE = timedelta(hours=1)
DIX_MIN = timedelta(minutes=10)
REF_C = 25.0


@pytest.fixture(scope="module")
def plages() -> dict[str, tuple[float, float]]:
    return {code: (p.min, p.max) for code, p in plages_depuis_config().items()}


def heure(
    h: datetime,
    *,
    temperature: float | None = REF_C + 4.0,
    rayonnement: float | None = 850.0,
    vent: float | None = 0.8,
    oid: int = 1,
    flags_t: tuple[str, ...] = (),
    flags_r: tuple[str, ...] = (),
    flags_v: tuple[str, ...] = (),
) -> list[ObservationQC]:
    """Observations d'une heure : T instantanée, rayonnement et vent moyens sur 10 min."""
    out = []
    if temperature is not None:
        out.append(ObservationQC(oid, "temperature_2m", h, temperature, qc_flags=flags_t))
    if rayonnement is not None:
        out.append(
            ObservationQC(oid + 1, "shortwave_radiation", h, rayonnement, h - DIX_MIN, h, flags_r)
        )
    if vent is not None:
        out.append(ObservationQC(oid + 2, "wind_speed_10m", h, vent, h - DIX_MIN, h, flags_v))
    return out


def refs(*heures: datetime, valeur: float = REF_C) -> dict[datetime, ReferenceTemperature]:
    return {h: ReferenceTemperature(valeur, "modeles", 3) for h in heures}


def flaggees(
    obs: Sequence[ObservationQC],
    plages: Mapping[str, tuple[float, float]],
    r: Mapping[datetime, ReferenceTemperature],
) -> list[datetime]:
    return [e.window_end for e in evaluer_radiation(obs, plages=plages, references=r)]


def test_journee_ensoleillee_sans_vent_flag_les_heures_chaudes(
    plages: dict[str, tuple[float, float]],
) -> None:
    # 09:00 → 20:00 HAE ; soleil fort de 11:00 à 17:00 HAE seulement, abri +4 à +5 °C.
    heures = [MIDI + k * HEURE for k in range(-4, 8)]
    journee: list[ObservationQC] = []
    for k, h in enumerate(heures):
        soleil = -2 <= k - 4 <= 4
        journee += heure(
            h,
            temperature=REF_C + (4.5 if soleil else 0.5),
            rayonnement=880.0 if soleil else 300.0,
            vent=0.6,
            oid=10 * k + 1,
        )
    evs = evaluer_radiation(journee, plages=plages, references=refs(*heures))
    assert [e.window_end for e in evs] == [MIDI + k * HEURE for k in range(-2, 5)]
    assert {e.flag for e in evs} == {"RADIATION_ERROR"}
    assert {e.variable for e in evs} == {"temperature_2m"}
    # L'événement porte sur l'observation de température, fenêtre = instant H.
    premier = evs[0]
    assert premier.observation_id == 21
    assert premier.window_start == premier.window_end == MIDI - 2 * HEURE
    assert premier.details["biais_c"] == pytest.approx(4.5)
    assert premier.details["reference_c"] == REF_C
    assert premier.details["reference_source"] == "modeles"
    assert premier.details["reference_n"] == 3
    assert premier.details["rayonnement_wm2"] == 880.0
    assert premier.details["vent_ms"] == 0.6


def test_journee_couverte_aucun_flag(plages: dict[str, tuple[float, float]]) -> None:
    # Même biais chaud de +4 °C, mais ciel couvert (≤ 250 W/m²) : pas une surchauffe.
    heures = [MIDI + k * HEURE for k in range(-4, 5)]
    journee = [o for k, h in enumerate(heures) for o in heure(h, rayonnement=250.0, oid=10 * k + 1)]
    assert flaggees(journee, plages, refs(*heures)) == []
    assert heures_candidates_radiation(journee, plages) == []


def test_journee_ensoleillee_ventee_aucun_flag(plages: dict[str, tuple[float, float]]) -> None:
    assert flaggees(heure(MIDI, vent=4.5), plages, refs(MIDI)) == []


def test_nuit_chaude_sans_soleil_aucun_flag(plages: dict[str, tuple[float, float]]) -> None:
    nuit = MIDI + 10 * HEURE
    assert flaggees(heure(nuit, rayonnement=0.0, temperature=REF_C + 8), plages, refs(nuit)) == []


@pytest.mark.parametrize(
    ("rayonnement", "vent", "biais", "attendu"),
    [
        # Bornes incluses : exactement au seuil → flag.
        (SEUIL_RAYONNEMENT_WM2, SEUIL_VENT_MS, SEUIL_BIAIS_CHAUD_C, True),
        (SEUIL_RAYONNEMENT_WM2 - 0.1, SEUIL_VENT_MS, SEUIL_BIAIS_CHAUD_C, False),
        (SEUIL_RAYONNEMENT_WM2, SEUIL_VENT_MS + 0.01, SEUIL_BIAIS_CHAUD_C, False),
        (SEUIL_RAYONNEMENT_WM2, SEUIL_VENT_MS, SEUIL_BIAIS_CHAUD_C - 0.01, False),
        # Vent nul (calme plat) : la pire ventilation.
        (1000.0, 0.0, 3.5, True),
        # Biais froid au soleil : jamais une surchauffe.
        (1000.0, 0.0, -5.0, False),
    ],
)
def test_cas_limites_des_seuils(
    plages: dict[str, tuple[float, float]],
    rayonnement: float,
    vent: float,
    biais: float,
    attendu: bool,
) -> None:
    obs = heure(MIDI, temperature=REF_C + biais, rayonnement=rayonnement, vent=vent)
    assert flaggees(obs, plages, refs(MIDI)) == ([MIDI] if attendu else [])


def test_sans_reference_aucun_flag(plages: dict[str, tuple[float, float]]) -> None:
    # Moins de MIN_MODELES modèles (et pas de voisines) : pas de preuve, pas de flag.
    obs = heure(MIDI, temperature=REF_C + 10)
    assert heures_candidates_radiation(obs, plages) == [MIDI]
    assert flaggees(obs, plages, {}) == []
    assert flaggees(obs, plages, refs(MIDI + HEURE)) == []


@pytest.mark.parametrize(
    "manque",
    [{"rayonnement": None}, {"vent": None}, {"temperature": None}],
    ids=["sans-rayonnement", "sans-vent", "sans-temperature"],
)
def test_indice_manquant_aucun_flag(
    plages: dict[str, tuple[float, float]], manque: dict[str, None]
) -> None:
    obs = heure(MIDI, **manque)  # type: ignore[arg-type]
    assert flaggees(obs, plages, refs(MIDI)) == []


@pytest.mark.parametrize(
    "flags",
    [
        {"flags_r": ("INCOMPLETE",)},
        {"flags_v": ("INCOMPLETE",)},
        {"flags_v": ("HORS_PLAGE",)},
        {"flags_t": ("HORS_PLAGE",)},
    ],
    ids=["rayonnement-incomplet", "vent-incomplet", "vent-hors-plage", "temperature-hors-plage"],
)
def test_indice_deja_flagge_aucun_flag(
    plages: dict[str, tuple[float, float]], flags: dict[str, tuple[str, ...]]
) -> None:
    obs = heure(MIDI, **flags)  # type: ignore[arg-type]
    assert flaggees(obs, plages, refs(MIDI)) == []


def test_rayonnement_hors_plage_ignore(plages: dict[str, tuple[float, float]]) -> None:
    assert flaggees(heure(MIDI, rayonnement=5000.0), plages, refs(MIDI)) == []


def test_heures_desalignees_ne_se_combinent_pas(plages: dict[str, tuple[float, float]]) -> None:
    # Soleil et calme à 12:00 UTC, température chaude à 13:00 : aucune heure complète.
    obs = [
        *heure(MIDI, temperature=None),
        *heure(MIDI + HEURE, rayonnement=None, vent=None, oid=10),
    ]
    assert flaggees(obs, plages, refs(MIDI, MIDI + HEURE)) == []


def test_temperature_jamais_modifiee(plages: dict[str, tuple[float, float]]) -> None:
    obs = heure(MIDI, temperature=31.25)
    copie = list(obs)
    evaluer_radiation(obs, plages=plages, references=refs(MIDI))
    assert obs == copie
    assert obs[0].value == 31.25


def test_references_premiere_source_prioritaire() -> None:
    h1, h2 = MIDI, MIDI + HEURE
    appels: list[list[datetime]] = []

    def voisines(
        _conn: Connection, _sid: int, heures: Sequence[datetime]
    ) -> dict[datetime, ReferenceTemperature]:
        appels.append(list(heures))
        return {h1: ReferenceTemperature(24.0, "voisines", 2)}

    def modeles(
        _conn: Connection, _sid: int, heures: Sequence[datetime]
    ) -> dict[datetime, ReferenceTemperature]:
        appels.append(list(heures))
        return {h: ReferenceTemperature(26.0, "modeles", 3) for h in heures}

    r = references_temperature(None, 1, [h1, h2], (voisines, modeles))  # type: ignore[arg-type]
    assert r[h1].source == "voisines"
    assert r[h2].source == "modeles"
    # Les modèles ne sont interrogés que pour les heures non couvertes.
    assert appels == [[h1, h2], [h2]]


def test_rayonnement_nocturne_nul_pas_fige(plages: dict[str, tuple[float, float]]) -> None:
    nuit = [
        ObservationQC(
            k,
            "shortwave_radiation",
            MIDI + k * HEURE,
            0.0,
            MIDI + k * HEURE - DIX_MIN,
            MIDI + k * HEURE,
        )
        for k in range(12)
    ]
    assert evaluer_serie(nuit, plages=plages) == []


def test_flag_informatif_tant_que_la_reference_vient_des_modeles() -> None:
    assert "RADIATION_ERROR" not in FLAGS_EXCLUS
    assert observation_valide(("RADIATION_ERROR",))
    assert not observation_valide(("RADIATION_ERROR", "SAUT"))


# --- En base : référence modèles, écriture qc_events, paires conservées ---------------


def _ids(conn: Connection, config_dir: Path) -> dict[str, int]:
    seed(conn, load_referentiel(config_dir))
    payload = conn.execute(
        insert(s.raw_payloads)
        .values(
            sha256="c" * 64,
            body_sha256="d" * 64,
            hash_version=1,
            source="station:sta-test",
            fetched_at=MIDI,
            url="/",
            http_status=200,
            body_bytes=0,
            blob_path="test/radiation",
        )
        .returning(s.raw_payloads.c.id)
    ).scalar_one()
    modeles = (
        conn.execute(select(s.provider_models.c.id).order_by(s.provider_models.c.id).limit(4))
        .scalars()
        .all()
    )
    assert len(modeles) == 4
    station = conn.execute(select(s.stations.c.id, s.stations.c.location_id)).one()
    variables = dict(conn.execute(select(s.variables.c.code, s.variables.c.id)).all())
    return {
        **variables,
        "station": station.id,
        "location": station.location_id,
        "payload": payload,
        "m1": modeles[0],
        "m2": modeles[1],
        "m3": modeles[2],
        "m4": modeles[3],
    }


def _observation(
    conn: Connection, ids: dict[str, int], variable: str, h: datetime, value: float, dix_min: bool
) -> int:
    return int(
        conn.execute(
            insert(s.observations)
            .values(
                station_id=ids["station"],
                variable_id=ids[variable],
                valid_time=h,
                value=value,
                window_start=h - DIX_MIN if dix_min else None,
                window_end=h if dix_min else None,
                payload_id=ids["payload"],
            )
            .returning(s.observations.c.id)
        ).scalar_one()
    )


def _prevision(
    conn: Connection,
    ids: dict[str, int],
    modele: str,
    fetched_at: datetime,
    valeurs: Mapping[datetime, float],
    *,
    probabilite: float | None = None,
) -> None:
    run_id = conn.execute(
        insert(s.forecast_runs)
        .values(
            provider_model_id=ids[modele],
            location_id=ids["location"],
            issued_at=fetched_at - HEURE,
            fetched_at=fetched_at,
            payload_id=ids["payload"],
        )
        .returning(s.forecast_runs.c.id)
    ).scalar_one()
    for h, v in valeurs.items():
        conn.execute(
            insert(s.forecasts).values(
                run_id=run_id,
                variable_id=ids["temperature_2m"],
                valid_time=h,
                value=v,
                probability=probabilite,
                payload_id=ids["payload"],
            )
        )


@pytest.mark.db
def test_en_base_flag_ecrit_idempotent_et_paire_conservee(
    conn: Connection, config_dir: Path
) -> None:
    ids = _ids(conn, config_dir)
    conn.execute(update(s.stations).values(commissioned_on=date(2027, 1, 1)))
    soleil, couvert = MIDI, MIDI + HEURE
    temp = {
        soleil: _observation(conn, ids, "temperature_2m", soleil, 31.0, False),
        couvert: _observation(conn, ids, "temperature_2m", couvert, 31.0, False),
    }
    _observation(conn, ids, "shortwave_radiation", soleil, 900.0, True)
    _observation(conn, ids, "shortwave_radiation", couvert, 200.0, True)
    for h in (soleil, couvert):
        _observation(conn, ids, "wind_speed_10m", h, 1.0, True)

    # Retenus (bornes incluses) : m1 par son run récupéré à H exactement (27 °C), m2 par son
    # run récupéré à H - 48 h exactement (29 °C) → référence 28 °C, biais +3 °C (au seuil).
    _prevision(conn, ids, "m1", soleil, {soleil: 27.0, couvert: 27.0})
    _prevision(conn, ids, "m2", soleil - 48 * HEURE, {soleil: 29.0, couvert: 29.0})
    # Ignorés, chacun changerait la médiane s'il était pris :
    _prevision(conn, ids, "m1", soleil - 20 * HEURE, {soleil: 20.0})  # run de m1 plus ancien
    _prevision(conn, ids, "m1", soleil + DIX_MIN, {soleil: 35.0})  # récupéré après H
    _prevision(conn, ids, "m3", soleil - 48 * HEURE - DIX_MIN, {soleil: 50.0})  # > 48 h
    _prevision(conn, ids, "m4", soleil - 3 * HEURE, {soleil: 50.0}, probabilite=0.5)

    avant = conn.execute(select(s.observations).order_by(s.observations.c.id)).all()
    assert controler(conn).evenements >= 1
    evs = conn.execute(
        select(s.qc_events).where(
            s.qc_events.c.flag == "RADIATION_ERROR",
            s.qc_events.c.algorithm_version == ALGORITHME,
        )
    ).all()
    assert len(evs) == 1
    (ev,) = evs
    assert ev.observation_id == temp[soleil]
    assert ev.variable_id == ids["temperature_2m"]
    assert ev.window_start == ev.window_end == soleil
    assert ev.details["reference_c"] == 28.0
    assert ev.details["reference_n"] == 2
    assert ev.details["biais_c"] == 3.0

    # Idempotent, et aucune observation modifiée ni supprimée.
    assert controler(conn).evenements == 0
    assert conn.execute(select(s.observations).order_by(s.observations.c.id)).all() == avant

    # Flag informatif : l'heure flaggée reste dans les scores, comme l'heure couverte. L'exclure
    # avantagerait les sources proches de la médiane des modèles.
    apparier(conn)
    qc_ok = dict(
        conn.execute(
            select(s.pairs.c.observation_id, func.bool_and(s.pairs.c.qc_ok)).group_by(
                s.pairs.c.observation_id
            )
        ).all()
    )
    assert qc_ok == {temp[soleil]: True, temp[couvert]: True}


@pytest.mark.db
def test_en_base_un_seul_modele_aucun_flag(conn: Connection, config_dir: Path) -> None:
    ids = _ids(conn, config_dir)
    _observation(conn, ids, "temperature_2m", MIDI, 35.0, False)
    _observation(conn, ids, "shortwave_radiation", MIDI, 900.0, True)
    _observation(conn, ids, "wind_speed_10m", MIDI, 0.5, True)
    _prevision(conn, ids, "m1", MIDI - 3 * HEURE, {MIDI: 25.0})
    controler(conn)
    n = conn.execute(
        select(func.count()).select_from(s.qc_events).where(s.qc_events.c.flag == "RADIATION_ERROR")
    ).scalar_one()
    assert n == 0


@pytest.mark.db
def test_normalisation_refuse_un_referentiel_sans_rayonnement(
    conn: Connection, config_dir: Path, tmp_path: Path
) -> None:
    # Code déployé avant `wsb seed` : échec explicite plutôt que des heures sans rayonnement
    # jamais recalculées (normalisation incrémentale).
    ids = _ids(conn, config_dir)
    conn.execute(
        update(s.variables).where(s.variables.c.code == "shortwave_radiation").values(code="ancien")
    )
    corps = json.dumps({"query": "tempf=50", "body": "", "clock_synced": True}).encode()
    for chemin in ("station/0.json.gz", "test/radiation"):  # le second : payload de `_ids`
        (tmp_path / chemin).parent.mkdir(exist_ok=True)
        (tmp_path / chemin).write_bytes(gzip.compress(corps))
    conn.execute(
        insert(s.raw_payloads).values(
            sha256="e" * 64,
            body_sha256="f" * 64,
            hash_version=1,
            source="station:sta-test",
            fetched_at=MIDI,
            url="/",
            http_status=200,
            body_bytes=1,
            blob_path="station/0.json.gz",
        )
    )
    with pytest.raises(RuntimeError, match="wsb seed"):
        normaliser_station(
            conn, ids["station"], "sta-test", None, racine=tmp_path, maintenant=MIDI + 2 * HEURE
        )
