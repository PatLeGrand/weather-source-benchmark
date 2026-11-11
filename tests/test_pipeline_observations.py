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
from wsb.pipeline.observations import STATION, Echantillon, Ligne, deriver, normaliser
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
