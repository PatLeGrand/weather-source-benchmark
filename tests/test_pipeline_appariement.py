"""Appariement (#60) : jeu synthétique à nombre de paires et erreurs connus."""

from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

import pytest
from sqlalchemy import Connection, func, insert, select, text

from wsb import schema as s
from wsb.pipeline.appariement import ALGORITHME, apparier
from wsb.pipeline.qc import ALGORITHME as QC
from wsb.referentiel import load_referentiel
from wsb.seed import seed

pytestmark = pytest.mark.db
# Fin de l'heure d'été à Montréal : 2026-11-01 06:00 UTC (02:00 EDT → 01:00 EST).
T = datetime(2026, 11, 1, 12, tzinfo=UTC)
H = timedelta(hours=1)
TORONTO = ZoneInfo("America/Toronto")

# (issued_at, valeur prévue de température à T, tranche attendue) ; observation à T : 10,0 °C.
RUNS = [
    (T, 10.5, "0-6"),
    (T - timedelta(hours=5, minutes=30), 11.0, "0-6"),
    (T - 6 * H, 9.0, "6-24"),
    (T - timedelta(hours=23, minutes=30), 12.0, "6-24"),
    # 24 h réelles, mais 23 h d'horloge murale locale à cause du changement d'heure.
    (datetime(2026, 10, 31, 8, tzinfo=TORONTO), 8.0, "24-48"),
    (T - 47.5 * H, 10.25, "24-48"),
    (T - 48 * H, 13.0, "48-72"),
    (T - 71.5 * H, 7.0, "48-72"),
    (T - 72 * H, 10.0, "72+"),
    (T - 100 * H, 14.0, "72+"),
]


@pytest.fixture
def ids(conn: Connection, config_dir: Path) -> dict[str, int]:
    seed(conn, load_referentiel(config_dir))
    loc = conn.execute(select(s.locations)).one()
    autre = conn.execute(
        insert(s.locations)
        .values(code="autre", name="Autre", lat=46.0, lon=-74.0, zone_id=loc.zone_id)
        .returning(s.locations.c.id)
    ).scalar_one()
    payload = conn.execute(
        insert(s.raw_payloads)
        .values(
            sha256="a" * 64,
            body_sha256="b" * 64,
            hash_version=1,
            source="station:sta-test",
            fetched_at=T,
            url="/",
            http_status=200,
            body_bytes=0,
            blob_path="test/appariement",
        )
        .returning(s.raw_payloads.c.id)
    ).scalar_one()
    variables = dict(conn.execute(select(s.variables.c.code, s.variables.c.id)).all())
    return {
        **variables,
        "station": conn.execute(select(s.stations.c.id)).scalar_one(),
        "location": loc.id,
        "autre": autre,
        "source": conn.execute(select(func.min(s.provider_models.c.id))).scalar_one(),
        "payload": payload,
    }


def run(
    conn: Connection,
    ids: dict[str, int],
    issued_at: datetime | None,
    *,
    location: str = "location",
    fetched_at: datetime | None = None,
) -> int:
    return int(
        conn.execute(
            insert(s.forecast_runs)
            .values(
                provider_model_id=ids["source"],
                location_id=ids[location],
                issued_at=issued_at,
                fetched_at=fetched_at or issued_at,
                payload_id=ids["payload"],
            )
            .returning(s.forecast_runs.c.id)
        ).scalar_one()
    )


def prevision(
    conn: Connection,
    ids: dict[str, int],
    run_id: int,
    variable: str,
    valid_time: datetime,
    value: float,
    *,
    fenetre: bool = False,
) -> int:
    return int(
        conn.execute(
            insert(s.forecasts)
            .values(
                run_id=run_id,
                variable_id=ids[variable],
                valid_time=valid_time,
                value=value,
                window_start=valid_time - H if fenetre else None,
                window_end=valid_time if fenetre else None,
                payload_id=ids["payload"],
            )
            .returning(s.forecasts.c.id)
        ).scalar_one()
    )


def observation(
    conn: Connection,
    ids: dict[str, int],
    variable: str,
    valid_time: datetime,
    value: float,
    *,
    fenetre: bool = False,
    flags: tuple[str, ...] = (),
) -> int:
    return int(
        conn.execute(
            insert(s.observations)
            .values(
                station_id=ids["station"],
                variable_id=ids[variable],
                valid_time=valid_time,
                value=value,
                window_start=valid_time - H if fenetre else None,
                window_end=valid_time if fenetre else None,
                qc_flags=list(flags),
                payload_id=ids["payload"],
            )
            .returning(s.observations.c.id)
        ).scalar_one()
    )


