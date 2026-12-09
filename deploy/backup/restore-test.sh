#!/usr/bin/env bash
# Test de restauration (#66, #213) depuis B2 seul. Root ; nécessite restic, rclone, docker et la configuration restic.
#   sudo wsb-restore-test [instantané]        (défaut : latest)
# Restaure dans un dossier temporaire et une base Postgres jetable ; ne touche ni la base ni l'archive vivantes
# (la base vivante ne reçoit que des SELECT en lecture seule, l'archive brute n'est lue que par sha256sum).
# Mensuel via wsb-restore-test.timer avec WSB_RESTORE_ALERT=1 : un échec envoie une alerte Discord.
set -euo pipefail

CONF="${WSB_BACKUP_CONF:-/etc/wsb/backup.conf}"
APP_DIR="${WSB_APP_DIR:-/opt/wsb}"
ENV_FILE=/etc/wsb/.env
SNAP="${1:-latest}"
CLI="${WSB_CLI:-/opt/wsb/app/.venv/bin/wsb}"
STATE_DIR="${WSB_BACKUP_STATE_DIR:-/var/lib/wsb-backup}"
AUTO="${WSB_RESTORE_ALERT:-0}"
TARGET=""
NAME="wsb-restore-test-$$"
MOTIF=""
STARTED=""

die() { MOTIF="$*"; echo "ERREUR : $*" >&2; exit 1; }
# La copie restaurée (dump en clair compris) est toujours effacée à la sortie. En mode automatique
# (WSB_RESTORE_ALERT=1), un échec envoie une alerte ; le code de sortie d'origine est conservé.
sortie() {
  local rc=$?
  trap - EXIT
  set +e
  [ -z "$STARTED" ] || docker rm -f -v "$NAME" >/dev/null 2>&1 || true
  [ -z "$TARGET" ] || rm -rf -- "$TARGET"
  if [ "$rc" -ne 0 ] && [ "$AUTO" = 1 ]; then
    "$CLI" restauration-alerte "${MOTIF:-échec inattendu, voir journalctl -u wsb-restore-test}" ||
      echo "AVERTISSEMENT : alerte non envoyée." >&2
  fi
  exit "$rc"
}
trap sortie EXIT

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
RESTORE_PARENT="${WSB_RESTORE_PARENT:-/var/tmp}"
# Nettoyage des résidus d'un arrêt brutal précédent (seulement wsb-restore-test-* et wsb-restore.*).
while IFS= read -r ancien; do
  [ -n "$ancien" ] && docker rm -f -v "$ancien" >/dev/null 2>&1 || true
done < <(docker ps -a --format '{{.Names}}' 2>/dev/null | grep '^wsb-restore-test-' || true)
find "$RESTORE_PARENT" -maxdepth 1 -mindepth 1 -type d -name 'wsb-restore.*' -exec rm -rf -- {} +
TARGET="$(mktemp -d "$RESTORE_PARENT/wsb-restore.XXXXXX")"
rst() { restic -o rclone.args="serve restic --stdio" "$@"; }
start=$(date -u +%s)

rst snapshots --compact --host wsb-vps --tag nightly --latest 1
rst snapshots --json --host wsb-vps --tag nightly "$SNAP" >"$TARGET/instantane.json"
# Âge vérifié pour `latest` seulement : un instantané choisi à la main peut être ancien.
age_max=30
[ "$SNAP" = latest ] || age_max=1000000
"$CLI" restauration-instantane --age-max-h "$age_max" "$TARGET/instantane.json" \
  >"$TARGET/instantane-verif.txt" 2>&1 || {
  cat "$TARGET/instantane-verif.txt" >&2
  die "instantané non conforme : $(head -n1 "$TARGET/instantane-verif.txt")"
}
cat "$TARGET/instantane-verif.txt"
echo "Espace libre pour la restauration :"; df -h "$TARGET"
rst restore "$SNAP" --host wsb-vps --tag nightly --target "$TARGET"
dump="$TARGET$DUMP_DIR"
raw="$TARGET$RAW_DIR"
[ -s "$dump/wsb.dump" ] && [ -s "$dump/globals.sql" ] && [ -d "$raw" ] || die "instantané incomplet."

STARTED=1
docker run -d --name "$NAME" -e POSTGRES_PASSWORD="$(openssl rand -hex 16)" \
  -v "$dump:/restore:ro" "$IMAGE" >/dev/null
for _ in $(seq 120); do docker exec "$NAME" pg_isready -q -h 127.0.0.1 -U postgres && break; sleep 1; done
docker exec "$NAME" pg_isready -q -h 127.0.0.1 -U postgres || die "Postgres temporaire indisponible."
# Rôles déjà présents (postgres) : erreurs attendues et sans effet.
docker exec "$NAME" psql -q -U postgres -f /restore/globals.sql >/dev/null
docker exec "$NAME" pg_restore -U postgres --create --exit-on-error -d postgres /restore/wsb.dump
db="$(docker exec "$NAME" pg_restore -l /restore/wsb.dump | sed -n 's/^;[[:space:]]*dbname: //p')"

