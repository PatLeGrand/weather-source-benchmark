"""État de l'horloge du Pi, consultable sans bloquer la collecte."""

import re
import subprocess
import threading
from collections.abc import Sequence
from pathlib import Path


def lire_boot_id() -> str:
    """Lit l'identifiant du démarrage Linux, si disponible."""
    try:
        return Path("/proc/sys/kernel/random/boot_id").read_text().strip()
    except OSError:
        return "inconnu"


def analyser_chrony(sortie: str) -> bool:
    """Exige un état normal et un écart strictement inférieur à une seconde."""
    etats = re.findall(r"^Leap status\s*:\s*(.*?)\s*$", sortie, re.MULTILINE)
    temps = re.findall(r"^System time\s*:\s*(.*?)\s*$", sortie, re.MULTILINE)
    if etats != ["Normal"] or len(temps) != 1:
        return False
    valeur = re.fullmatch(r"([+-]?\d+(?:\.\d+)?) seconds (?:fast|slow) of NTP time", temps[0])
    return valeur is not None and abs(float(valeur[1])) < 1


class SuiviHorloge(threading.Thread):
    """Vérifie chrony en arrière-plan ; le cache est faux avant la première réussite."""

    def __init__(
        self, commande: Sequence[str] = ("chronyc", "tracking"), intervalle: float = 60
    ) -> None:
        super().__init__(daemon=True, name="suivi-horloge")
        self._commande = list(commande)
        self._intervalle = intervalle
        self._arret = threading.Event()
        self._synchro = threading.Event()

    def synchronisee(self) -> bool:
        """Lit seulement le cache, sans commande ni attente réseau."""
        return self._synchro.is_set()

    def run(self) -> None:
        while not self._arret.is_set():
            try:
                resultat = subprocess.run(
                    self._commande, capture_output=True, text=True, timeout=5, check=True
                )
                synchro = analyser_chrony(resultat.stdout)
            except (OSError, subprocess.SubprocessError, UnicodeError):
                synchro = False
            if synchro:
                self._synchro.set()
            else:
                self._synchro.clear()
            self._arret.wait(self._intervalle)

    def fermer(self) -> None:
        """Arrête le suivi et attend la fin de la commande éventuelle (au plus 5 s)."""
        self._arret.set()
        if self.ident is not None:
            self.join()