def paires(conn: Connection) -> list[tuple[Any, ...]]:
    return [
        tuple(r)
        for r in conn.execute(
            select(
                s.pairs.c.forecast_id,
                s.pairs.c.lead_time_hours,
                s.pairs.c.lead_bin,
                s.pairs.c.error,
                s.pairs.c.qc_ok,
            )
            .where(s.pairs.c.algorithm_version == ALGORITHME)
            .order_by(s.pairs.c.forecast_id)
        )
    ]


def test_bout_en_bout_tranches_et_erreurs(conn: Connection, ids: dict[str, int]) -> None:
    obs_t = observation(conn, ids, "temperature_2m", T.astimezone(TORONTO), 10.0)
    attendues = {}
    for issued, valeur, tranche in RUNS:
        r = run(conn, ids, issued, fetched_at=issued + timedelta(minutes=10))
        f = prevision(conn, ids, r, "temperature_2m", T, valeur)
        lead = (T - issued).total_seconds() / 3600
        attendues[f] = (lead, tranche, valeur - 10.0)
    dernier = r
    # Prévision sans observation, autre location, autre variable : aucune paire.
    prevision(conn, ids, dernier, "temperature_2m", T + H, 99.0)
    prevision(conn, ids, run(conn, ids, T - H, location="autre"), "temperature_2m", T, 99.0)
    prevision(conn, ids, dernier, "dew_point_2m", T, 99.0)
    # Snapshot sans émission publiée : apparié, sans échéance ni tranche.
    snap = prevision(
        conn, ids, run(conn, ids, None, fetched_at=T - 3 * H), "temperature_2m", T, 9.5
    )

    # La session locale ne change rien : la comparaison porte sur des instants UTC.
    conn.execute(text("SET LOCAL TIME ZONE 'America/Toronto'"))
    bilan = apparier(conn)

    assert bilan.nouvelles == len(RUNS) + 1
    obtenues = {f: (lead, b, err) for f, lead, b, err, ok in paires(conn) if f != snap}
    assert obtenues == attendues
    assert [p for p in paires(conn) if p[0] == snap] == [(snap, None, None, -0.5, True)]
    assert conn.execute(select(s.pairs.c.observation_id).distinct()).scalars().all() == [obs_t]
    assert apparier(conn).nouvelles == 0


def test_direction_circulaire(conn: Connection, ids: dict[str, int]) -> None:
    observation(conn, ids, "wind_direction_10m", T, 350.0)
    r = run(conn, ids, T - H)
    prevision(conn, ids, r, "wind_direction_10m", T, 10.0)
    observation(conn, ids, "wind_direction_10m", T + H, 10.0)
    prevision(conn, ids, r, "wind_direction_10m", T + H, 350.0)
    apparier(conn)
    assert [p[3] for p in paires(conn)] == [20.0, -20.0]


def test_fenetre_exigee_pour_les_cumuls(conn: Connection, ids: dict[str, int]) -> None:
    observation(conn, ids, "precipitation_1h", T, 1.0, fenetre=True)
    r = run(conn, ids, T - H)
    avec = prevision(conn, ids, r, "precipitation_1h", T, 1.5, fenetre=True)
    prevision(conn, ids, run(conn, ids, T - 2 * H), "precipitation_1h", T, 0.0)
    apparier(conn)
    assert [(p[0], p[3]) for p in paires(conn)] == [(avec, 0.5)]


@pytest.mark.parametrize(
    "bascule",
    [
        datetime(2026, 3, 8, 7, tzinfo=UTC),  # 02:00 EST → 03:00 EDT
        datetime(2026, 11, 1, 6, tzinfo=UTC),  # 02:00 EDT → 01:00 EST
        datetime(2027, 3, 14, 7, tzinfo=UTC),  # 02:00 EST → 03:00 EDT
    ],
)
def test_nuit_de_changement_d_heure_ni_perte_ni_doublon(
    conn: Connection, ids: dict[str, int], bascule: datetime
) -> None:
    """Série horaire qui traverse le changement d'heure (#214) : une paire par heure UTC."""
    heures = [bascule + k * H for k in range(-3, 4)]
    murales = {h.astimezone(TORONTO).replace(tzinfo=None) for h in heures}
    # Le test traverse bien le saut : heure locale répétée à l'automne, trou au printemps.
    assert len(murales) == (6 if bascule.month == 11 else 7)
    r = run(conn, ids, heures[0] - 6 * H)
    attendues = {}
    for k, h in enumerate(heures):
        observation(conn, ids, "temperature_2m", h.astimezone(TORONTO), 10.0 + k)
        observation(conn, ids, "precipitation_1h", h, float(k), fenetre=True)
        f = prevision(conn, ids, r, "temperature_2m", h, 11.0 + k)
        attendues[f] = (6.0 + k, 1.0)
        f = prevision(conn, ids, r, "precipitation_1h", h, k + 0.5, fenetre=True)
        attendues[f] = (6.0 + k, 0.5)

    conn.execute(text("SET LOCAL TIME ZONE 'America/Toronto'"))
    assert apparier(conn).nouvelles == 2 * len(heures)
    assert {f: (lead, err) for f, lead, _, err, _ in paires(conn)} == attendues
    distinctes = select(func.count(s.pairs.c.observation_id.distinct()))
    assert conn.execute(distinctes).scalar_one() == 2 * len(heures)
    assert apparier(conn).nouvelles == 0


