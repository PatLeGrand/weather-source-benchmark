"""Expéditeur Pi → VPS (#44) : marquage, backoff, coupure d'une heure, bout en bout."""

import json
import sqlite3
import threading
from collections.abc import Callable
from dataclasses import asdict, replace
from datetime import UTC, datetime, timedelta
from pathlib import Path

import httpx
import pytest
from conftest import TOKEN
from fastapi.testclient import TestClient
from sqlalchemy import Engine, func, select
from typer.testing import CliRunner

from wsb.cli import app
from wsb.schema import raw_payloads
from wsb.station.enregistrement import Enregistrement, enregistrer
from wsb.station.expediteur import BACKOFF_MAX, MAX_CORPS, Expediteur
from wsb.station.tampon import Tampon

URL = "https://vps.example/ingest/station"
T0 = datetime(2026, 11, 4, 12, tzinfo=UTC)


def mesure(i: int, station: str = "sta-test", quand: datetime = T0) -> Enregistrement:
    return enregistrer(
        station_id=station,
        method="GET",
        path="/weatherstation/updateweatherstation.php",
        query=f"ID=test&n={i}",
        body=b"",
        recu_le=quand + timedelta(seconds=i),
        clock_synced=True,
        monotonic_ns=i,
        boot_id="boot",
    )


@pytest.fixture
def tampon(tmp_path: Path) -> Tampon:
    return Tampon(tmp_path / "tampon.db")


def remplir(t: Tampon, n: int, depart: int = 0) -> list[Enregistrement]:
    ms = [mesure(i) for i in range(depart, depart + n)]
    for m in ms:
        t.inserer(m)
    return ms


def exp(t: Tampon, handler: Callable[[httpx.Request], httpx.Response], **kw: object) -> Expediteur:
    client = httpx.Client(transport=httpx.MockTransport(handler))
    return Expediteur(t, client, URL, TOKEN, "sta-test", horloge=lambda: T0, **kw)  # type: ignore[arg-type]


def ack_tout(request: httpx.Request) -> httpx.Response:
    ids = [r["id"] for r in json.loads(request.content)["records"]]
    return httpx.Response(200, json={"acked": ids, "quarantined": []})


def test_marque_apres_200(tampon: Tampon) -> None:
    remplir(tampon, 3)
    assert exp(tampon, ack_tout).envoyer_un_lot() is True
    assert tampon.en_attente() == 0


def test_en_tetes_et_corps(tampon: Tampon) -> None:
    ms = remplir(tampon, 1)
    vus: list[httpx.Request] = []

    def h(request: httpx.Request) -> httpx.Response:
        vus.append(request)
        return ack_tout(request)

    exp(tampon, h).envoyer_un_lot()
    (r,) = vus
    assert r.headers["authorization"] == f"Bearer {TOKEN}"
    assert r.headers["date"] == "Wed, 04 Nov 2026 12:00:00 GMT"
    corps = json.loads(r.content)
    assert corps["station_id"] == "sta-test"
    assert corps["hash_version"] == 1
    assert set(corps["records"][0]) == {
        "id", "received_at", "clock_synced", "monotonic_ns", "boot_id",
        "method", "path", "query", "body",
    }  # fmt: skip
    assert corps["records"][0]["id"] == ms[0].id
    assert corps["records"][0]["clock_synced"] is True


def test_acquittes_non_envoyes_ignores(tampon: Tampon) -> None:
    (a,) = remplir(tampon, 1)

    def h(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"acked": [a.id, "f" * 64]})

    assert exp(tampon, h).envoyer_un_lot() is True
    assert tampon.en_attente() == 0
    assert tampon.marquer_envoyes(["f" * 64], T0) == 0


def test_acquittement_partiel(tampon: Tampon) -> None:
    a, b = remplir(tampon, 2)

    def h(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"acked": [a.id]})

    assert exp(tampon, h).envoyer_un_lot() is False
    assert tampon.a_envoyer(10) == [b]


