"""Contrôle qualité niveau 1 (#58) : plage physique, saut, valeur figée, trou, neige, base."""

import gzip
import json
from datetime import UTC, datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

import pytest
from sqlalchemy import Connection, func, insert, select

from wsb import schema as s
from wsb.pipeline.observations import Echantillon, deriver, normaliser
from wsb.pipeline.qc import (
    ALGORITHME,
    FIGE_CONFIG,
    SAUT_MAX_1H,
    EvenementQC,
    ObservationQC,
    controler,
    ecart_circulaire,
    evaluer_serie,
    flags_observation,
    hors_plage,
    observation_valide,
    plages_depuis_config,
)
from wsb.referentiel import load_referentiel
from wsb.seed import seed

H = datetime(2026, 7, 1, 12, tzinfo=UTC)
HEURE = timedelta(hours=1)
DIX_MIN = timedelta(minutes=10)


@pytest.fixture(scope="module")
def plages() -> dict[str, tuple[float, float]]:
    return {code: (p.min, p.max) for code, p in plages_depuis_config().items()}


def obs(
    variable: str,
    valid_time: datetime,
    value: float,
    *,
    oid: int | None = 1,
    window: timedelta | None = None,
    flags: tuple[str, ...] = (),
) -> ObservationQC:
    ws = valid_time - window if window is not None else None
    we = valid_time if window is not None else None
    return ObservationQC(
        id=oid,
        variable=variable,
        valid_time=valid_time,
        value=value,
        window_start=ws,
        window_end=we,
        qc_flags=flags,
    )


def test_seuils_couvrent_toutes_les_variables_canoniques(
    plages: dict[str, tuple[float, float]],
) -> None:
    codes = set(plages)
    assert set(SAUT_MAX_1H) == codes
    assert set(FIGE_CONFIG) == codes


def test_plage_physique_bornes_et_circulaire(plages: dict[str, tuple[float, float]]) -> None:
    assert not hors_plage(-50.0, -50.0, 45.0)
    assert not hors_plage(45.0, -50.0, 45.0)
    assert hors_plage(-50.1, -50.0, 45.0)
    assert hors_plage(45.1, -50.0, 45.0)
    # Direction circulaire : [0, 360[ (360 est normalisé en 0).
    assert not hors_plage(0.0, 0.0, 360.0, circulaire=True)
    assert not hors_plage(359.9, 0.0, 360.0, circulaire=True)
    assert hors_plage(360.0, 0.0, 360.0, circulaire=True)
    assert hors_plage(-0.1, 0.0, 360.0, circulaire=True)

    serie = [
        obs("temperature_2m", H, 20.0, oid=1),
        obs("temperature_2m", H + HEURE, 50.0, oid=2),
        obs("relative_humidity_2m", H, 0.5, oid=3),
    ]
    evs = evaluer_serie(serie, plages=plages)
    hp = [e for e in evs if e.flag == "HORS_PLAGE"]
    assert [(e.variable, e.observation_id) for e in hp] == [
        ("relative_humidity_2m", 3),
        ("temperature_2m", 2),
    ]


def test_saut_maximal_entre_mesures_consecutives(
    plages: dict[str, tuple[float, float]],
) -> None:
    # Saut exact au seuil (10 °C) : accepté ; > 10 °C : flag SAUT.
    serie = [
        obs("temperature_2m", H, 10.0, oid=1),
        obs("temperature_2m", H + HEURE, 20.0, oid=2),
        obs("temperature_2m", H + 2 * HEURE, 30.5, oid=3),
        # Après un trou (H+2h → H+4h), pas de contrôle de saut horaire sur H+4h.
        obs("temperature_2m", H + 4 * HEURE, 5.0, oid=4),
    ]
    evs = evaluer_serie(serie, plages=plages)
    sauts = [e for e in evs if e.flag == "SAUT"]
    assert len(sauts) == 1
    assert sauts[0].observation_id == 3
    assert sauts[0].details["delta"] == pytest.approx(10.5)


