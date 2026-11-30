#!/usr/bin/env bash
# Signale une sauvegarde manquante (#66) : code retour 1 si la dernière réussite date de plus de 26 h.
set -euo pipefail

STATE_DIR="${WSB_BACKUP_STATE_DIR:-/var/lib/wsb-backup}"
MAX_AGE_H="${WSB_BACKUP_MAX_AGE_H:-26}"
stamp="$STATE_DIR/last-success"

missing() { echo "SAUVEGARDE MANQUANTE : $*" >&2; exit 1; }
[ -s "$stamp" ] || missing "aucune réussite enregistrée ($stamp)."
last="$(cat "$stamp")"
[[ "$last" =~ ^[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}Z$ ]] || missing "horodatage illisible : $last"
last_s="$(date -u -d "$last" +%s 2>/dev/null)" || missing "horodatage illisible : $last"
age_s=$(($(date -u +%s) - last_s))
[ "$age_s" -ge 0 ] || missing "horodatage dans le futur : $last"
[ "$age_s" -le $((MAX_AGE_H * 3600)) ] || missing "dernière réussite $last, il y a $((age_s / 3600)) h."
echo "OK dernière sauvegarde $last"