def _echec(reponse: httpx.Response | Exception) -> Callable[[httpx.Request], httpx.Response]:
    def h(request: httpx.Request) -> httpx.Response:
        if isinstance(reponse, Exception):
            raise reponse
        return reponse

    return h


@pytest.mark.parametrize(
    "reponse",
    [
        httpx.Response(401),
        httpx.Response(413),
        httpx.Response(500),
        httpx.Response(200, content=b"pas du json"),
        httpx.Response(200, json={"acked": "x"}),
        httpx.Response(200, json={"acked": [1]}),
        httpx.Response(200, json={}),
        httpx.Response(200, json={"acked": [], "quarantined": 1}),
        httpx.ConnectError("coupure"),
    ],
)
def test_echecs_ne_marquent_rien(tampon: Tampon, reponse: httpx.Response | Exception) -> None:
    remplir(tampon, 2)
    assert exp(tampon, _echec(reponse)).envoyer_un_lot() is False
    assert tampon.en_attente() == 2


def test_decoupe_au_dessus_de_1_mo(tampon: Tampon) -> None:
    gros = "x" * 4000
    for i in range(500):
        tampon.inserer(replace(mesure(i), body=gros, id=f"{i:064x}"))
    tailles: list[int] = []

    def h(request: httpx.Request) -> httpx.Response:
        tailles.append(len(request.content))
        return ack_tout(request)

    assert exp(tampon, h).envoyer_un_lot() is True
    assert tailles[0] <= MAX_CORPS
    assert 0 < tampon.en_attente() < 500


def test_http_refuse(tampon: Tampon) -> None:
    with pytest.raises(ValueError):
        Expediteur(tampon, httpx.Client(), "http://vps.example/ingest/station", TOKEN, "s")


def test_backoff_et_gigue(tampon: Tampon) -> None:
    remplir(tampon, 1)
    attentes: list[float] = []

    class Arret(threading.Event):
        def wait(self, timeout: float | None = None) -> bool:
            assert timeout is not None
            attentes.append(timeout)
            if len(attentes) == 12:
                self.set()
            return self.is_set()

    e = exp(tampon, _echec(httpx.Response(500)), aleatoire=lambda: 1.0)
    e.executer(Arret())
    assert attentes[:5] == [5, 10, 20, 40, 80]
    assert max(attentes) == BACKOFF_MAX
    e_min = exp(tampon, _echec(httpx.Response(500)), aleatoire=lambda: 0.0)
    assert e_min.delai_echec() == 2.5


def test_backoff_remis_a_zero(tampon: Tampon) -> None:
    remplir(tampon, 1)
    attentes: list[float] = []
    statuts = iter([500, 500, 200, 500])

    def h(request: httpx.Request) -> httpx.Response:
        return ack_tout(request) if next(statuts) == 200 else httpx.Response(500)

    class Arret(threading.Event):
        def wait(self, timeout: float | None = None) -> bool:
            assert timeout is not None
            attentes.append(timeout)
            if len(attentes) == 3:  # tampon vide après le succès : nouvelle mesure
                remplir(tampon, 1, depart=10)
            if len(attentes) == 4:
                self.set()
            return self.is_set()

    exp(tampon, h, aleatoire=lambda: 1.0).executer(Arret())
    assert attentes == [5, 10, 30, 5]


def test_coupure_d_une_heure(tampon: Tampon) -> None:
    now = [T0]
    fin_coupure = T0 + timedelta(hours=1)
    recus: set[str] = set()
    inseres = remplir(tampon, 5)
    en_attente_pendant_coupure: list[int] = []

    def h(request: httpx.Request) -> httpx.Response:
        if now[0] < fin_coupure:
            raise httpx.ConnectError("coupure")
        recus.update(r["id"] for r in json.loads(request.content)["records"])
        return ack_tout(request)

    class Arret(threading.Event):
        def wait(self, timeout: float | None = None) -> bool:
            assert timeout is not None
            now[0] += timedelta(seconds=timeout)
            if now[0] < fin_coupure:
                inseres.extend(remplir(tampon, 1, depart=100 + len(inseres)))
                en_attente_pendant_coupure.append(tampon.en_attente())
            elif tampon.en_attente() == 0:
                self.set()
            return self.is_set()

    client = httpx.Client(transport=httpx.MockTransport(h))
    e = Expediteur(tampon, client, URL, TOKEN, "sta-test", horloge=lambda: now[0])
    e.executer(Arret())
    assert en_attente_pendant_coupure == list(range(6, 6 + len(en_attente_pendant_coupure)))
    assert tampon.en_attente() == 0
    assert recus == {m.id for m in inseres}