def test_ecart_circulaire(plages: dict[str, tuple[float, float]]) -> None:
    assert ecart_circulaire(355.0, 5.0) == pytest.approx(10.0)
    assert ecart_circulaire(5.0, 355.0) == pytest.approx(10.0)
    assert ecart_circulaire(0.0, 180.0) == pytest.approx(180.0)
    # Direction circulaire dans evaluer_serie : aucun faux saut à 180°, mais 360° est HORS_PLAGE.
    dirs = [
        obs("wind_direction_10m", H, 350.0, oid=1, window=DIX_MIN),
        obs("wind_direction_10m", H + HEURE, 170.0, oid=2, window=DIX_MIN),
        obs("wind_direction_10m", H + 2 * HEURE, 360.0, oid=3, window=DIX_MIN),
    ]
    evs = evaluer_serie(dirs, plages=plages_depuis_config())
    assert [e.observation_id for e in evs if e.flag == "SAUT"] == []
    assert [e.observation_id for e in evs if e.flag == "HORS_PLAGE"] == [3]


def test_valeur_figee_et_exemption_du_zero(plages: dict[str, tuple[float, float]]) -> None:
    # 5 heures identiques d'humidité : pas de flag ; 6e et 7e heures : toutes les 7 marquées.
    hr_5 = [obs("relative_humidity_2m", H + i * HEURE, 55.0, oid=i + 1) for i in range(5)]
    assert [e for e in evaluer_serie(hr_5, plages=plages) if e.flag == "VALEUR_FIGEE"] == []

    hr_7 = [obs("relative_humidity_2m", H + i * HEURE, 55.0, oid=i + 1) for i in range(7)]
    figees = [e for e in evaluer_serie(hr_7, plages=plages) if e.flag == "VALEUR_FIGEE"]
    assert [e.observation_id for e in figees] == [1, 2, 3, 4, 5, 6, 7]
    assert figees[-1].details["heures_identiques"] == 7

    # Un trou interrompt la séquence figée (3h + trou + 4h < 6h).
    coupure = [
        *[obs("temperature_2m", H + i * HEURE, 12.0, oid=i + 1) for i in range(3)],
        *[obs("temperature_2m", H + (i + 4) * HEURE, 12.0, oid=i + 10) for i in range(4)],
    ]
    assert [e for e in evaluer_serie(coupure, plages=plages) if e.flag == "VALEUR_FIGEE"] == []

    # Pluie = 0 (24h), vent = 0 (10h) et rafale = 0 (10h) : temps sec et calme légitimes.
    sec = [obs("precipitation_1h", H + i * HEURE, 0.0, oid=i + 1, window=HEURE) for i in range(24)]
    calme = [
        obs("wind_speed_10m", H + i * HEURE, 0.0, oid=100 + i, window=DIX_MIN) for i in range(10)
    ]
    rafale_nulle = [
        obs("wind_gusts_10m", H + i * HEURE, 0.0, oid=200 + i, window=HEURE) for i in range(10)
    ]
    assert [
        e
        for e in evaluer_serie(sec + calme + rafale_nulle, plages=plages)
        if e.flag == "VALEUR_FIGEE"
    ] == []

    # Pluie non nulle constante pendant 12h : capteur bloqué → VALEUR_FIGEE.
    pluie_bloquee = [
        obs("precipitation_1h", H + i * HEURE, 1.5, oid=i + 1, window=HEURE) for i in range(12)
    ]
    ev_pluie = [e for e in evaluer_serie(pluie_bloquee, plages=plages) if e.flag == "VALEUR_FIGEE"]
    assert len(ev_pluie) == 12


def test_trou_de_donnees(plages: dict[str, tuple[float, float]]) -> None:
    # Mesures à H et H+4h → 3 heures manquantes (H+1h, H+2h, H+3h).
    # Puis H+4h et H+6h → 1 heure manquante (window_start == window_end == H+5h).
    # Un écart sub-2h (ex. 1h30) ne crée pas de fenêtre inversée.
    serie = [
        obs("pressure_msl", H, 1013.0, oid=1),
        obs("pressure_msl", H + 4 * HEURE, 1012.0, oid=2),
        obs("pressure_msl", H + 6 * HEURE, 1011.0, oid=3),
        obs("pressure_msl", H + 7 * HEURE + timedelta(minutes=30), 1011.0, oid=4),
    ]
    trous = [e for e in evaluer_serie(serie, plages=plages) if e.flag == "TROU"]
    assert trous == [
        EvenementQC(
            variable="pressure_msl",
            observation_id=None,
            window_start=H + HEURE,
            window_end=H + 3 * HEURE,
            flag="TROU",
            details={"heures_manquantes": 3},
        ),
        EvenementQC(
            variable="pressure_msl",
            observation_id=None,
            window_start=H + 5 * HEURE,
            window_end=H + 5 * HEURE,
            flag="TROU",
            details={"heures_manquantes": 1},
        ),
    ]