COUNTS="SELECT table_schema || '.' || table_name, (xpath('/row/c/text()', query_to_xml(format('SELECT count(*) AS c FROM %I.%I', table_schema, table_name), false, true, '')))[1]::text FROM information_schema.tables WHERE table_type = 'BASE TABLE' AND table_schema NOT IN ('pg_catalog', 'information_schema') ORDER BY 1"
REVISION="SELECT version_num FROM alembic_version"
docker exec "$NAME" psql -U postgres -d "$db" -AtF ' ' -c "$COUNTS" >"$TARGET/lignes-restaurees.txt"
docker exec "$NAME" psql -U postgres -d "$db" -At -c "$REVISION" >"$TARGET/revision-restauree.txt" ||
  die "révision Alembic illisible dans la base restaurée."
echo "--- lignes restaurées"; cat "$TARGET/lignes-restaurees.txt"

(cd "$raw" && find . -type f -print0 | sort -z | xargs -0 -r sha256sum) >"$TARGET/manifeste-brut.sha256"
nfiles=$(wc -l <"$TARGET/manifeste-brut.sha256")
nlive=""
if [ -d "$RAW_DIR" ]; then
  nlive=$(find "$RAW_DIR" -type f -exec printf '.\n' {} + | wc -l)
  if [ "$nfiles" -eq 0 ] && [ "$nlive" -gt 0 ]; then
    die "archive brute restaurée vide."
  fi
  if [ "$nfiles" -gt 0 ]; then
    (cd "$RAW_DIR" && sha256sum --quiet -c "$TARGET/manifeste-brut.sha256") || die "archive brute restaurée ≠ archive vivante."
    echo "OK archive brute identique à l'archive vivante ($nfiles/$nlive fichiers)"
  fi
fi

# Base vivante : SELECT seulement, transaction en lecture seule.
vivante_ok=0
if [ -r "$ENV_FILE" ]; then
  # shellcheck disable=SC2016
  if docker compose --env-file "$ENV_FILE" --project-directory "$APP_DIR" exec -T \
    -e PGOPTIONS='-c default_transaction_read_only=on' db \
    sh -c 'psql -U "$POSTGRES_USER" -d "$POSTGRES_DB" -AtF " " -c "$0"' "$COUNTS" \
    >"$TARGET/lignes-vivantes.txt" &&
    docker compose --env-file "$ENV_FILE" --project-directory "$APP_DIR" exec -T \
      -e PGOPTIONS='-c default_transaction_read_only=on' db \
      sh -c 'psql -U "$POSTGRES_USER" -d "$POSTGRES_DB" -At -c "$0"' "$REVISION" \
      >"$TARGET/revision-vivante.txt"; then
    vivante_ok=1
  fi
fi
if [ "$vivante_ok" -eq 1 ]; then
  echo "--- écarts avec la base vivante (attendus seulement si l'ingestion a écrit depuis l'instantané)"
  diff "$TARGET/lignes-restaurees.txt" "$TARGET/lignes-vivantes.txt" || true
  extra_brut=()
  if [ -n "$nlive" ]; then
    extra_brut=(--fichiers-restaures "$nfiles" --fichiers-vivants "$nlive")
  fi
  "$CLI" restauration-verifier \
    --restaurees "$TARGET/lignes-restaurees.txt" --vivantes "$TARGET/lignes-vivantes.txt" \
    --revision-restauree "$(tr -d '[:space:]' <"$TARGET/revision-restauree.txt")" \
    --revision-vivante "$(tr -d '[:space:]' <"$TARGET/revision-vivante.txt")" \
    ${extra_brut[@]+"${extra_brut[@]}"} \
    >"$TARGET/verification.txt" 2>&1 || {
    cat "$TARGET/verification.txt" >&2
    die "base restaurée non conforme : $(head -n1 "$TARGET/verification.txt")"
  }
  cat "$TARGET/verification.txt"
elif [ "$AUTO" = 1 ]; then
  die "comptage de la base vivante impossible."
else
  echo "AVERTISSEMENT : comptage de la base vivante impossible : ni lignes ni nombre de fichiers bruts comparés." >&2
fi

resultat="$(date -u +%Y-%m-%dT%H:%M:%SZ) RÉSULTAT instantané=$SNAP durée=$((($(date -u +%s) - start) / 60))min"
resultat="$resultat tables=$(wc -l <"$TARGET/lignes-restaurees.txt") fichiers_bruts=$nfiles"
resultat="$resultat manifeste=$(sha256sum <"$TARGET/manifeste-brut.sha256" | cut -c1-16)"
echo "$resultat"
# Témoin du dernier test réussi, écrit de façon atomique : seulement si la base vivante a été
# comparée et si l'instantané est le dernier.
if [ "$vivante_ok" -eq 1 ] && [ "$SNAP" = latest ]; then
  mkdir -p "$STATE_DIR"
  printf '%s\n' "$resultat" >"$STATE_DIR/last-restore-test.tmp"
  mv -f "$STATE_DIR/last-restore-test.tmp" "$STATE_DIR/last-restore-test"
else
  echo "Aucune trace last-restore-test écrite (comparaison vivante absente ou instantané ≠ latest)."
fi