@pytest.mark.db
def test_bout_en_bout(pg_client: tuple[TestClient, Engine, str], tmp_path: Path) -> None:
    c, engine, station = pg_client
    url = "https://testserver/ingest/station"
    ms = [mesure(i, station) for i in range(3)]
    ids = sorted(m.id for m in ms)

    def compte() -> int:
        with engine.connect() as conn:
            return conn.execute(
                select(func.count())
                .select_from(raw_payloads)
                .where(raw_payloads.c.source == f"station:{station}")
            ).scalar_one()

    t1 = Tampon(tmp_path / "t1.db")
    for m in ms:
        t1.inserer(m)
    assert Expediteur(t1, c, url, TOKEN, station).envoyer_un_lot() is True
    assert t1.en_attente() == 0
    assert compte() == 3

    records = []
    for m in ms:
        r = asdict(m)
        del r["station_id"], r["hash_version"]
        records.append(r)
    rejeu = c.post(
        url,
        json={"station_id": station, "hash_version": 1, "records": records},
        headers={"Authorization": f"Bearer {TOKEN}"},
    )
    assert sorted(rejeu.json()["already_known"]) == ids
    assert rejeu.json()["accepted"] == []

    t2 = Tampon(tmp_path / "t2.db")
    for m in ms:
        t2.inserer(m)
    assert Expediteur(t2, c, url, TOKEN, station).envoyer_un_lot() is True
    assert t2.en_attente() == 0
    assert compte() == 3


def test_backoff_sans_debordement(tampon: Tampon) -> None:
    e = exp(tampon, ack_tout, aleatoire=lambda: 1.0)
    e._echecs = 5000
    assert e.delai_echec() == BACKOFF_MAX


def test_purge_au_demarrage(tampon: Tampon, tmp_path: Path) -> None:
    vieille, recente, attente = remplir(tampon, 3)
    tampon.marquer_envoyes([vieille.id], T0 - timedelta(days=31))
    tampon.marquer_envoyes([recente.id], T0 - timedelta(days=29))
    arret = threading.Event()

    def h(request: httpx.Request) -> httpx.Response:
        arret.set()
        return httpx.Response(503)

    exp(tampon, h).executer(arret)
    with sqlite3.connect(tmp_path / "tampon.db") as cx:
        restantes = {r[0] for r in cx.execute("SELECT id FROM mesures")}
    assert restantes == {recente.id, attente.id}


def test_cli_sans_jeton(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("WSB_STATION_TOKEN", raising=False)
    resultat = CliRunner().invoke(
        app,
        ["station-sender", "--tampon", str(tmp_path / "t.db"), "--url", URL, "--station-id", "s"],
    )
    assert resultat.exit_code == 1
    assert not (tmp_path / "t.db").exists()


def test_heartbeat(tampon: Tampon) -> None:
    vus: list[httpx.Request] = []

    def h(request: httpx.Request) -> httpx.Response:
        vus.append(request)
        return httpx.Response(200)

    exp(tampon, h).heartbeat()
    assert json.loads(vus[0].content) == {
        "station_id": "sta-test",
        "hash_version": 1,
        "records": [],
    }
    assert vus[0].headers["authorization"] == f"Bearer {TOKEN}"
    assert vus[0].headers["date"] == "Wed, 04 Nov 2026 12:00:00 GMT"
    assert tampon.en_attente() == 0