def test_precip_solide_possible_froid_et_gel_72h(
    plages: dict[str, tuple[float, float]],
) -> None:
    # Cas 1 : T(H) = +1.5 °C (≤ 2 °C) → PRECIP_SOLIDE_POSSIBLE.
    s1 = [
        obs("temperature_2m", H, 1.5, oid=1),
        obs("precipitation_1h", H, 2.0, oid=2, window=HEURE),
    ]
    ev1 = [e for e in evaluer_serie(s1, plages=plages) if e.flag == "PRECIP_SOLIDE_POSSIBLE"]
    assert len(ev1) == 1 and ev1[0].observation_id == 2

    # Cas 2 : T(H) = +5 °C, mais gel (-1 °C) à H - 72h → PRECIP_SOLIDE_POSSIBLE (fonte possible).
    s2 = [
        obs("temperature_2m", H - 72 * HEURE, -1.0, oid=10),
        obs("temperature_2m", H, 5.0, oid=11),
        obs("precipitation_1h", H, 0.5, oid=12, window=HEURE),
    ]
    ev2 = [e for e in evaluer_serie(s2, plages=plages) if e.flag == "PRECIP_SOLIDE_POSSIBLE"]
    assert len(ev2) == 1 and ev2[0].observation_id == 12

    # Cas 3 : gel à H - 73h (> 72h) et T(H) = +5 °C → aucun flag PRECIP_SOLIDE_POSSIBLE.
    s3 = [
        obs("temperature_2m", H - 73 * HEURE, -2.0, oid=20),
        obs("temperature_2m", H, 5.0, oid=21),
        obs("precipitation_1h", H, 0.5, oid=22, window=HEURE),
    ]
    assert [e for e in evaluer_serie(s3, plages=plages) if e.flag == "PRECIP_SOLIDE_POSSIBLE"] == []

    # Cas 4 : température aberrante HORS_PLAGE (-80 °C) ne déclenche pas un faux gel sur 72h.
    s4 = [
        obs("temperature_2m", H - 10 * HEURE, -80.0, oid=30, flags=("HORS_PLAGE",)),
        obs("temperature_2m", H, 18.0, oid=31),
        obs("precipitation_1h", H, 1.0, oid=32, window=HEURE),
    ]
    assert [e for e in evaluer_serie(s4, plages=plages) if e.flag == "PRECIP_SOLIDE_POSSIBLE"] == []


def test_observation_valide_distingue_exclu_et_informatif() -> None:
    assert observation_valide(())
    assert observation_valide(("PLUIE_INCOHERENTE",))
    for flag_exclu in (
        "HORS_PLAGE",
        "INCOMPLETE",
        "CALME",
        "COMPTEUR_ANORMAL",
        "PRECIP_SOLIDE_POSSIBLE",
        "SAUT",
        "VALEUR_FIGEE",
        "TROU",
    ):
        assert not observation_valide((flag_exclu,))
        assert not observation_valide(("PLUIE_INCOHERENTE", flag_exclu))


def test_pluie_incoherente_informatif() -> None:
    tz = ZoneInfo("America/Toronto")
    pas = timedelta(seconds=78)
    echs = []
    t = H - 2 * HEURE
    i = 0
    while t <= H + HEURE:
        # P(H) = 0 mm, mais rainin annonce 0.10 in (2.54 mm > 0.5 mm) autour de H
        rainin = "0.10" if abs(t - H) <= timedelta(minutes=2) else "0.00"
        echs.append(Echantillon(i, t, {"dailyrainin": "0.00", "rainin": rainin}))
        t += pas
        i += 1
    lignes, _ = deriver(echs, [H], tz)
    (pluie_h,) = [li for li in lignes if li.variable == "precipitation_1h"]
    assert pluie_h.qc_flags == ("PLUIE_INCOHERENTE",)
    assert observation_valide(pluie_h.qc_flags)


