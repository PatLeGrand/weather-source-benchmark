"""Normalisation des observations station (#56) : règles de variables.yaml (#29)."""

import gzip
import json
from datetime import UTC, datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

import pytest
import yaml
from sqlalchemy import Connection, func, insert, select

from wsb import schema as s
from wsb.pipeline.observations import (
    STATION,
    WU_PWS,
    Echantillon,
    Ligne,
    _releve_wu,
    deriver,
    echantillons_wu,
    normaliser,
)
from wsb.referentiel import load_referentiel
from wsb.registry import CONFIG_DIR
from wsb.seed import seed

TZ = ZoneInfo("America/Toronto")
H = datetime(2026, 7, 1, 12, tzinfo=UTC)
M = timedelta(minutes=1)
PAS = timedelta(seconds=78)
HEURE_1 = timedelta(hours=1)


def ech(t: datetime, pid: int = 0, **champs: object) -> Echantillon:
    return Echantillon(pid, t, {k: str(v) for k, v in champs.items()})


def serie(debut: datetime, fin: datetime, **champs: object) -> list[Echantillon]:
    out, t, i = [], debut, 0
    while t <= fin:
        out.append(ech(t, i, **champs))
        t, i = t + PAS, i + 1
    return out


def une(lignes: list[Ligne], code: str, h: datetime = H) -> Ligne:
    (ligne,) = [li for li in lignes if li.variable == code and li.valid_time == h]
    return ligne


def pluie(points: list[tuple[datetime, int]], heures: list[datetime]) -> dict[datetime, Ligne]:
    echs = [ech(t, i, dailyrainin=f"{d / 100:.2f}") for i, (t, d) in enumerate(points)]
    lignes, _ = deriver(echs, heures, TZ)
    return {li.valid_time: li for li in lignes if li.variable == "precipitation_1h"}


def reguliere(debut: datetime, fin: datetime, d: int = 0) -> list[tuple[datetime, int]]:
    return [(e.recu, d) for e in serie(debut, fin)]


def test_mapping_conforme_a_variables_yaml() -> None:
    doc = yaml.safe_load((CONFIG_DIR / "variables.yaml").read_text(encoding="utf-8"))
    attendu = {v["code"]: (v["station"]["champ"], v["station"]["regle"]) for v in doc["variables"]}
    assert {code: (champ, regle) for code, champ, _, regle in STATION} == attendu


def test_rayonnement_moyenne_10min_en_w_m2() -> None:
    # Console : solarRadiation déjà en W/m² ; moyenne des échantillons de ]H-10 min, H].
    echs = [ech(H - 11 * M, 1, solarRadiation=50)] + [
        ech(H - k * M, 10 + k, solarRadiation=v)
        for k, v in zip(range(9, -1, -2), (600, 700, 800, 900, 1000), strict=True)
    ]
    lignes, _ = deriver(echs, [H], TZ)
    r = une(lignes, "shortwave_radiation")
    assert r.value == pytest.approx(800.0)
    assert (r.window_start, r.window_end, r.qc_flags) == (H - 10 * M, H, ())


def test_instantanees_plus_proche_et_egalite_au_plus_ancien() -> None:
    echs = [
        ech(H - 6 * M, 1, tempf=0),
        ech(H - 2 * M, 2, tempf=50, humidity=40, baromin=30),
        ech(H + 2 * M, 3, tempf=68, humidity=41),
        ech(H + 6 * M, 4, tempf=212),
    ]
    lignes, _ = deriver(echs, [H], TZ)
    t = une(lignes, "temperature_2m")
    assert t.value == pytest.approx(10.0)
    assert (t.payload_id, t.window_start, t.qc_flags) == (2, None, ())
    assert une(lignes, "pressure_msl").value == pytest.approx(1015.9166, abs=1e-3)
    assert not [li for li in lignes if li.variable == "dew_point_2m"]


