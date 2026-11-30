"""Rejeu HTTP réel des captures anonymisées vers le tampon SQLite."""

import logging
import re
import socket
import sqlite3
import threading
import time
from collections.abc import Iterator
from dataclasses import dataclass
from http.client import HTTPConnection, HTTPResponse
from http.server import ThreadingHTTPServer
from pathlib import Path

import pytest
from typer.testing import CliRunner

from wsb.cli import app
from wsb.station.enregistrement import Enregistrement, MasquageError
from wsb.station.horloge import SuiviHorloge
from wsb.station.serveur import CHEMIN, TAILLE_MAX, construire_serveur
from wsb.station.tampon import Tampon

FIXTURE = Path(__file__).parent / "fixtures/station/capture-wu.txt"
CIBLES = [
    ligne.split(" ", 4)[4]
    for ligne in FIXTURE.read_text().splitlines()
    if not ligne.startswith("#")
]


@dataclass
class Collecteur:
    """Ressources d'un serveur éphémère."""

    serveur: ThreadingHTTPServer
    tampon: Tampon
    chemin: Path

    def envoyer(
        self,
        cible: str = CIBLES[0],
        methode: str = "GET",
        corps: bytes | None = None,
        entetes: dict[str, str] | None = None,
    ) -> tuple[int, bytes, dict[str, str]]:
        cx = HTTPConnection("127.0.0.1", self.serveur.server_port, timeout=2)
        try:
            cx.request(methode, cible, body=corps, headers=entetes or {})
            reponse = cx.getresponse()
            return reponse.status, reponse.read(), dict(reponse.getheaders())
        finally:
            cx.close()

    def lignes(self) -> list[tuple[str, str, str, int, str, int]]:
        with sqlite3.connect(self.chemin) as cx:
            return cx.execute(
                "SELECT query, body, received_at, monotonic_ns, boot_id, clock_synced FROM mesures"
            ).fetchall()


@pytest.fixture
def collecteur(tmp_path: Path, request: pytest.FixtureRequest) -> Iterator[Collecteur]:
    chemin = tmp_path / "tampon.db"
    tampon = Tampon(chemin)
    try:
        with construire_serveur(
            "127.0.0.1",
            0,
            tampon,
            "maison",
            SuiviHorloge(),
            "boot-test",
            relais_wu=getattr(request, "param", False),
        ) as serveur:
            thread = threading.Thread(target=lambda: serveur.serve_forever(poll_interval=0.01))
            thread.start()
            try:
                yield Collecteur(serveur, tampon, chemin)
            finally:
                serveur.shutdown()
                thread.join()
    finally:
        tampon.fermer()


def test_rejeu_et_secret_absent(collecteur: Collecteur, caplog: pytest.LogCaptureFixture) -> None:
    caplog.set_level(logging.DEBUG)
    assert len(CIBLES) == 6
    for cible in CIBLES:
        statut, corps, entetes = collecteur.envoyer(cible)
        assert (statut, corps) == (200, b"success\n")
        assert entetes["Content-Type"] == "text/html"
        assert int(entetes["Content-Length"]) == len(corps)
    assert collecteur.tampon.en_attente() == 2
    lignes = collecteur.lignes()
    assert {ligne[0] for ligne in lignes} == {
        cible.partition("?")[2].replace("PASSWORD=fixture-secret", "PASSWORD=***")
        for cible in CIBLES
    }
    assert all(ligne[2].endswith("Z") and ligne[3] > 0 for ligne in lignes)
    assert all(ligne[4:] == ("boot-test", 0) for ligne in lignes)
    for fichier in collecteur.chemin.parent.glob("tampon.db*"):
        assert b"fixture-secret" not in fichier.read_bytes()
    assert "fixture-secret" not in caplog.text
    assert sum("nouvelle" in r.message for r in caplog.records) == 2
    assert sum("doublon" in r.message for r in caplog.records) == 4


@pytest.mark.parametrize("cible", ["/autre?PASSWORD=fixture-secret", CHEMIN + "/", CHEMIN + "%3F"])
def test_autre_chemin(collecteur: Collecteur, cible: str) -> None:
    assert collecteur.envoyer(cible)[0] == 404
    assert collecteur.tampon.en_attente() == 0


