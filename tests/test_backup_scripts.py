"""Scripts de sauvegarde (#66) : syntaxe, signal de sauvegarde manquante et garde-fous."""

import shutil
import subprocess
import sys
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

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
    subprocess.run(["bash", "-n", str(BACKUP / script)], check=True)


def run_check(state: Path) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["bash", str(BACKUP / "check-backup.sh")],
        env={"PATH": "/usr/bin:/bin", "WSB_BACKUP_STATE_DIR": str(state)},
        capture_output=True,
        text=True,
    )


def stamp(state: Path, age: timedelta) -> None:
    when = datetime.now(UTC) - age
    (state / "last-success").write_text(when.strftime("%Y-%m-%dT%H:%M:%SZ\n"))


@bash_requis
def test_check_passes_on_recent_backup(tmp_path: Path) -> None:
    stamp(tmp_path, timedelta(hours=25))
    assert run_check(tmp_path).returncode == 0


@bash_requis
@pytest.mark.parametrize("age", [timedelta(hours=27), timedelta(days=3)])
def test_check_flags_stale_backup(tmp_path: Path, age: timedelta) -> None:
    stamp(tmp_path, age)
    result = run_check(tmp_path)
    assert result.returncode == 1
    assert "SAUVEGARDE MANQUANTE" in result.stderr


@bash_requis
@pytest.mark.parametrize("content", [None, "", "pas une date\n", "2026-11-11\n"])
def test_check_flags_missing_empty_or_garbled_stamp(tmp_path: Path, content: str | None) -> None:
    if content is not None:
        (tmp_path / "last-success").write_text(content)
    assert run_check(tmp_path).returncode == 1


@bash_requis
def test_check_flags_future_stamp(tmp_path: Path) -> None:
    stamp(tmp_path, -timedelta(hours=2))
    assert run_check(tmp_path).returncode == 1


def test_vps_never_hard_deletes_on_b2() -> None:
    for script in ("backup.sh", "restore-test.sh"):
        text = (BACKUP / script).read_text()
        assert 'rclone.args="serve restic --stdio"' in text
        assert "forget" not in text and "prune" not in text
    assert "HARD_DELETE=false" in (BACKUP / "backup.conf.example").read_text()


def test_raw_archive_read_only_for_backup_service() -> None:
    assert "ReadOnlyPaths=/srv/wsb/raw" in (BACKUP / "wsb-backup.service").read_text()