def test_vent_moyenne_vectorielle_rafale_et_incomplet() -> None:
    echs = serie(H - HEURE_1, H, windspeedmph=10, windgustmph=20, winddir=350)
    echs[-1] = ech(H, 999, windspeedmph=10, windgustmph=30, winddir=10)
    lignes, calmes = deriver(echs, [H], TZ)
    assert calmes == []
    d = une(lignes, "wind_direction_10m")
    assert (d.window_start, d.window_end) == (H - 10 * M, H)
    assert 350 < d.value < 360
    nord = [
        ech(H - 2 * M, 0, windspeedmph=10, winddir=350),
        ech(H - M, 1, windspeedmph=10, winddir=10),
    ]
    v = une(deriver(nord, [H], TZ)[0], "wind_direction_10m").value
    assert min(v, 360 - v) == pytest.approx(0, abs=1e-9)
    assert une(lignes, "wind_speed_10m").value == pytest.approx(4.4704)
    g = une(lignes, "wind_gusts_10m")
    assert g.value == pytest.approx(13.4112)
    assert (g.qc_flags, g.payload_id) == ((), 999)

    peu = [ech(H - M, 0, windspeedmph=10, windgustmph=12, winddir=90)]
    lignes, _ = deriver(peu, [H], TZ)
    assert une(lignes, "wind_speed_10m").qc_flags == ("INCOMPLETE",)
    assert une(lignes, "wind_gusts_10m").qc_flags == ("INCOMPLETE",)


def test_vent_calme_sans_direction() -> None:
    echs = serie(H - 10 * M + PAS, H, windspeedmph=0.5, winddir=0)
    echs += serie(H - 10 * M + 2 * PAS, H, windspeedmph=0.5, winddir=180)
    echs.sort(key=lambda e: e.recu)
    lignes, calmes = deriver(echs, [H], TZ)
    assert [c.valid_time for c in calmes] == [H]
    assert not [li for li in lignes if li.variable == "wind_direction_10m"]


def test_pluie_cumul_par_heure_de_fin() -> None:
    debut = H - 2 * HEURE_1
    pts = [(t, 10 + i) for i, (t, _) in enumerate(reguliere(debut, H + 20 * M))]
    res = pluie(pts, [H - 2 * HEURE_1, H])
    dans_h = [d for t, d in pts if H - HEURE_1 < t <= H]
    precedent = max(d for t, d in pts if t <= H - HEURE_1)
    assert res[H].value == pytest.approx((dans_h[-1] - precedent) * 0.254)
    assert res[H].qc_flags == ()
    assert res[H].window_start == H - HEURE_1
    assert "INCOMPLETE" in res[H - 2 * HEURE_1].qc_flags  # rien avant la série


def test_pluie_remise_a_zero_a_minuit_local() -> None:
    minuit = datetime(2026, 7, 2, 4, 0, 30, tzinfo=UTC)  # 00:00:30 à Toronto (UTC-4)
    pts = reguliere(minuit - 2 * HEURE_1, minuit - M, 50) + reguliere(minuit, minuit + HEURE_1, 0)
    h = minuit.replace(minute=0, second=0) + HEURE_1
    res = pluie(pts, [h - HEURE_1, h])
    assert res[h].value == 0 and res[h].qc_flags == ()
    assert res[h - HEURE_1].value == 0 and res[h - HEURE_1].qc_flags == ()


@pytest.mark.parametrize(
    "minuit",
    [
        datetime(2026, 3, 9, 4, 0, 30, tzinfo=UTC),  # premier minuit en heure d'été (UTC-4)
        datetime(2026, 11, 2, 5, 0, 30, tzinfo=UTC),  # premier minuit en heure normale (UTC-5)
        datetime(2027, 3, 15, 4, 0, 30, tzinfo=UTC),
    ],
)
def test_pluie_remise_a_zero_apres_changement_d_heure(minuit: datetime) -> None:
    pts = reguliere(minuit - 2 * HEURE_1, minuit - M, 50) + reguliere(minuit, minuit + HEURE_1, 0)
    h = minuit.replace(minute=0, second=0) + HEURE_1
    res = pluie(pts, [h - HEURE_1, h])
    assert res[h].value == 0 and res[h].qc_flags == ()
    assert res[h - HEURE_1].value == 0 and res[h - HEURE_1].qc_flags == ()


