"""Scripts de sauvegarde (#66) : syntaxe, signal de sauvegarde manquante et garde-fous."""

import subprocess
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

BACKUP = Path(__file__).resolve().parents[1] / "deploy/backup"
SCRIPTS = ["backup.sh", "check-backup.sh", "restore-test.sh", "install.sh"]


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


def test_check_passes_on_recent_backup(tmp_path: Path) -> None:
    stamp(tmp_path, timedelta(hours=25))
    assert run_check(tmp_path).returncode == 0


@pytest.mark.parametrize("age", [timedelta(hours=27), timedelta(days=3)])
def test_check_flags_stale_backup(tmp_path: Path, age: timedelta) -> None:
    stamp(tmp_path, age)
    result = run_check(tmp_path)
    assert result.returncode == 1
    assert "SAUVEGARDE MANQUANTE" in result.stderr


@pytest.mark.parametrize("content", [None, "", "pas une date\n", "2026-11-11\n"])
def test_check_flags_missing_empty_or_garbled_stamp(tmp_path: Path, content: str | None) -> None:
    if content is not None:
        (tmp_path / "last-success").write_text(content)
    assert run_check(tmp_path).returncode == 1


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
