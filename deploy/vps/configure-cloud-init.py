#!/usr/bin/env python3
"""Retire seulement le bootcmd fournisseur identifié qui réactive SSH root."""

from datetime import UTC, datetime
from pathlib import Path

import yaml

PROVIDER_BOOTCMD = [
    "sed 's/#PermitRootLogin .*/PermitRootLogin yes/' -i /etc/ssh/sshd_config",
    "grep PermitRootLogin /etc/ssh/sshd_config || echo PermitRootLogin yes >> /etc/ssh/sshd_config",
    "pkill -HUP sshd",
]
OVERRIDE = "99-wsb-no-provider-bootcmd.cfg"


def configure(root: Path) -> bool:
    """Préserve les autres modules et laisse tout autre user-data intact."""
    userdata = root / "var/lib/cloud/instance/user-data.txt"
    if not userdata.is_file():
        return False
    try:
        user = yaml.safe_load(userdata.read_text())
    except yaml.YAMLError:
        return False
    if not isinstance(user, dict) or user.get("bootcmd") != PROVIDER_BOOTCMD:
        return False
    if "cloud_init_modules" in user:
        raise RuntimeError("user-data définit ses modules : intervention manuelle requise")
    cloud = root / "etc/cloud"
    config = yaml.safe_load((cloud / "cloud.cfg").read_text())
    modules = config["cloud_init_modules"]
    target = cloud / "cloud.cfg.d" / OVERRIDE
    for path in sorted(target.parent.glob("*.cfg")):
        if path == target:
            continue
        override = yaml.safe_load(path.read_text())
        if isinstance(override, dict) and "cloud_init_modules" in override:
            if path.name > OVERRIDE:
                raise RuntimeError(
                    "surcharge des modules après WSB : intervention manuelle requise"
                )
            modules = override["cloud_init_modules"]
    if not isinstance(modules, list):
        raise RuntimeError("liste des modules cloud-init invalide")
    remaining = [m for m in modules if m != "bootcmd"]
    # Les modules avec paramètres sont laissés à une intervention manuelle.
    if any(isinstance(m, list) and m and m[0] == "bootcmd" for m in modules):
        raise RuntimeError("bootcmd paramétré : intervention manuelle requise")
    content = (
        "# Provider bootcmd enables root SSH and signals sshd before it exists.\n"
        "# Preserve every other initialization module; do not replay first-boot setup.\n"
        + yaml.safe_dump({"cloud_init_modules": remaining}, sort_keys=False)
    )
    if target.exists() and target.read_text() == content:
        return True
    if target.exists():
        stamp = datetime.now(UTC).strftime("%Y%m%dT%H%M%S%fZ")
        backup = root / "root/wsb-infra-backups" / stamp
        backup.mkdir(parents=True, mode=0o700)
        (backup / target.name).write_bytes(target.read_bytes())
    target.write_text(content)
    target.chmod(0o644)
    return True


if __name__ == "__main__":
    if configure(Path("/")):
        print("cloud-init : bootcmd fournisseur désactivé, autres modules préservés")
    else:
        print("cloud-init : aucun bootcmd fournisseur connu, configuration conservée")