@pytest.mark.parametrize(
    "bascule",
    [
        datetime(2026, 3, 8, 7, tzinfo=UTC),
        datetime(2026, 11, 1, 6, tzinfo=UTC),
        datetime(2027, 3, 14, 7, tzinfo=UTC),
    ],
)
def test_heures_utc_continues_a_travers_le_changement_d_heure(bascule: datetime) -> None:
    heures = [bascule + k * HEURE_1 for k in range(-2, 3)]
    echs = serie(heures[0] - HEURE_1, heures[-1], tempf=50.0)
    lignes, _ = deriver(echs, heures, TZ)
    temperatures = sorted(
        (li.valid_time, li.value) for li in lignes if li.variable == "temperature_2m"
    )
    assert [t for t, _ in temperatures] == heures
    assert all(v == pytest.approx(10.0) for _, v in temperatures)


def test_pluie_remise_a_zero_espacee_de_plus_de_5_min_et_pluie_apres_minuit() -> None:
    minuit = datetime(2026, 7, 2, 4, 0, 30, tzinfo=UTC)  # 00:00:30 à Toronto
    h = minuit.replace(minute=0, second=0)  # heure close à minuit local
    pts = [*reguliere(h - 2 * HEURE_1, minuit - 7 * M, 50), (minuit, 2)]
    pts += reguliere(minuit + PAS, minuit + 2 * HEURE_1, 2)
    res = pluie(pts, [h, h + HEURE_1, h + 2 * HEURE_1])
    assert res[h].qc_flags == ("INCOMPLETE",)
    assert res[h + HEURE_1].value == pytest.approx(2 * 0.254)
    # Δ = d en b reste dans la zone suspecte de ±30 min.
    assert res[h + HEURE_1].qc_flags == ("COMPTEUR_ANORMAL", "INCOMPLETE")
    assert res[h + 2 * HEURE_1].qc_flags == ()


def test_pluie_sans_fuseau_toute_baisse_confirmee_est_anormale() -> None:
    minuit = datetime(2026, 7, 2, 4, 0, 30, tzinfo=UTC)
    pts = reguliere(minuit - 2 * HEURE_1, minuit - M, 50) + reguliere(minuit, minuit + HEURE_1, 0)
    echs = [ech(t, i, dailyrainin=f"{d / 100:.2f}") for i, (t, d) in enumerate(pts)]
    h = minuit.replace(minute=0, second=0) + HEURE_1
    ligne = une(deriver(echs, [h], None)[0], "precipitation_1h", h)
    assert (ligne.value, ligne.qc_flags) == (0, ("COMPTEUR_ANORMAL",))


def test_pluie_baisse_hors_minuit_ne_cree_pas_de_pluie() -> None:
    pts = reguliere(H - 2 * HEURE_1, H - 30 * M, 50) + reguliere(H - 29 * M, H + HEURE_1, 0)
    res = pluie(pts, [H])
    assert res[H].value == 0
    assert res[H].qc_flags == ("COMPTEUR_ANORMAL",)


def test_pluie_creux_transitoire_et_pic() -> None:
    pts = reguliere(H - 2 * HEURE_1, H + HEURE_1 + 20 * M, 50)
    i = next(k for k, (t, _) in enumerate(pts) if t > H - 30 * M)
    pts[i] = (pts[i][0], 0)
    res = pluie(pts, [H, H + HEURE_1])
    assert res[H].value == 0 and res[H].qc_flags == ("COMPTEUR_ANORMAL",)
    assert res[H + HEURE_1].qc_flags == ()


def test_pluie_baisse_sans_suivant_dans_15_min() -> None:
    pts = reguliere(H - 2 * HEURE_1, H - 30 * M, 50)
    pts += [(H - 29 * M, 0), *reguliere(H - 10 * M, H + HEURE_1, 0)]
    res = pluie(pts, [H])
    assert set(res[H].qc_flags) == {"COMPTEUR_ANORMAL", "INCOMPLETE"}


def test_pluie_intensite_aberrante() -> None:
    pts = reguliere(H - 2 * HEURE_1, H - 30 * M, 0) + reguliere(H - 29 * M, H + HEURE_1, 200)
    res = pluie(pts, [H])
    assert res[H].value == pytest.approx(200 * 0.254)
    assert res[H].qc_flags == ("COMPTEUR_ANORMAL",)


def test_pluie_trou_de_plus_de_15_min() -> None:
    pts = reguliere(H - 2 * HEURE_1, H - 40 * M) + reguliere(H - 20 * M, H + HEURE_1)
    assert pluie(pts, [H])[H].qc_flags == ("INCOMPLETE",)


