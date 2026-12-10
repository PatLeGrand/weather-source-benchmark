"""Dérive de l'horloge de la station vue par l'API WU (#212)."""

import gzip
import json
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from sqlalchemy import Connection, insert, select, text

from wsb import alertes
from wsb.pipeline import horloge, qc
from wsb.referentiel import load_referentiel
from wsb.schema import observations, qc_events, raw_payloads, stations, variables
from wsb.seed import seed

M = timedelta(minutes=1)
H = timedelta(hours=1)
URL_1DAY = "https://api.weather.com/v2/pws/observations/all/1day?stationId=X&apiKey=***"
URL_HISTORY = "https://api.weather.com/v2/pws/history/all?stationId=X&date=20261101&apiKey=***"


def _corps(*instants: datetime) -> bytes:
    return json.dumps(
        {"observations": [{"obsTimeUtc": f"{t:%Y-%m-%dT%H:%M:%SZ}"} for t in instants]}
    ).encode()


# --- Fonctions pures --------------------------------------------------------------------------


def test_dernier_releve() -> None:
    a, b = datetime(2026, 11, 1, 5, 55, tzinfo=UTC), datetime(2026, 11, 1, 6, 0, tzinfo=UTC)
    assert horloge.dernier_releve(_corps(b, a)) == b
    illisible = json.dumps({"observations": [{"obsTimeUtc": "2026-11-01 06:00"}, {}]}).encode()
    assert horloge.dernier_releve(illisible) is None
    assert horloge.dernier_releve(b"pas du json") is None
    assert horloge.dernier_releve(b'{"observations": null}') is None


@pytest.mark.parametrize(
    ("ecart", "attendu"),
    [
        (timedelta(minutes=3), None),  # à l'heure
        (-2 * M, None),  # borne basse incluse
        (7 * M, None),  # 5 min + 2 min, borne haute incluse
        (-2 * M - timedelta(seconds=1), "en avance"),
        (7 * M + timedelta(seconds=1), "en retard"),
    ],
)
def test_evaluer_bornes(ecart: timedelta, attendu: str | None) -> None:
    d = horloge.evaluer([ecart] * horloge.MIN_MESURES, 2 * M)
    assert (d.sens if d else None) == attendu


def test_evaluer_mediane_et_minimum_de_mesures() -> None:
    # Quelques réponses tardives (WU lent) ne suffisent pas : c'est la médiane qui compte.
    mesures = [3 * M] * 9 + [30 * M] * 4
    assert horloge.evaluer(mesures, 2 * M) is None
    assert horloge.evaluer([-10 * M] * (horloge.MIN_MESURES - 1), 2 * M) is None
    d = horloge.evaluer([-10 * M] * horloge.MIN_MESURES, 2 * M)
    assert d is not None and d.mediane == -10 * M and d.n == horloge.MIN_MESURES
    assert "écart médian -10.0 min" in horloge.decrire(
        d
    ) and "horloge en avance" in horloge.decrire(d)