@pytest.mark.db
def test_qc_en_base_immuable_et_idempotent(
    conn: Connection, config_dir: Path, tmp_path: Path
) -> None:
    seed(conn, load_referentiel(config_dir))
    debut = datetime(2026, 7, 1, 10, tzinfo=UTC)
    pas = timedelta(seconds=78)

    # Heure 10:00 : tempf = -80 °F (-62.22 °C, hors plage [-50, 45])
    # Heure 11:00 : tempf = 50 °F (10 °C)
    # Heure 12:00 : tempf = 86 °F (30 °C, saut de +20 °C > 10 °C)
    t = debut
    i = 0
    while t <= debut + 3 * HEURE:
        if t <= debut + timedelta(minutes=10):
            tf = -80
        elif t <= debut + HEURE + timedelta(minutes=10):
            tf = 50
        else:
            tf = 86
        corps = json.dumps(
            {
                "query": f"ID=X&PASSWORD=***&tempf={tf}&dailyrainin=0.00",
                "body": "",
                "clock_synced": True,
            }
        ).encode()
        chemin = f"station/sta-test/{i}.json.gz"
        (tmp_path / chemin).parent.mkdir(parents=True, exist_ok=True)
        (tmp_path / chemin).write_bytes(gzip.compress(corps))
        conn.execute(
            insert(s.raw_payloads).values(
                sha256=f"{i:064x}",
                body_sha256="b" * 64,
                hash_version=1,
                source="station:sta-test",
                fetched_at=t,
                url="/",
                http_status=200,
                body_bytes=len(corps),
                blob_path=chemin,
            )
        )
        t += pas
        i += 1

    maintenant = datetime(2026, 8, 1, tzinfo=UTC)
    normaliser(conn, racine=tmp_path, maintenant=maintenant)

    avant = conn.execute(select(s.observations).order_by(s.observations.c.id)).all()
    assert len(avant) == 6

    vid_temp = conn.execute(
        select(s.variables.c.id).where(s.variables.c.code == "temperature_2m")
    ).scalar_one()
    obs_temp = {
        r.valid_time: r
        for r in conn.execute(
            select(s.observations).where(s.observations.c.variable_id == vid_temp)
        ).all()
    }
    # HORS_PLAGE posé dès la normalisation dans observations.qc_flags, valeur intacte.
    assert obs_temp[debut].qc_flags == ["HORS_PLAGE"]
    assert obs_temp[debut].value == pytest.approx((-80 - 32) * 5 / 9)

    bilan1 = controler(conn)
    assert bilan1.evenements >= 2
    assert bilan1.stations == ["sta-test"]

    # Relancer est idempotent (0 nouvel événement).
    bilan2 = controler(conn)
    assert bilan2.evenements == 0

    # Aucune ligne de observations n'a été supprimée ni modifiée.
    apres = conn.execute(select(s.observations).order_by(s.observations.c.id)).all()
    assert apres == avant

    # Les flags combinés unissent observations.qc_flags et qc_events (version ALGORITHME).
    flags_10h = flags_observation(conn, obs_temp[debut].id, algorithm_version=ALGORITHME)
    assert "HORS_PLAGE" in flags_10h
    assert not observation_valide(flags_10h)

    flags_11h = flags_observation(conn, obs_temp[debut + HEURE].id, algorithm_version=ALGORITHME)
    assert "SAUT" in flags_11h  # saut de -62.22 °C à +10 °C
    flags_12h = flags_observation(
        conn, obs_temp[debut + 2 * HEURE].id, algorithm_version=ALGORITHME
    )
    assert "SAUT" in flags_12h  # saut de +10 °C à +30 °C

    assert (
        conn.execute(
            select(func.count())
            .select_from(s.qc_events)
            .where(s.qc_events.c.algorithm_version == ALGORITHME)
        ).scalar_one()
        == bilan1.evenements
    )