def test_calcul_incremental_identique_au_calcul_complet() -> None:
    pts = reguliere(H - 4 * HEURE_1, H - 2 * HEURE_1, 5)
    pts += [(t, 5 + k) for k, (t, _) in enumerate(reguliere(H - 2 * HEURE_1 + M, H + HEURE_1))]
    creux = next(k for k, (t, _) in enumerate(pts) if t > H - 20 * M)
    pts[creux] = (pts[creux][0], 0)
    echs = [ech(t, i, dailyrainin=f"{d / 100:.2f}") for i, (t, d) in enumerate(pts)]
    heures = [H, H + HEURE_1]
    complet, _ = deriver(echs, heures, TZ)
    assert "COMPTEUR_ANORMAL" in une(complet, "precipitation_1h").qc_flags
    for coupe in range(1, 60):
        assert deriver(echs[coupe:], heures, TZ)[0] == complet


@pytest.mark.db
def test_normaliser_rejouable(conn: Connection, config_dir: Path, tmp_path: Path) -> None:
    seed(conn, load_referentiel(config_dir))
    debut = datetime(2026, 7, 1, 10, tzinfo=UTC)
    for i, e in enumerate(serie(debut, debut + 3 * HEURE_1, tempf=50, dailyrainin="0.00")):
        synchro = i != 5
        corps = json.dumps(
            {
                "query": "ID=X&PASSWORD=***&tempf=50&dailyrainin=0.00",
                "body": "",
                "clock_synced": synchro,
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
                fetched_at=e.recu,
                url="/",
                http_status=200,
                body_bytes=len(corps),
                blob_path=chemin,
            )
        )
    maintenant = datetime(2026, 8, 1, tzinfo=UTC)
    premier = normaliser(conn, racine=tmp_path, maintenant=maintenant)
    heures = (
        conn.execute(
            select(s.observations.c.valid_time).distinct().order_by(s.observations.c.valid_time)
        )
        .scalars()
        .all()
    )
    assert heures == [debut, debut + HEURE_1, debut + 2 * HEURE_1]  # 13:00 non close
    assert premier.observations == 6
    second = normaliser(conn, racine=tmp_path, maintenant=maintenant)
    assert second.observations == 0
    assert conn.execute(select(func.count()).select_from(s.observations)).scalar_one() == 6


# --- Source API PWS de WU (#150) ---------------------------------------------------------

FIXTURE_WU = Path(__file__).parent / "fixtures" / "wu_pws" / "all_1day.json"
CAPTURE_WU = datetime(2026, 11, 25, 16, 56, 52, tzinfo=UTC)  # PROVENANCE.md


def releve_wu(t: datetime, **imperial: float) -> dict[str, object]:
    return {
        "obsTimeUtc": t.strftime("%Y-%m-%dT%H:%M:%SZ"),
        "humidityAvg": 50.0,
        "winddirAvg": 180,
        "imperial": {"tempAvg": 50.0, "pressureMax": 30.0, "pressureMin": 29.98, **imperial},
    }


def blob_wu(racine: Path, nom: str, releves: list[dict[str, object]]) -> str:
    chemin = f"wu-pws/sta-test/{nom}.json.gz"
    (racine / chemin).parent.mkdir(parents=True, exist_ok=True)
    (racine / chemin).write_bytes(gzip.compress(json.dumps({"observations": releves}).encode()))
    return chemin


def test_wu_releve_reel_traduit_vers_les_champs_d_envoi() -> None:
    releve = json.loads(FIXTURE_WU.read_text())["observations"][0]
    lu = _releve_wu(releve)
    assert lu is not None
    t, champs = lu
    assert t == datetime(2026, 11, 25, 16, 29, 37, tzinfo=UTC)
    assert champs == {
        "tempf": "71.9",
        "humidity": "20.0",
        "dewptf": "28.5",
        "windspeedmph": "0.0",
        "winddir": "122",
        "windgustmph": "0.0",
        "dailyrainin": "0.0",
        "baromin": "29.89",
        "solarRadiation": "0.7",  # solarRadiationHigh : seul champ solaire de all/1day
    }
    lignes, _ = deriver([Echantillon(1, t, champs)], [t], TZ, WU_PWS)
    assert une(lignes, "shortwave_radiation", t).value == pytest.approx(0.7)
    assert une(lignes, "temperature_2m", t).value == pytest.approx(22.1667, abs=1e-4)
    assert une(lignes, "pressure_msl", t).value == pytest.approx(1012.1916, abs=1e-4)  # 29.89 inHg