def test_post_et_query_brute(collecteur: Collecteur) -> None:
    query = "ID=TEST01&PASS%57ORD=fixture-secret&x=%2a+%20&x=%2A&vide=&dateutc=fixe?z"
    statut, corps, _ = collecteur.envoyer(
        CHEMIN + "?" + query, "POST", b"PASSKEY=fixture-secret&tempf=71.9"
    )
    assert (statut, corps) == (200, b"success\n")
    ligne = collecteur.lignes()[0]
    assert ligne[0] == query.replace("fixture-secret", "***")
    assert ligne[1] == "PASSKEY=***&tempf=71.9"


def test_corps_trop_gros(collecteur: Collecteur) -> None:
    assert (
        collecteur.envoyer(methode="POST", entetes={"Content-Length": str(TAILLE_MAX + 1)})[0]
        == 413
    )
    assert collecteur.tampon.en_attente() == 0


def test_limite_corps_acceptee(collecteur: Collecteur) -> None:
    assert collecteur.envoyer(methode="POST", corps=b"x" * TAILLE_MAX)[0] == 200
    assert len(collecteur.lignes()[0][1]) == TAILLE_MAX


@pytest.mark.parametrize("collecteur", [False, True], indirect=True)
@pytest.mark.parametrize("erreur", [OSError("fixture-secret"), MasquageError("fixture-secret")])
def test_echec_sans_success_ni_secret(
    collecteur: Collecteur,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
    erreur: Exception,
) -> None:
    def echouer(_: Enregistrement) -> bool:
        raise erreur

    if isinstance(erreur, MasquageError):

        def masquage_defaillant(**_: object) -> Enregistrement:
            raise erreur

        monkeypatch.setattr("wsb.station.serveur.enregistrer", masquage_defaillant)
    else:
        monkeypatch.setattr(collecteur.tampon, "inserer", echouer)
    statut, corps, _ = collecteur.envoyer()
    assert statut == 500
    assert b"success" not in corps
    assert collecteur.tampon.en_attente() == 0
    assert "fixture-secret" not in caplog.text
    assert caplog.records[-1].levelno == logging.ERROR
    assert caplog.records[-1].message == type(erreur).__name__


def test_dateutc_now(collecteur: Collecteur) -> None:
    for _ in range(3):
        assert collecteur.envoyer(CHEMIN + "?dateutc=now")[0] == 200
    assert collecteur.tampon.en_attente() == 3


def test_latence_locale_indicative(collecteur: Collecteur) -> None:
    """Seuil indicatif (meilleure de 3, contre les à-coups de la CI) ; la mesure sur le Pi
    reste nécessaire."""
    durees = []
    for cible in CIBLES[:3]:
        debut = time.perf_counter()
        assert collecteur.envoyer(cible)[0] == 200
        durees.append(time.perf_counter() - debut)
    assert min(durees) < 0.1


def test_chunked_refuse_sans_ecrire(collecteur: Collecteur) -> None:
    # En-têtes seuls, sur un socket brut : le serveur répond sans attendre le corps. Avec
    # http.client, le corps part dans une 2e écriture qui peut croiser la fermeture (EPIPE).
    with socket.create_connection(("127.0.0.1", collecteur.serveur.server_port), timeout=2) as s:
        s.sendall(
            f"POST {CIBLES[0]} HTTP/1.1\r\nHost: x\r\nTransfer-Encoding: chunked\r\n\r\n".encode()
        )
        reponse = HTTPResponse(s)
        reponse.begin()
        assert reponse.status == 411
    assert collecteur.tampon.en_attente() == 0


def test_envois_simultanes_une_ligne(collecteur: Collecteur) -> None:
    """Les 3 envois d'une mesure arrivant en même temps donnent une seule ligne."""
    statuts: list[int] = []
    threads = [
        threading.Thread(target=lambda: statuts.append(collecteur.envoyer()[0])) for _ in range(3)
    ]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert statuts == [200, 200, 200]
    assert collecteur.tampon.en_attente() == 1


