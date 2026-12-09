"""Scripts de sauvegarde (#66) : syntaxe, signal de sauvegarde manquante et garde-fous."""

import os
import re
import shutil
import subprocess
import sys
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

# Chemin résolu : sous Windows, "bash" seul peut désigner le bash WSL de System32 (bloquant).
BASH = shutil.which("bash") or "bash"
BACKUP = Path(__file__).resolve().parents[1] / "deploy/backup"
SCRIPTS = ["backup.sh", "check-backup.sh", "restore-test.sh", "install.sh"]


def _bash_lit_les_scripts() -> bool:
    """`bash` lit-il `deploy/backup` ? Faux avec le bash de WSL sous Windows (chemin Windows).

    Sans ce contrôle, un script introuvable renvoie aussi le code 1 et ferait passer à tort
    les tests qui attendent un échec.
    """
    if shutil.which("bash") is None:
        return False
    try:
        r = subprocess.run(
            ["bash", "-c", 'test -r "$1"', "_", str(BACKUP / "check-backup.sh")],
            capture_output=True,
            timeout=30,
        )
    except (OSError, subprocess.TimeoutExpired):
        return False
    return r.returncode == 0


# Saut réservé à Windows : ailleurs (Linux, CI), un bash absent doit faire échouer les tests
# plutôt que de perdre leur couverture en silence.
bash_requis = pytest.mark.skipif(
    sys.platform == "win32" and not _bash_lit_les_scripts(),
    reason="bash ne lit pas deploy/backup (ex. bash de WSL sous Windows)",
)


@bash_requis
@pytest.mark.parametrize("script", SCRIPTS)
def test_bash_syntax(script: str) -> None:
    subprocess.run([BASH, "-n", str(BACKUP / script)], check=True)


def run_check(state: Path) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [BASH, str(BACKUP / "check-backup.sh")],
        env={"PATH": "/usr/bin:/bin", "WSB_BACKUP_STATE_DIR": str(state)},
        capture_output=True,
        text=True,
    )


def stamp(state: Path, age: timedelta) -> None:
    when = datetime.now(UTC) - age
    (state / "last-success").write_text(when.strftime("%Y-%m-%dT%H:%M:%SZ\n"))


def restore_stamp(state: Path, age: timedelta) -> None:
    when = datetime.now(UTC) - age
    ligne = (
        f"{when.strftime('%Y-%m-%dT%H:%M:%SZ')} RÉSULTAT instantané=latest durée=1min"
        " tables=12 fichiers_bruts=10 manifeste=0123456789abcdef\n"
    )
    (state / "last-restore-test").write_text(ligne)


@bash_requis
def test_check_passes_on_recent_backup(tmp_path: Path) -> None:
    stamp(tmp_path, timedelta(hours=25))
    restore_stamp(tmp_path, timedelta(days=34))
    assert run_check(tmp_path).returncode == 0


@bash_requis
@pytest.mark.parametrize("age", [timedelta(hours=27), timedelta(days=3)])
def test_check_flags_stale_backup(tmp_path: Path, age: timedelta) -> None:
    stamp(tmp_path, age)
    restore_stamp(tmp_path, timedelta(days=1))
    result = run_check(tmp_path)
    assert result.returncode == 1
    assert "SAUVEGARDE MANQUANTE" in result.stderr


@bash_requis
@pytest.mark.parametrize(
    ("content", "attendu"),
    [
        (None, "aucune réussite enregistrée"),
        ("", "aucune réussite enregistrée"),
        ("pas une date\n", "horodatage illisible"),
        ("2026-11-11\n", "horodatage illisible"),
    ],
)
def test_check_flags_missing_empty_or_garbled_stamp(
    tmp_path: Path, content: str | None, attendu: str
) -> None:
    if content is not None:
        (tmp_path / "last-success").write_text(content)
    result = run_check(tmp_path)
    assert result.returncode == 1
    assert "SAUVEGARDE MANQUANTE" in result.stderr
    assert attendu in result.stderr


@bash_requis
def test_check_flags_future_stamp(tmp_path: Path) -> None:
    stamp(tmp_path, -timedelta(hours=2))
    result = run_check(tmp_path)
    assert result.returncode == 1
    assert "SAUVEGARDE MANQUANTE" in result.stderr
    assert "horodatage dans le futur" in result.stderr


@bash_requis
@pytest.mark.parametrize("age", [timedelta(days=36), timedelta(days=60)])
def test_check_flags_stale_restore_test(tmp_path: Path, age: timedelta) -> None:
    stamp(tmp_path, timedelta(hours=1))
    restore_stamp(tmp_path, age)
    result = run_check(tmp_path)
    assert result.returncode == 1
    assert "TEST DE RESTAURATION MANQUANT" in result.stderr
    assert "dernière réussite" in result.stderr


