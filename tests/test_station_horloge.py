"""État chrony et suivi hors du chemin des réponses HTTP."""

import subprocess
import sys
import threading
from pathlib import Path

import pytest

from wsb.station.horloge import SuiviHorloge, analyser_chrony, lire_boot_id

TRACKING = """Reference ID    : C0000201 (ntp.example)
Stratum         : 3
Ref time (UTC)  : Wed Nov 04 15:00:00 2026
System time     : 0.000012345 seconds slow of NTP time
Last offset     : -0.000001234 seconds
RMS offset      : 0.000023456 seconds
Frequency       : 5.123 ppm fast
Residual freq   : +0.001 ppm
Skew            : 0.012 ppm
Root delay      : 0.012345678 seconds
Root dispersion : 0.000234567 seconds
Update interval : 64.0 seconds
Leap status     : Normal
"""


@pytest.mark.parametrize(
    ("sortie", "attendu"),
    [
        (TRACKING, True),
        (TRACKING.replace("slow", "fast"), True),
        (TRACKING.replace("0.000012345", "2.000000000"), False),
        (TRACKING.replace("0.000012345", "1.000000000"), False),
        (TRACKING.replace("Normal", "Not synchronised"), False),
        (TRACKING.replace("0.000012345", "nan"), False),
        (TRACKING.replace("seconds slow", "second slow"), False),
        (TRACKING + "Leap status : Normal\n", False),
        ("", False),
    ],
)
def test_analyser_chrony(sortie: str, attendu: bool) -> None:
    assert analyser_chrony(sortie) is attendu


def test_suivi_commande_factice(tmp_path: Path) -> None:
    sortie = tmp_path / "tracking.txt"
    sortie.write_text(TRACKING)
    suivi = SuiviHorloge(
        [
            sys.executable,
            "-c",
            "import pathlib,sys; print(pathlib.Path(sys.argv[1]).read_text())",
            str(sortie),
        ],
        intervalle=0.01,
    )
    assert suivi.daemon
    assert not suivi.synchronisee()
    suivi.start()
    try:
        limite = threading.Event()
        for _ in range(200):
            if suivi.synchronisee():
                break
            limite.wait(0.01)
        assert suivi.synchronisee()
        sortie.write_text("")
        for _ in range(200):
            if not suivi.synchronisee():
                break
            limite.wait(0.01)
        assert not suivi.synchronisee()
    finally:
        suivi.fermer()
    assert not suivi.is_alive()


@pytest.mark.parametrize("erreur", [FileNotFoundError(), subprocess.TimeoutExpired("chronyc", 5)])
def test_erreur_commande(monkeypatch: pytest.MonkeyPatch, erreur: Exception) -> None:
    appelee = threading.Event()
    appels: list[tuple[list[str], dict[str, object]]] = []

    def lancer(commande: list[str], **options: object) -> subprocess.CompletedProcess[str]:
        appels.append((commande, options))
        appelee.set()
        raise erreur

    monkeypatch.setattr("wsb.station.horloge.subprocess.run", lancer)
    suivi = SuiviHorloge(["chronyc-factice", "tracking"])
    suivi.start()
    try:
        assert appelee.wait(1)
        assert not suivi.synchronisee()
    finally:
        suivi.fermer()
    assert appels == [
        (
            ["chronyc-factice", "tracking"],
            {"capture_output": True, "text": True, "timeout": 5, "check": True},
        )
    ]


def test_boot_id(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(Path, "read_text", lambda _: "  boot-test\n")
    assert lire_boot_id() == "boot-test"

    def illisible(_: Path) -> str:
        raise OSError("indisponible")

    monkeypatch.setattr(Path, "read_text", illisible)
    assert lire_boot_id() == "inconnu"
