#!/usr/bin/env bash
# Signale une sauvegarde manquante (#66) ou un test de restauration absent/obsolète (#234) :
# code retour 1 si la dernière sauvegarde date de plus de 26 h ou si le dernier test de
# restauration est absent ou date de plus de 35 j.
set -euo pipefail

STATE_DIR="${WSB_BACKUP_STATE_DIR:-/var/lib/wsb-backup}"
MAX_AGE_H="${WSB_BACKUP_MAX_AGE_H:-26}"
RESTORE_MAX_AGE_J="${WSB_RESTORE_MAX_AGE_J:-35}"
stamp="$STATE_DIR/last-success"
restore_stamp="$STATE_DIR/last-restore-test"

missing() { echo "SAUVEGARDE MANQUANTE : $*" >&2; exit 1; }
restore_missing() { echo "TEST DE RESTAURATION MANQUANT : $*" >&2; exit 1; }

[ -s "$stamp" ] || missing "aucune réussite enregistrée ($stamp)."
last="$(cat "$stamp")"
[[ "$last" =~ ^[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}Z$ ]] || missing "horodatage illisible : $last"
last_s="$(date -u -d "$last" +%s 2>/dev/null)" || missing "horodatage illisible : $last"
age_s=$(($(date -u +%s) - last_s))
[ "$age_s" -ge 0 ] || missing "horodatage dans le futur : $last"
[ "$age_s" -le $((MAX_AGE_H * 3600)) ] || missing "dernière réussite $last, il y a $((age_s / 3600)) h."

[ -s "$restore_stamp" ] || restore_missing "aucune réussite enregistrée ($restore_stamp)."
read -r rlast _ <"$restore_stamp" || rlast=""
[[ "$rlast" =~ ^[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}Z$ ]] || restore_missing "horodatage illisible : $rlast"
rlast_s="$(date -u -d "$rlast" +%s 2>/dev/null)" || restore_missing "horodatage illisible : $rlast"
rage_s=$(($(date -u +%s) - rlast_s))
[ "$rage_s" -ge 0 ] || restore_missing "horodatage dans le futur : $rlast"
[ "$rage_s" -le $((RESTORE_MAX_AGE_J * 86400)) ] || restore_missing "dernière réussite $rlast, il y a $((rage_s / 86400)) j."

echo "OK dernière sauvegarde $last ; dernier test de restauration $rlast"