@bash_requis
@pytest.mark.parametrize(
    ("content", "attendu"),
    [
        (None, "aucune réussite enregistrée"),
        ("", "aucune réussite enregistrée"),
        ("   \n", "horodatage illisible"),
        ("pas une date RÉSULTAT\n", "horodatage illisible"),
        ("2026-11-11 RÉSULTAT\n", "horodatage illisible"),
    ],
)
def test_check_flags_missing_empty_or_garbled_restore_stamp(
    tmp_path: Path, content: str | None, attendu: str
) -> None:
    stamp(tmp_path, timedelta(hours=1))
    if content is not None:
        (tmp_path / "last-restore-test").write_text(content)
    result = run_check(tmp_path)
    assert result.returncode == 1
    assert "TEST DE RESTAURATION MANQUANT" in result.stderr
    assert attendu in result.stderr


@bash_requis
def test_check_flags_future_restore_stamp(tmp_path: Path) -> None:
    stamp(tmp_path, timedelta(hours=1))
    restore_stamp(tmp_path, -timedelta(hours=2))
    result = run_check(tmp_path)
    assert result.returncode == 1
    assert "TEST DE RESTAURATION MANQUANT" in result.stderr
    assert "horodatage dans le futur" in result.stderr


def test_vps_never_hard_deletes_on_b2() -> None:
    for script in ("backup.sh", "restore-test.sh"):
        text = (BACKUP / script).read_text()
        assert 'rclone.args="serve restic --stdio"' in text
        assert "forget" not in text and "prune" not in text
    assert "HARD_DELETE=false" in (BACKUP / "backup.conf.example").read_text()


def run_restore_test(tmp_path: Path, auto: bool) -> tuple[subprocess.CompletedProcess[str], Path]:
    journal = tmp_path / "appels.txt"
    faux = tmp_path / "wsb"
    faux.write_text(f'#!/usr/bin/env bash\necho "$@" >> "{journal.as_posix()}"\n')
    faux.chmod(0o755)
    env = {k: v for k, v in os.environ.items() if k != "WSB_RESTORE_ALERT"}
    env["WSB_CLI"] = faux.as_posix()
    if auto:
        env["WSB_RESTORE_ALERT"] = "1"
    result = subprocess.run(
        [BASH, str(BACKUP / "restore-test.sh")], env=env, capture_output=True, text=True
    )
    return result, journal


@pytest.mark.skipif(
    hasattr(os, "geteuid") and os.geteuid() == 0, reason="le test exige un non-root"
)
@bash_requis
def test_restore_test_alerts_on_failure_in_auto_mode(tmp_path: Path) -> None:
    result, journal = run_restore_test(tmp_path, auto=True)
    assert result.returncode == 1
    assert journal.read_text().startswith("restauration-alerte")
    assert "root" in journal.read_text()


@pytest.mark.skipif(
    hasattr(os, "geteuid") and os.geteuid() == 0, reason="le test exige un non-root"
)
@bash_requis
def test_restore_test_silent_in_manual_mode(tmp_path: Path) -> None:
    result, journal = run_restore_test(tmp_path, auto=False)
    assert result.returncode == 1
    assert not journal.exists()


def test_restore_test_timer_monthly_and_persistent() -> None:
    text = (BACKUP / "wsb-restore-test.timer").read_text()
    assert "OnCalendar=*-*-01 " in text and "UTC" in text
    assert "Persistent=true" in text


def test_restore_test_service_and_install() -> None:
    service = (BACKUP / "wsb-restore-test.service").read_text()
    assert "ReadOnlyPaths=/srv/wsb/raw" in service
    assert "Environment=WSB_RESTORE_ALERT=1" in service
    install = (BACKUP / "install.sh").read_text()
    assert "wsb-restore-test.service" in install
    assert "enable --now" in install and "wsb-restore-test.timer" in install.split("enable")[1]


def test_restore_test_never_writes_to_live_database() -> None:
    text = (BACKUP / "restore-test.sh").read_text()
    appels = re.findall(r"docker compose .*?\bdb\b", text, flags=re.S)
    assert len(appels) == 2
    assert all("default_transaction_read_only=on" in a for a in appels)
    assert "dropdb" not in text and "DROP DATABASE" not in text


def test_raw_archive_read_only_for_backup_service() -> None:
    assert "ReadOnlyPaths=/srv/wsb/raw" in (BACKUP / "wsb-backup.service").read_text()
