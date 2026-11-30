"""Expéditeur Pi → VPS (#44) : envoie les lignes non acquittées par lots, rejoue jusqu'à
l'accusé, purge les lignes acquittées depuis plus de 30 jours."""

import json
import logging
import random
import threading
from collections.abc import Callable
from dataclasses import asdict
from datetime import UTC, datetime, timedelta
from email.utils import format_datetime
from itertools import takewhile

import httpx

from wsb.station.enregistrement import HASH_VERSION
from wsb.station.tampon import Tampon

journal = logging.getLogger(__name__)

TAILLE_LOT = 500
MAX_CORPS = 1_000_000
ATTENTE_VIDE = 30.0
BACKOFF_BASE = 5.0
BACKOFF_MAX = 900.0
PURGE_INTERVALLE = timedelta(hours=1)
RETENTION = timedelta(days=30)


class Expediteur:
    def __init__(
        self,
        tampon: Tampon,
        client: httpx.Client,
        url: str,
        jeton: str,
        station_id: str,
        *,
        horloge: Callable[[], datetime] = lambda: datetime.now(UTC),
        aleatoire: Callable[[], float] = random.random,
    ) -> None:
        if not url.startswith("https://"):
            raise ValueError("l'URL d'ingestion doit être en https://")
        self._tampon = tampon
        self._client = client
        self._url = url
        self._jeton = jeton
        self._station_id = station_id
        self._horloge = horloge
        self._aleatoire = aleatoire
        self._echecs = 0

    def _corps(self, lignes: list[dict[str, object]], version: object) -> bytes:
        while True:
            corps = json.dumps(
                {"station_id": self._station_id, "hash_version": version, "records": lignes},
                ensure_ascii=False,
                separators=(",", ":"),
            ).encode()
            if len(corps) <= MAX_CORPS or len(lignes) <= 1:
                return corps
            lignes = lignes[: len(lignes) // 2]

    def envoyer_un_lot(self) -> bool:
        """Vrai si tous les ids du lot envoyé sont acquittés (et marqués) ; faux sinon."""
        lignes = self._tampon.a_envoyer(TAILLE_LOT)
        if not lignes:
            return True
        version = lignes[0].hash_version
        lignes = list(takewhile(lambda e: e.hash_version == version, lignes))
        records: list[dict[str, object]] = []
        for e in lignes:
            r = asdict(e)
            del r["station_id"], r["hash_version"]
            records.append(r)
        corps = self._corps(records, version)
        envoyes = {str(r["id"]) for r in json.loads(corps)["records"]}
        try:
            reponse = self._client.post(
                self._url,
                content=corps,
                headers={
                    "Authorization": f"Bearer {self._jeton}",
                    "Content-Type": "application/json",
                    "Date": format_datetime(self._horloge(), usegmt=True),
                },
            )
        except httpx.HTTPError as e:
            journal.warning("envoi échoué : %s", type(e).__name__)
            return False
        if reponse.status_code != 200:
            journal.warning("envoi refusé : statut %s", reponse.status_code)
            return False
        try:
            donnees = reponse.json()
            acquittes = donnees["acked"]
            if not isinstance(acquittes, list) or not all(isinstance(i, str) for i in acquittes):
                raise ValueError
        except (ValueError, KeyError, TypeError):
            journal.warning("réponse illisible (statut 200)")
            return False
        quarantaine = donnees.get("quarantined")
        for q in quarantaine if isinstance(quarantaine, list) else []:
            if isinstance(q, dict):
                journal.warning("mesure en quarantaine : %s (%s)", q.get("id"), q.get("reason"))
        a_marquer = envoyes.intersection(acquittes)
        self._tampon.marquer_envoyes(a_marquer, self._horloge())
        return a_marquer == envoyes

    def heartbeat(self) -> None:
        try:
            reponse = self._client.post(
                self._url,
                content=self._corps([], HASH_VERSION),
                headers={
                    "Authorization": f"Bearer {self._jeton}",
                    "Content-Type": "application/json",
                    "Date": format_datetime(self._horloge(), usegmt=True),
                },
            )
            if reponse.status_code != 200:
                journal.warning("heartbeat refusé : statut %s", reponse.status_code)
        except httpx.HTTPError as e:
            journal.warning("heartbeat échoué : %s", type(e).__name__)

    def _purger(self) -> None:
        n = self._tampon.purger(self._horloge() - RETENTION)
        if n:
            journal.info("%d lignes acquittées purgées", n)

    def delai_echec(self) -> float:
        base = min(BACKOFF_BASE * 2 ** min(self._echecs, 16), BACKOFF_MAX)
        return float(base * (0.5 + self._aleatoire() / 2))

    def executer(self, arret: threading.Event) -> None:
        fin_heartbeat = threading.Event()

        def battre() -> None:
            while not fin_heartbeat.wait(300):
                self.heartbeat()

        thread = threading.Thread(target=battre, daemon=True)
        thread.start()
        try:
            self._executer(arret)
        finally:
            fin_heartbeat.set()
            thread.join()

    def _executer(self, arret: threading.Event) -> None:
        """Boucle jusqu'à `arret` ; les attentes passent par `arret.wait`."""
        prochaine_purge = self._horloge()
        while not arret.is_set():
            if self._horloge() >= prochaine_purge:
                self._purger()
                prochaine_purge = self._horloge() + PURGE_INTERVALLE
            if self._tampon.en_attente() == 0:
                arret.wait(ATTENTE_VIDE)
            elif self.envoyer_un_lot():
                self._echecs = 0
            else:
                arret.wait(self.delai_echec())
                self._echecs += 1
