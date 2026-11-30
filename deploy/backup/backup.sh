#!/usr/bin/env bash
# Sauvegarde nocturne (#66) : pg_dump + archive brute vers le dépôt restic chiffré sur B2. Root, SUR LE VPS.
# L'archive brute est seulement lue ; rien n'est effacé côté B2 (rétention depuis le poste admin).
set -euo pipefail

CONF="${WSB_BACKUP_CONF:-/etc/wsb/backup.conf}"
APP_DIR="${WSB_APP_DIR:-/opt/wsb}"
ENV_FILE=/etc/wsb/.env
STATE_DIR="${WSB_BACKUP_STATE_DIR:-/var/lib/wsb-backup}"

die() { echo "ERREUR : $*" >&2; exit 1; }
[ "$(id -u)" -eq 0 ] || die "à lancer en root."
[ -r "$CONF" ] || die "$CONF absent."
set -a
# shellcheck source=/dev/null
. "$CONF"
set +a
: "${RESTIC_REPOSITORY:?défini dans $CONF}" "${RESTIC_PASSWORD_FILE:?défini dans $CONF}"
RAW_DIR="${WSB_RAW_DIR:-/srv/wsb/raw}"
DUMP_DIR="${WSB_DUMP_DIR:-/var/backups/wsb}"
[ -d "$RAW_DIR" ] || die "archive brute introuvable : $RAW_DIR"

compose() { docker compose --env-file "$ENV_FILE" --project-directory "$APP_DIR" "$@"; }
# restic passe --b2-hard-delete à rclone par défaut ; sans lui, rclone masque (hide) au lieu de supprimer,
# ce que permet la clé du VPS (sans deleteFiles).
rst() { restic -o rclone.args="serve restic --stdio" "$@"; }

exec 9>/run/lock/wsb-backup.lock
flock -n 9 || die "sauvegarde déjà en cours."
umask 077
install -d -m 700 "$DUMP_DIR"
# Témoin lisible par le compte wsb : le job `alertes` (#67) contrôle sa fraîcheur.
install -d -m 755 "$STATE_DIR"
# shellcheck disable=SC2016 # variables développées dans le conteneur
compose exec -T db sh -c 'pg_dump -U "$POSTGRES_USER" -d "$POSTGRES_DB" -Fc -Z0' >"$DUMP_DIR/wsb.dump.tmp"
# shellcheck disable=SC2016
compose exec -T db sh -c 'pg_dumpall -U "$POSTGRES_USER" --globals-only' >"$DUMP_DIR/globals.sql.tmp"
[ -s "$DUMP_DIR/globals.sql.tmp" ] || die "rôles vides."
compose exec -T db pg_restore -l <"$DUMP_DIR/wsb.dump.tmp" >/dev/null || die "dump illisible."
mv -f "$DUMP_DIR/wsb.dump.tmp" "$DUMP_DIR/wsb.dump"
mv -f "$DUMP_DIR/globals.sql.tmp" "$DUMP_DIR/globals.sql"

rst backup --host wsb-vps --tag nightly "$DUMP_DIR" "$RAW_DIR"

date -u +%Y-%m-%dT%H:%M:%SZ >"$STATE_DIR/last-success.tmp"
chmod 644 "$STATE_DIR/last-success.tmp"
mv -f "$STATE_DIR/last-success.tmp" "$STATE_DIR/last-success"
echo "OK sauvegarde terminée $(cat "$STATE_DIR/last-success")"
