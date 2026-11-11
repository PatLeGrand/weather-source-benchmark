"""Réception locale WU : écriture durable avant accusé de réception."""

import logging
import socket
import sys
import threading
import time
from datetime import UTC, datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import httpx

from wsb.station.enregistrement import enregistrer
from wsb.station.horloge import SuiviHorloge
from wsb.station.tampon import Tampon

_LOG = logging.getLogger(__name__)
CHEMIN = "/weatherstation/updateweatherstation.php"
TAILLE_MAX = 64 * 1024
DELAI_SOCKET = 10.0
URL_WU = "https://weatherstation.wunderground.com" + CHEMIN
DELAI_RELAIS = 3.0


class _SansRequetesHttpx(logging.Filter):
    def filter(self, record: logging.LogRecord) -> bool:
        return record.levelno >= logging.WARNING


logging.getLogger("httpx").addFilter(_SansRequetesHttpx())
logging.getLogger("httpcore").setLevel(logging.WARNING)


class ServeurCollecte(ThreadingHTTPServer):
    """Threads démons, attendus à la fermeture avant de libérer SQLite."""

    daemon_threads = True

    def __init__(
        self, adresse: tuple[str, int], gestionnaire: type[BaseHTTPRequestHandler]
    ) -> None:
        self._receptions: list[threading.Thread] = []
        super().__init__(adresse, gestionnaire)

    def process_request(
        self, request: socket.socket | tuple[bytes, socket.socket], client_address: tuple[str, int]
    ) -> None:
        self._receptions = [t for t in self._receptions if t.is_alive()]
        thread = threading.Thread(
            target=self.process_request_thread,
            args=(request, client_address),
            daemon=self.daemon_threads,
        )
        self._receptions.append(thread)
        thread.start()

    def handle_error(
        self, request: socket.socket | tuple[bytes, socket.socket], client_address: tuple[str, int]
    ) -> None:
        """Ne laisse pas la stdlib journaliser une exception contenant un secret."""
        erreur = sys.exception()
        _LOG.error("%s", type(erreur).__name__)

    def server_close(self) -> None:
        super().server_close()
        for thread in self._receptions:
            thread.join(timeout=DELAI_SOCKET + 5)


def construire_serveur(
    hote: str,
    port: int,
    tampon: Tampon,
    station_id: str,
    suivi: SuiviHorloge,
    boot_id: str,
    relais_wu: bool = False,
) -> ThreadingHTTPServer:
    """Construit un serveur, y compris sur un port éphémère (0)."""

    place_relais = threading.BoundedSemaphore(1)

    def relayer(methode: str, query: str, corps: bytes, content_type: str) -> None:
        try:
            with (
                httpx.Client(timeout=DELAI_RELAIS, trust_env=False) as client,
                client.stream(
                    methode,
                    URL_WU + ("?" + query if query else ""),
                    content=corps,
                    headers={"Content-Type": content_type},
                ) as reponse,
            ):
                reponse.raise_for_status()
        except Exception as erreur:
            _LOG.warning("Relais WU : %s", type(erreur).__name__)
        finally:
            place_relais.release()

    def lancer_relais(methode: str, query: str, corps: bytes, content_type: str) -> None:
        if not place_relais.acquire(blocking=False):
            _LOG.warning("Relais WU : occupé")
            return
        try:
            threading.Thread(
                target=relayer, args=(methode, query, corps, content_type), daemon=True
            ).start()
        except Exception as erreur:
            place_relais.release()
            _LOG.warning("Relais WU : %s", type(erreur).__name__)

    class Gestionnaire(BaseHTTPRequestHandler):
        timeout = DELAI_SOCKET  # un client muet ne bloque pas un thread indéfiniment

        def _repondre(self, statut: int, contenu: bytes) -> None:
            self.send_response(statut)
            self.send_header("Content-Type", "text/html")
            self.send_header("Content-Length", str(len(contenu)))
            self.end_headers()
            self.wfile.write(contenu)
            self.wfile.flush()

        def _recevoir(self) -> None:
            recu_le = datetime.now(UTC)
            monotone = time.monotonic_ns()
            try:
                chemin, _, query = self.path.partition("?")
                if chemin != CHEMIN:
                    self._repondre(404, b"Not found\n")
                    return
                if "Transfer-Encoding" in self.headers:
                    # Corps chunked non lu : répondre success l'aurait perdu sans le dire.
                    self._repondre(411, b"Length required\n")
                    return
                longueur = int(self.headers.get("Content-Length", "0"))
                if longueur > TAILLE_MAX:
                    self._repondre(413, b"Payload too large\n")
                    return
                if longueur < 0:
                    raise ValueError("longueur negative")
                corps = self.rfile.read(longueur)
                if len(corps) != longueur:
                    raise ValueError("corps incomplet")
                e = enregistrer(
                    station_id=station_id,
                    method=self.command,
                    path=chemin,
                    query=query,
                    body=corps,
                    recu_le=recu_le,
                    clock_synced=suivi.synchronisee(),
                    monotonic_ns=monotone,
                    boot_id=boot_id,
                )
                nouvelle = tampon.inserer(e)
                _LOG.debug("%s %s", e.id, "nouvelle" if nouvelle else "doublon")
                self._repondre(200, b"success\n")
            except Exception as erreur:
                _LOG.error("%s", type(erreur).__name__)
                self._repondre(500, b"Internal server error\n")
                return
            if relais_wu:
                lancer_relais(
                    self.command,
                    query,
                    corps,
                    self.headers.get("Content-Type", "application/x-www-form-urlencoded"),
                )

        do_GET = do_POST = _recevoir

        def log_message(self, format: str, *args: object) -> None:
            """Désactive le journal HTTP qui inclurait la query brute."""

    return ServeurCollecte((hote, port), Gestionnaire)