def test_cli_aide() -> None:
    resultat = CliRunner().invoke(app, ["station-collector", "--help"])
    assert resultat.exit_code == 0
    # Rich colore l'aide sur GitHub Actions (GITHUB_ACTIONS + TERM) : les codes ANSI coupent
    # les noms d'options.
    aide = re.sub(r"\x1b\[[0-9;]*m", "", resultat.output)
    for option in ["--tampon", "--station-id", "--hote", "--port", "--synchronous", "--relais-wu"]:
        assert option in aide


@pytest.mark.parametrize("collecteur", [True], indirect=True)
@pytest.mark.parametrize("methode", ["GET", "POST"])
def test_relais_apres_flush(
    collecteur: Collecteur,
    methode: str,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    from http.server import BaseHTTPRequestHandler

    import httpx

    caplog.set_level(logging.DEBUG)
    termine = threading.Event()
    flush = threading.Event()
    original = BaseHTTPRequestHandler.end_headers
    appels: list[httpx.Request] = []

    def entetes(self: BaseHTTPRequestHandler) -> None:
        original(self)
        original_flush = self.wfile.flush

        def vider() -> None:
            original_flush()
            flush.set()

        self.wfile.flush = vider  # type: ignore[method-assign]

    def transport(req: httpx.Request) -> httpx.Response:
        assert flush.is_set()
        assert collecteur.tampon.en_attente() == 1
        appels.append(req)
        termine.set()
        return httpx.Response(200)

    client = httpx.Client
    monkeypatch.setattr(BaseHTTPRequestHandler, "end_headers", entetes)
    monkeypatch.setattr(
        "wsb.station.serveur.httpx.Client",
        lambda **kw: client(transport=httpx.MockTransport(transport), **kw),
    )
    cible = CHEMIN + "?ID=TEST&PASSWORD=fixture-secret&x=%2a+%20"
    assert collecteur.envoyer(cible, methode, b"tempf=71.9")[0] == 200
    assert termine.wait(2)
    assert len(appels) == 1
    assert appels[0].method == methode
    assert appels[0].url.host == "weatherstation.wunderground.com"
    assert appels[0].url.query == cible.partition("?")[2].encode()
    assert appels[0].content == b"tempf=71.9"
    collecteur.serveur.server_close()
    assert "fixture-secret" not in caplog.text


def test_relais_desactive(collecteur: Collecteur, monkeypatch: pytest.MonkeyPatch) -> None:
    def interdit(**_: object) -> None:
        pytest.fail("relais actif par défaut")

    monkeypatch.setattr("wsb.station.serveur.httpx.Client", interdit)
    assert collecteur.envoyer()[0] == 200


@pytest.mark.parametrize("collecteur", [True], indirect=True)
def test_relais_lent_et_echec(
    collecteur: Collecteur, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    import httpx

    entre = threading.Event()
    liberer = threading.Event()
    fini = threading.Event()
    appels = []
    client = httpx.Client

    def transport(req: httpx.Request) -> httpx.Response:
        appels.append(req)
        assert req.extensions["timeout"] == dict.fromkeys(["connect", "read", "write", "pool"], 3.0)
        entre.set()
        liberer.wait()
        fini.set()
        raise httpx.ReadTimeout("fixture-secret")

    monkeypatch.setattr(
        "wsb.station.serveur.httpx.Client",
        lambda **kw: client(transport=httpx.MockTransport(transport), **kw),
    )
    try:
        assert collecteur.envoyer()[0] == 200
        assert entre.wait(2)
        assert collecteur.envoyer(CIBLES[-1])[0] == 200
        # Le gestionnaire tente le relais après l'envoi du 200.
        collecteur.serveur.shutdown()
        collecteur.serveur.server_close()
        assert len(appels) == 1
        assert "occupé" in caplog.text
    finally:
        liberer.set()
    assert fini.wait(2)
    for _ in range(100):
        if "ReadTimeout" in caplog.text:
            break
        time.sleep(0.01)
    assert "ReadTimeout" in caplog.text
    assert "fixture-secret" not in caplog.text