def test_qc_ok_herite_et_rafraichi(conn: Connection, ids: dict[str, int]) -> None:
    hors_plage = observation(conn, ids, "temperature_2m", T, 60.0, flags=("HORS_PLAGE",))
    informatif = observation(conn, ids, "temperature_2m", T + H, 10.0, flags=("PLUIE_INCOHERENTE",))
    plus_tard = observation(conn, ids, "temperature_2m", T + 2 * H, 10.0)
    r = run(conn, ids, T - H)
    for t in (T, T + H, T + 2 * H):
        prevision(conn, ids, r, "temperature_2m", t, 11.0)

    apparier(conn)
    qc_ok = dict(conn.execute(select(s.pairs.c.observation_id, s.pairs.c.qc_ok)).all())
    assert qc_ok == {hors_plage: False, informatif: True, plus_tard: True}

    # Un événement QC postérieur à l'appariement est répercuté sans dupliquer la paire.
    for version in ("qc-0", QC):
        conn.execute(
            insert(s.qc_events).values(
                station_id=ids["station"],
                variable_id=ids["temperature_2m"],
                observation_id=plus_tard,
                window_start=T + H,
                window_end=T + 2 * H,
                flag="SAUT",
                algorithm_version=version,
            )
        )
    bilan = apparier(conn)
    assert (bilan.nouvelles, bilan.qc_modifiees) == (0, 1)
    assert (
        conn.execute(
            select(s.pairs.c.qc_ok).where(s.pairs.c.observation_id == plus_tard)
        ).scalar_one()
        is False
    )


def _mise_en_service(conn: Connection, ids: dict[str, int], jour: Any) -> None:
    conn.execute(
        s.stations.update().where(s.stations.c.id == ids["station"]).values(commissioned_on=jour)
    )


def test_sans_mise_en_service_aucune_paire_exploitable(
    conn: Connection, ids: dict[str, int]
) -> None:
    _mise_en_service(conn, ids, None)
    observation(conn, ids, "temperature_2m", T, 10.0)
    prevision(conn, ids, run(conn, ids, T - H), "temperature_2m", T, 11.0)
    assert apparier(conn).nouvelles == 1
    assert [p[-1] for p in paires(conn)] == [False]


def test_mise_en_service_renseignee_apres_coup(conn: Connection, ids: dict[str, int]) -> None:
    """Borne à 00:00 UTC ; une fenêtre ouverte avant la mise en service reste exclue."""
    _mise_en_service(conn, ids, None)
    jour = T.date()
    minuit = datetime.combine(jour, datetime.min.time(), UTC)
    r = run(conn, ids, minuit - 12 * H)
    cas = {
        "veille": (minuit - H, False, False),
        "minuit": (minuit, False, True),
        "fenetre a cheval": (minuit, True, False),  # fenêtre [23:00 veille, 00:00]
        "fenetre du jour": (minuit + H, True, True),
    }
    attendu = {}
    for t, fenetre, ok in cas.values():
        variable = "precipitation_1h" if fenetre else "temperature_2m"
        observation(conn, ids, variable, t, 0.0, fenetre=fenetre)
        attendu[prevision(conn, ids, r, variable, t, 1.0, fenetre=fenetre)] = ok
    assert apparier(conn).nouvelles == len(cas)
    assert {p[0]: p[-1] for p in paires(conn)} == dict.fromkeys(attendu, False)

    _mise_en_service(conn, ids, jour)
    # Session locale sans effet : la borne est 00:00 UTC.
    conn.execute(text("SET LOCAL TIME ZONE 'America/Toronto'"))
    bilan = apparier(conn)
    assert (bilan.nouvelles, bilan.qc_modifiees) == (0, 2)
    assert {p[0]: p[-1] for p in paires(conn)} == attendu
    assert apparier(conn).qc_modifiees == 0  # idempotent
    assert conn.execute(select(func.count()).select_from(s.observations)).scalar_one() == 4
