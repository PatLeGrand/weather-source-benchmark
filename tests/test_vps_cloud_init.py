"""Le correctif cloud-init doit rester limité au bootstrap fournisseur connu."""

import runpy
from pathlib import Path

import pytest
import yaml

MODULE = runpy.run_path(
    str(Path(__file__).resolve().parents[1] / "deploy/vps/configure-cloud-init.py")
)


def fixture_cloud(root: Path, bootcmd: list[str]) -> Path:
    cloud = root / "etc/cloud"
    (cloud / "cloud.cfg.d").mkdir(parents=True)
    (cloud / "cloud.cfg").write_text(
        yaml.safe_dump({"cloud_init_modules": ["seed_random", "bootcmd", "mounts", "ssh"]})
    )
    userdata = root / "var/lib/cloud/instance/user-data.txt"
    userdata.parent.mkdir(parents=True)
    userdata.write_text(yaml.safe_dump({"bootcmd": bootcmd}))
    return cloud


def test_known_bootcmd_preserves_other_modules_and_reruns(tmp_path: Path) -> None:
    cloud = fixture_cloud(tmp_path, MODULE["PROVIDER_BOOTCMD"])
    (cloud / "cloud.cfg.d/20-custom.cfg").write_text(
        yaml.safe_dump(
            {"cloud_init_modules": ["seed_random", "bootcmd", "mounts", "ssh", "custom"]}
        )
    )
    assert MODULE["configure"](tmp_path)
    target = cloud / "cloud.cfg.d" / MODULE["OVERRIDE"]
    assert yaml.safe_load(target.read_text())["cloud_init_modules"] == [
        "seed_random",
        "mounts",
        "ssh",
        "custom",
    ]
    original = target.read_bytes()
    assert MODULE["configure"](tmp_path)
    assert target.read_bytes() == original
    assert not (tmp_path / "root/wsb-infra-backups").exists()


def test_unknown_bootcmd_is_untouched(tmp_path: Path) -> None:
    cloud = fixture_cloud(tmp_path, ["echo unrelated"])
    assert not MODULE["configure"](tmp_path)
    assert not (cloud / "cloud.cfg.d" / MODULE["OVERRIDE"]).exists()


def test_user_module_override_requires_manual_intervention(tmp_path: Path) -> None:
    cloud = fixture_cloud(tmp_path, MODULE["PROVIDER_BOOTCMD"])
    userdata = tmp_path / "var/lib/cloud/instance/user-data.txt"
    data = yaml.safe_load(userdata.read_text())
    data["cloud_init_modules"] = ["bootcmd", "ssh"]
    userdata.write_text(yaml.safe_dump(data))
    with pytest.raises(RuntimeError, match="intervention manuelle"):
        MODULE["configure"](tmp_path)
    assert not (cloud / "cloud.cfg.d" / MODULE["OVERRIDE"]).exists()