def test_seuil_configurable(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv(horloge.SEUIL_ENV, raising=False)
    assert horloge.seuil() == timedelta(minutes=2)
    monkeypatch.setenv(horloge.SEUIL_ENV, "300")
    assert horloge.seuil() == timedelta(minutes=5)
    # Valeur invalide : journalisée, seuil par défaut ; les autres jobs ne tombent pas.
    for invalide in ("0", "-5", "abc", "inf", "nan", "1e9"):
        monkeypatch.setenv(horloge.SEUIL_ENV, invalide)
        assert horloge.seuil() == timedelta(minutes=2), invalide


def test_le_flag_est_informatif() -> None:
    assert qc.observation_valide({horloge.FLAG})


# --- En base ----------------------------------------------------------------------------------

_n = iter(range(10**6))


def _reponse(
    conn: Connection,
    racine: Path,
    recu: datetime,
    releves: list[datetime],
    *,
    url: str = URL_1DAY,
    statut: int = 200,
) -> None:
    i = next(_n)
    chemin = f"wu-pws/sta-test/horloge-{i}.json.gz"
    (racine / chemin).parent.mkdir(parents=True, exist_ok=True)
    (racine / chemin).write_bytes(gzip.compress(_corps(*releves)))
    conn.execute(
        insert(raw_payloads).values(
            sha256=f"{i + 777000:064x}",
            hash_version=1,
            source="wu-pws/sta-test",
            fetched_at=recu,
            url=url,
            http_status=statut,
            body_bytes=0,
            body_sha256="0" * 64,
            blob_path=chemin,
        )
    )


def _journee(conn: Connection, racine: Path, debut: datetime, decalage: timedelta) -> None:
    """Une lecture toutes les 30 min ; dernier relevé daté de `recu - decalage`."""
    for k in range(48):
        recu = debut + k * 30 * M + 10 * M
        _reponse(conn, racine, recu, [recu - decalage - 5 * M, recu - decalage])


@pytest.mark.db
def test_ecarts_une_reponse_par_heure_et_filtres(
    conn: Connection, config_dir: Path, tmp_path: Path
) -> None:
    seed(conn, load_referentiel(config_dir))
    # Jour du changement d'heure à Toronto : la mesure reste en heures UTC.
    debut = datetime(2026, 11, 1, 5, tzinfo=UTC)
    _reponse(conn, tmp_path, debut + 5 * M, [debut])  # écart 5 min, remplacée par la suivante
    _reponse(conn, tmp_path, debut + 40 * M, [debut + 37 * M])  # dernière de l'heure : 3 min
    _reponse(conn, tmp_path, debut + H + M, [debut + H])  # 1 min
    # history/all (rattrapage, vieux relevés), erreur HTTP et blob vide : ignorés.
    _reponse(conn, tmp_path, debut + H + 2 * M, [debut - 20 * H], url=URL_HISTORY)
    _reponse(conn, tmp_path, debut + 2 * H, [debut], statut=500)
    _reponse(conn, tmp_path, debut + 3 * H, [])
    # Blob gzip tronqué (EOFError) et blob absent : mesure manquante, pas d'exception.
    _reponse(conn, tmp_path, debut + 4 * H, [debut + 4 * H])
    _reponse(conn, tmp_path, debut + 5 * H, [debut + 5 * H])
    blobs = sorted(
        (tmp_path / "wu-pws/sta-test").iterdir(),
        key=lambda p: int(p.name.split("-")[1].split(".")[0]),
    )
    blobs[-2].write_bytes(blobs[-2].read_bytes()[:20])
    blobs[-1].unlink()
    # Session dans un fuseau décalé de 30 min : les heures restent des heures UTC.
    conn.execute(text("SET LOCAL TIME ZONE 'Asia/Kolkata'"))
    mesures = horloge.ecarts(conn, "sta-test", debut, debut + 6 * H, tmp_path)
    assert mesures == [3 * M, 1 * M]
    with pytest.raises(ValueError, match="UTC"):
        horloge.ecarts(conn, "sta-test", debut.replace(tzinfo=None), debut, tmp_path)


@pytest.mark.db
def test_flag_qc_et_alerte(
    conn: Connection, config_dir: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    seed(conn, load_referentiel(config_dir))
    monkeypatch.setenv("WSB_RAW_DIR", str(tmp_path))
    monkeypatch.delenv(horloge.SEUIL_ENV, raising=False)
    jour = datetime(2026, 11, 1, tzinfo=UTC)  # changement d'heure à Toronto
    _journee(conn, tmp_path, jour - timedelta(days=1), timedelta(0))  # veille : à l'heure
    _journee(conn, tmp_path, jour, -4 * M)  # relevés datés 4 min dans le futur
    maintenant = jour + timedelta(days=1, hours=1)

    evenements = qc.evenements_horloge(
        conn, "sta-test", ["temperature_2m", "pressure_msl"], maintenant, tmp_path
    )
    assert {(e.variable, e.window_start, e.window_end, e.flag) for e in evenements} == {
        (v, jour, jour + timedelta(days=1), "CLOCK_DRIFT")
        for v in ("temperature_2m", "pressure_msl")
    }
    assert evenements[0].details["mediane_s"] == -240.0
    assert evenements[0].observation_id is None

    # En base via le moteur QC : une variable observée → un CLOCK_DRIFT, idempotent.
    sid = conn.execute(select(stations.c.id).where(stations.c.code == "sta-test")).scalar_one()
    temperature = conn.execute(
        select(variables.c.id).where(variables.c.code == "temperature_2m")
    ).scalar_one()
    payload = conn.execute(select(raw_payloads.c.id)).scalars().first()
    conn.execute(
        insert(observations).values(
            station_id=sid,
            variable_id=temperature,
            valid_time=jour + 12 * H,
            value=10.0,
            qc_flags=[],
            payload_id=payload,
        )
    )
    horloges = select(qc_events.c.window_start).where(qc_events.c.flag == "CLOCK_DRIFT")
    qc.controler_station(conn, sid, "sta-test", maintenant, tmp_path)
    assert conn.execute(horloges).scalars().all() == [jour]
    qc.controler_station(conn, sid, "sta-test", maintenant, tmp_path)
    assert conn.execute(horloges).scalars().all() == [jour]

    # Alerte sur les 24 dernières heures, puis rétablie quand l'écart rentre dans la plage.
    cle = "horloge:sta-test"
    actives = alertes._horloges(conn, jour + timedelta(days=1))
    assert cle in actives and "horloge en avance" in actives[cle]
    assert cle not in alertes._horloges(conn, jour)  # fenêtre = la veille, à l'heure
    monkeypatch.setenv(horloge.SEUIL_ENV, "300")  # seuil 5 min : -4 min reste normal
    assert cle not in alertes._horloges(conn, jour + timedelta(days=1))