def test_wu_releve_sans_heure_ou_valeur_non_numerique() -> None:
    assert _releve_wu({"imperial": {"tempAvg": 50}}) is None
    lu = _releve_wu({"obsTimeUtc": "2026-11-25T16:00:00Z", "imperial": {"tempAvg": None}})
    assert lu == (datetime(2026, 11, 25, 16, tzinfo=UTC), {})


def test_wu_reponse_reelle_ignore_l_intervalle_ouvert(tmp_path: Path) -> None:
    chemin = "wu-pws/sta-test/reel.json.gz"
    (tmp_path / chemin).parent.mkdir(parents=True)
    (tmp_path / chemin).write_bytes(gzip.compress(FIXTURE_WU.read_bytes()))
    echs = echantillons_wu([(7, CAPTURE_WU, chemin)], tmp_path)
    # Relevés de 16:29:37 à 16:54:20 ; le dernier est à moins de 5 min de la capture.
    temps = [e.recu.strftime("%H:%M:%S") for e in echs]
    assert temps[0] == "16:29:37"
    assert "16:54:20" not in temps
    assert all(e.recu <= CAPTURE_WU - 5 * M for e in echs)
    assert {e.payload_id for e in echs} == {7}


def test_wu_premier_payload_archive_l_emporte(tmp_path: Path) -> None:
    t = H - 30 * M
    a = blob_wu(tmp_path, "a", [releve_wu(t, tempAvg=50.0)])
    b = blob_wu(tmp_path, "b", [releve_wu(t, tempAvg=68.0), releve_wu(t + 5 * M)])
    echs = echantillons_wu([(2, H + M, b), (1, H, a)], tmp_path)
    assert [(e.payload_id, e.recu, e.champs["tempf"]) for e in echs] == [
        (1, t, "50.0"),
        (2, t + 5 * M, "50.0"),
    ]


def test_wu_profil_5_min_completude() -> None:
    def cinq_min(n: int) -> list[Echantillon]:
        return [
            ech(H - k * 5 * M, k, windspeedmph=10, windgustmph=20, winddir=90)
            for k in range(n - 1, -1, -1)
        ]

    lignes, _ = deriver(cinq_min(12), [H], TZ, WU_PWS)
    assert all(li.qc_flags == () for li in lignes)
    lignes, _ = deriver(cinq_min(8), [H], TZ, WU_PWS)
    assert une(lignes, "wind_gusts_10m").qc_flags == ("INCOMPLETE",)
    assert une(lignes, "wind_speed_10m").qc_flags == ()
    # Avec le profil console, 2 relevés par 10 min seraient INCOMPLETE.
    lignes, _ = deriver(cinq_min(12), [H], TZ)
    assert une(lignes, "wind_speed_10m").qc_flags == ("INCOMPLETE",)
    # Un seul relevé (celui de H) dans ]H-5 min, H+5 min] : déjà une moyenne 5 min, complet.
    lignes, _ = deriver(cinq_min(12), [H + 5 * M], TZ, WU_PWS)
    assert une(lignes, "wind_speed_10m", H + 5 * M).qc_flags == ()
    assert une(lignes, "wind_direction_10m", H + 5 * M).qc_flags == ()


def test_wu_ecarts_irreguliers_sans_heure_incomplete() -> None:
    # Écarts réels de 4,5 à 6,5 min (revue #153) : aucune heure INCOMPLETE pour le vent.
    ecarts = [timedelta(minutes=4, seconds=30), timedelta(minutes=6, seconds=30)]
    echs, t, k = [], H - 4 * HEURE_1, 0
    while t <= H + HEURE_1:
        echs.append(ech(t, k, windspeedmph=10, windgustmph=20, winddir=90))
        t, k = t + ecarts[k % 2], k + 1
    heures = [H - 3 * HEURE_1 + i * HEURE_1 for i in range(4)]
    lignes, _ = deriver(echs, heures, TZ, WU_PWS)
    vent = [li for li in lignes if li.variable.startswith("wind_")]
    assert len(vent) == 3 * len(heures)
    assert all(li.qc_flags == () for li in vent)


