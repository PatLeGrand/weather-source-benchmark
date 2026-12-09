#!/usr/bin/env bash
# Installe la sauvegarde (#66). Idempotent. Root, SUR LE VPS, après provision.sh et la création de la configuration.
set -euo pipefail

HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
die() { echo "ERREUR : $*" >&2; exit 1; }
private() { [ "$(stat -c %a:%U "$1")" = "600:root" ] || die "$1 doit appartenir à root en 0600."; }

[ "$(id -u)" -eq 0 ] || die "à lancer en root (sudo)."
private /etc/wsb/backup.conf
private /etc/wsb/restic-password

apt-get update -q
apt-get install -y -q restic rclone
install -m 755 "$HERE/backup.sh" /usr/local/sbin/wsb-backup
install -m 755 "$HERE/check-backup.sh" /usr/local/sbin/wsb-backup-check
install -m 755 "$HERE/restore-test.sh" /usr/local/sbin/wsb-restore-test
install -m 644 -t /etc/systemd/system "$HERE/wsb-backup.service" "$HERE/wsb-backup.timer" \
  "$HERE/wsb-backup-check.service" "$HERE/wsb-backup-check.timer" \
  "$HERE/wsb-restore-test.service" "$HERE/wsb-restore-test.timer"
systemctl daemon-reload
systemctl enable --now wsb-backup.timer wsb-backup-check.timer wsb-restore-test.timer
echo "OK minuteries actives. Premier essai : sudo systemctl start wsb-backup ; journalctl -u wsb-backup"
echo "Puis lancer une fois sudo wsb-restore-test : sans témoin, wsb-backup-check alerte chaque jour."
