#!/usr/bin/env bash
# Test de restauration (#66) depuis B2 seul. Root ; nécessite restic, rclone, docker et la configuration restic.
#   sudo wsb-restore-test [instantané]        (défaut : latest)
# Restaure dans un dossier temporaire et une base Postgres jetable ; ne touche ni la base ni l'archive vivantes.
set -euo pipefail

CONF="${WSB_BACKUP_CONF:-/etc/wsb/backup.conf}"
APP_DIR="${WSB_APP_DIR:-/opt/wsb}"
ENV_FILE=/etc/wsb/.env
SNAP="${1:-latest}"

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
IMAGE="${WSB_PG_IMAGE:-postgres:16.15-bookworm}"
TARGET="$(mktemp -d "${WSB_RESTORE_PARENT:-/var/tmp}/wsb-restore.XXXXXX")"
NAME="wsb-restore-test-$$"
rst() { restic -o rclone.args="serve restic --stdio" "$@"; }
# La copie restaurée (dump en clair compris) est toujours effacée à la sortie.
trap 'docker rm -f -v "$NAME" >/dev/null 2>&1 || true; rm -rf -- "$TARGET"' EXIT
start=$(date -u +%s)

rst snapshots --compact --host wsb-vps --tag nightly --latest 1
echo "Espace libre pour la restauration :"; df -h "$TARGET"
rst restore "$SNAP" --host wsb-vps --tag nightly --target "$TARGET"
dump="$TARGET$DUMP_DIR"
raw="$TARGET$RAW_DIR"
[ -s "$dump/wsb.dump" ] && [ -s "$dump/globals.sql" ] && [ -d "$raw" ] || die "instantané incomplet."

docker run -d --name "$NAME" -e POSTGRES_PASSWORD="$(openssl rand -hex 16)" \
  -v "$dump:/restore:ro" "$IMAGE" >/dev/null
for _ in $(seq 120); do docker exec "$NAME" pg_isready -q -h 127.0.0.1 -U postgres && break; sleep 1; done
docker exec "$NAME" pg_isready -q -h 127.0.0.1 -U postgres || die "Postgres temporaire indisponible."
# Rôles déjà présents (postgres) : erreurs attendues et sans effet.
docker exec "$NAME" psql -q -U postgres -f /restore/globals.sql >/dev/null
docker exec "$NAME" pg_restore -U postgres --create --exit-on-error -d postgres /restore/wsb.dump
db="$(docker exec "$NAME" pg_restore -l /restore/wsb.dump | sed -n 's/^;[[:space:]]*dbname: //p')"

COUNTS="SELECT table_schema || '.' || table_name, (xpath('/row/c/text()', query_to_xml(format('SELECT count(*) AS c FROM %I.%I', table_schema, table_name), false, true, '')))[1]::text FROM information_schema.tables WHERE table_type = 'BASE TABLE' AND table_schema NOT IN ('pg_catalog', 'information_schema') ORDER BY 1"
docker exec "$NAME" psql -U postgres -d "$db" -AtF ' ' -c "$COUNTS" >"$TARGET/lignes-restaurees.txt"
echo "--- lignes restaurées"; cat "$TARGET/lignes-restaurees.txt"
if [ -r "$ENV_FILE" ]; then
  # shellcheck disable=SC2016
  if docker compose --env-file "$ENV_FILE" --project-directory "$APP_DIR" exec -T db \
    sh -c 'psql -U "$POSTGRES_USER" -d "$POSTGRES_DB" -AtF " " -c "$0"' "$COUNTS" >"$TARGET/lignes-vivantes.txt"; then
    echo "--- écarts avec la base vivante (attendus seulement si l'ingestion a écrit depuis l'instantané)"
    diff "$TARGET/lignes-restaurees.txt" "$TARGET/lignes-vivantes.txt" && echo "aucun"
  else
    echo "AVERTISSEMENT : comptage de la base vivante impossible, comparaison non faite." >&2
  fi
fi

(cd "$raw" && find . -type f -print0 | sort -z | xargs -0 -r sha256sum) >"$TARGET/manifeste-brut.sha256"
nfiles=$(wc -l <"$TARGET/manifeste-brut.sha256")
if [ -d "$RAW_DIR" ] && [ "$nfiles" -gt 0 ]; then
  (cd "$RAW_DIR" && sha256sum --quiet -c "$TARGET/manifeste-brut.sha256") || die "archive brute restaurée ≠ archive vivante."
  echo "OK archive brute identique à l'archive vivante ($nfiles fichiers)"
fi

echo "RÉSULTAT $(date -u +%Y-%m-%dT%H:%MZ) instantané=$SNAP durée=$((($(date -u +%s) - start) / 60))min" \
  "tables=$(wc -l <"$TARGET/lignes-restaurees.txt") fichiers_bruts=$nfiles" \
  "manifeste=$(sha256sum <"$TARGET/manifeste-brut.sha256" | cut -c1-16)"