def test_wu_pluie_remise_a_minuit_local_a_pas_de_5_min_30() -> None:
    minuit = datetime(2026, 11, 26, 5, tzinfo=UTC)  # 00:00 America/Toronto (HNE)
    pas = timedelta(minutes=5, seconds=30)
    echs, t, k = [], minuit - 90 * M, 0
    while t <= minuit + 90 * M:
        d = 50 if t < minuit else 0  # cumul de la veille, remis à zéro juste après 0 h locale
        echs.append(ech(t, k, dailyrainin=f"{d / 100:.2f}"))
        t, k = t + pas, k + 1
    heures = [minuit, minuit + HEURE_1]
    lignes, _ = deriver(echs, heures, TZ, WU_PWS)
    for h in heures:
        assert une(lignes, "precipitation_1h", h).qc_flags == ()
    # Avec l'écart de remise de la console (5 min), les deux heures seraient INCOMPLETE.
    lignes, _ = deriver(echs, heures, TZ)
    assert "INCOMPLETE" in une(lignes, "precipitation_1h", minuit).qc_flags


@pytest.mark.db
def test_normaliser_ignore_une_source_wu_sans_reponse_200(
    conn: Connection, config_dir: Path, tmp_path: Path
) -> None:
    seed(conn, load_referentiel(config_dir))
    debut = datetime(2026, 7, 1, 10, tzinfo=UTC)
    payloads = [("wu-pws/sta-test", debut, "wu-pws/sta-test/absent.json.gz", 401)]
    for i, e in enumerate(serie(debut, debut + 2 * HEURE_1, tempf=50)):
        corps = json.dumps({"query": "tempf=50", "body": "", "clock_synced": True}).encode()
        chemin = f"station/sta-test/{i}.json.gz"
        (tmp_path / chemin).parent.mkdir(parents=True, exist_ok=True)
        (tmp_path / chemin).write_bytes(gzip.compress(corps))
        payloads.append(("station:sta-test", e.recu, chemin, 200))
    for i, (src, recu, chemin, statut) in enumerate(payloads):
        conn.execute(
            insert(s.raw_payloads).values(
                sha256=f"{i:064x}",
                body_sha256="b" * 64,
                hash_version=1,
                source=src,
                fetched_at=recu,
                url="/",
                http_status=statut,
                body_bytes=1,
                blob_path=chemin,
            )
        )
    bilan = normaliser(conn, racine=tmp_path, maintenant=datetime(2026, 8, 1, tzinfo=UTC))
    assert bilan.observations > 0


@pytest.mark.db
def test_normaliser_prefere_la_source_wu(
    conn: Connection, config_dir: Path, tmp_path: Path
) -> None:
    seed(conn, load_referentiel(config_dir))
    debut = datetime(2026, 7, 1, 10, tzinfo=UTC)
    releves = [releve_wu(debut + k * 5 * M, precipTotal=0.0) for k in range(3 * 12 + 1)]
    lignes = [
        ("wu-pws/sta-test", debut + 3 * HEURE_1 + 10 * M, blob_wu(tmp_path, "jour", releves)),
        ("station:sta-test", debut, "station/sta-test/absent.json.gz"),
    ]
    for i, (src, recu, chemin) in enumerate(lignes):
        conn.execute(
            insert(s.raw_payloads).values(
                sha256=f"{i:064x}",
                body_sha256="b" * 64,
                hash_version=1,
                source=src,
                fetched_at=recu,
                url="/",
                http_status=200,
                body_bytes=1,
                blob_path=chemin,
            )
        )
    maintenant = datetime(2026, 8, 1, tzinfo=UTC)
    bilan = normaliser(conn, racine=tmp_path, maintenant=maintenant)
    temps = conn.execute(
        select(s.observations.c.valid_time, s.observations.c.value)
        .join(s.variables, s.variables.c.id == s.observations.c.variable_id)
        .where(s.variables.c.code == "temperature_2m")
        .order_by(s.observations.c.valid_time)
    ).all()
    # Dernier relevé 13:00 (capture 13:10) ; 13:00 non close (fin = 13:00 - 45 min).
    assert [t for t, _ in temps] == [debut, debut + HEURE_1, debut + 2 * HEURE_1]
    assert all(v == pytest.approx(10.0) for _, v in temps)
    assert bilan.observations > 0
    assert normaliser(conn, racine=tmp_path, maintenant=maintenant).observations == 0
