#!/usr/bin/env bash
# Vérifie l'état du VPS après provision.sh (lecture seule). À lancer en root SUR LE VPS. Code retour ≠ 0 si un contrôle échoue.
set -uo pipefail

APP_DIR="${WSB_APP_DIR:-/opt/wsb}"
ENV_FILE=/etc/wsb/.env
compose() { docker compose --env-file "$ENV_FILE" --project-directory "$APP_DIR" "$@"; }
fail=0
check() { # check "description" commande...
  local desc="$1"; shift
  if "$@" >/dev/null 2>&1; then echo "OK    $desc"; else echo "ÉCHEC $desc"; fail=1; fi
}
sshd_has() { sshd -T 2>/dev/null | grep -qix "$1"; }
ufw_has() { ufw status | grep -Eq "^$1/tcp +ALLOW"; }
ufw_only_web_ssh() { ! ufw status | grep ' ALLOW ' | grep -Eqv '^(22|80|443)(/tcp)?( |$)'; }
pg_local_only() { ss -ltnH 'sport = :5432' | awk '{print $4}' | grep -Eqx '127\.0\.0\.1:5432' && ! ss -ltnH 'sport = :5432' | awk '{print $4}' | grep -Eqvx '(127\.0\.0\.1|\[::1\]):5432'; }
pg_version() { compose exec -T db sh -c 'psql -U "$POSTGRES_USER" -d "$POSTGRES_DB" -Atc "show server_version"' | grep -q '^16\.'; }
pg_utc() { compose exec -T db sh -c 'psql -U "$POSTGRES_USER" -d "$POSTGRES_DB" -Atc "show timezone"' | grep -qx UTC; }
env_private() { [ "$(stat -c %a:%U:%G "$ENV_FILE")" = "600:root:root" ]; }

[ "$(id -u)" -eq 0 ] || { echo "à lancer en root (sudo)." >&2; exit 2; }

check "fuseau système UTC" test "$(timedatectl show -p Timezone --value)" = UTC
check "horloge synchronisée (NTP)" test "$(timedatectl show -p NTPSynchronized --value)" = yes
check "systemd-timesyncd actif" systemctl is-active systemd-timesyncd
check "sshd : root refusé" sshd_has "permitrootlogin no"
check "sshd : mot de passe refusé" sshd_has "passwordauthentication no"
check "sshd : clavier interactif refusé" sshd_has "kbdinteractiveauthentication no"
check "sshd : clé acceptée" sshd_has "pubkeyauthentication yes"
check "fail2ban actif" systemctl is-active fail2ban
check "fail2ban : jail sshd" fail2ban-client status sshd
check "ufw actif" sh -c 'ufw status | grep -q "Status: active"'
for p in 22 80 443; do check "ufw : $p/tcp ouvert" ufw_has "$p"; done
check "ufw : seulement 22, 80, 443" ufw_only_web_ssh
check "Docker Compose installé" docker compose version
check "$ENV_FILE root:root en 0600" env_private
pg_healthy() { compose ps --format '{{.Health}}' db | grep -qx healthy; }
check "Postgres 16 démarré (healthy)" pg_healthy
check "Postgres version 16" pg_version
check "Postgres en UTC" pg_utc
check "Postgres écoute 127.0.0.1 seulement" pg_local_only
check "volume pgdata présent" docker volume inspect wsb_pgdata

exit "$fail"
