#!/usr/bin/env bash
# Provisionne un VPS Debian/Ubuntu vierge pour le projet (#64). Idempotent. À lancer en root SUR LE VPS.
#
#   sudo WSB_ADMIN_USER=wsb WSB_SSH_KEYS_FILE=./cles.pub ./provision.sh
#
# WSB_SSH_KEYS_FILE : clés publiques SSH autorisées, une par ligne (PatLeGrand, devzr24).
# Aucun secret n'est lu ni écrit dans le dépôt : le mot de passe Postgres est généré sur le VPS.
set -euo pipefail

ADMIN_USER="${WSB_ADMIN_USER:-wsb}"
KEYS_FILE="${WSB_SSH_KEYS_FILE:-}"
APP_DIR="${WSB_APP_DIR:-/opt/wsb}"
HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"

log() { echo "+ $*"; }
die() { echo "ERREUR : $*" >&2; exit 1; }

[ "$(id -u)" -eq 0 ] || die "à lancer en root (sudo)."
[ -n "$KEYS_FILE" ] && [ -r "$KEYS_FILE" ] || die "WSB_SSH_KEYS_FILE doit désigner un fichier de clés publiques."
[ "$ADMIN_USER" != "root" ] || die "WSB_ADMIN_USER ne peut pas être root."
. /etc/os-release
case "${ID:-}" in debian | ubuntu) ;; *) die "Debian ou Ubuntu requis (trouvé : ${ID:-?})." ;; esac

# Valider les clés AVANT de toucher à SSH : on ne coupe pas le mot de passe sans clé exploitable.
nkeys=0
while IFS= read -r line || [ -n "$line" ]; do
  case "$line" in '' | '#'*) continue ;; esac
  printf '%s\n' "$line" | ssh-keygen -l -f - >/dev/null 2>&1 || die "clé publique invalide : ${line:0:40}…"
  nkeys=$((nkeys + 1))
done <"$KEYS_FILE"
[ "$nkeys" -gt 0 ] || die "aucune clé publique dans $KEYS_FILE."

export DEBIAN_FRONTEND=noninteractive
log "paquets de base"
apt-get update -q
apt-get install -y -q ufw fail2ban python3-systemd chrony openssh-server ca-certificates curl openssl

log "heure : UTC + NTP (chrony)"
timedatectl set-timezone UTC
systemctl enable --now chrony
chronyc waitsync 6 0.1 >/dev/null 2>&1 || echo "NTP pas encore synchronisé (relancer check.sh dans une minute)"

log "utilisateur $ADMIN_USER (non-root, sudo) et clés SSH"
id "$ADMIN_USER" >/dev/null 2>&1 || adduser --disabled-password --gecos "" "$ADMIN_USER"
usermod -aG sudo "$ADMIN_USER"
home="$(getent passwd "$ADMIN_USER" | cut -d: -f6)"
install -d -m 700 -o "$ADMIN_USER" -g "$ADMIN_USER" "$home/.ssh"
# Réécrit la liste : le fichier fourni fait foi.
install -m 600 -o "$ADMIN_USER" -g "$ADMIN_USER" "$KEYS_FILE" "$home/.ssh/authorized_keys"
# Pas de mot de passe sudo (compte sans mot de passe, accès par clé seulement).
echo "$ADMIN_USER ALL=(ALL) NOPASSWD:ALL" >/etc/sudoers.d/90-wsb-admin
chmod 440 /etc/sudoers.d/90-wsb-admin
visudo -cf /etc/sudoers.d/90-wsb-admin >/dev/null || { rm -f /etc/sudoers.d/90-wsb-admin; die "sudoers invalide."; }

log "sshd : clé seulement, pas de root"
install -d /etc/ssh/sshd_config.d
# Préfixe 00- : sshd garde la première valeur lue, donc ce fichier prime sur 50-cloud-init.conf.
cat >/etc/ssh/sshd_config.d/00-wsb.conf <<'EOF'
PermitRootLogin no
PasswordAuthentication no
KbdInteractiveAuthentication no
PubkeyAuthentication yes
EOF
sshd -t || { rm -f /etc/ssh/sshd_config.d/00-wsb.conf; die "configuration sshd invalide, retirée."; }
# try-reload : sans effet si le service est inactif (socket-activation Ubuntu 24.04), la config est alors lue à la connexion.
systemctl try-reload-or-restart ssh 2>/dev/null || systemctl try-reload-or-restart sshd 2>/dev/null || true

log "fail2ban (sshd)"
cat >/etc/fail2ban/jail.d/wsb.local <<'EOF'
[sshd]
enabled = true
backend = systemd
maxretry = 5
findtime = 10m
bantime = 1h
EOF
systemctl enable fail2ban
systemctl restart fail2ban

log "pare-feu ufw : 22, 80, 443"
ufw default deny incoming
ufw default allow outgoing
for port in 22 80 443; do ufw allow "$port/tcp"; done
ufw --force enable

log "Docker + Compose (dépôt officiel)"
if ! docker compose version >/dev/null 2>&1; then
  install -m 0755 -d /etc/apt/keyrings
  curl -fsSL "https://download.docker.com/linux/$ID/gpg" -o /etc/apt/keyrings/docker.asc
  chmod a+r /etc/apt/keyrings/docker.asc
  echo "deb [arch=$(dpkg --print-architecture) signed-by=/etc/apt/keyrings/docker.asc] https://download.docker.com/linux/$ID ${UBUNTU_CODENAME:-$VERSION_CODENAME} stable" \
    >/etc/apt/sources.list.d/docker.list
  apt-get update -q
  apt-get install -y -q docker-ce docker-ce-cli containerd.io docker-compose-plugin
fi
systemctl enable --now docker
usermod -aG docker "$ADMIN_USER"

log "répertoires et Postgres 16 dans $APP_DIR"
install -d -m 755 -o "$ADMIN_USER" -g "$ADMIN_USER" "$APP_DIR"
install -d -m 750 -o "$ADMIN_USER" -g "$ADMIN_USER" /srv/wsb /srv/wsb/raw
install -d -m 750 -o "$ADMIN_USER" -g "$ADMIN_USER" /etc/wsb
install -m 644 -o "$ADMIN_USER" -g "$ADMIN_USER" "$HERE/compose.yaml" "$APP_DIR/compose.yaml"
if [ ! -f "$APP_DIR/.env" ]; then
  # Mot de passe généré ici : n'existe que sur le VPS (à ranger aussi dans le gestionnaire de mots de passe).
  (umask 077 && printf 'POSTGRES_USER=wsb\nPOSTGRES_DB=wsb\nPOSTGRES_PASSWORD=%s\n' "$(openssl rand -hex 24)" >"$APP_DIR/.env")
  log "$APP_DIR/.env créé"
fi
chown "$ADMIN_USER:$ADMIN_USER" "$APP_DIR/.env"
chmod 600 "$APP_DIR/.env"
# Volume externe : `docker compose down -v` ne peut pas supprimer la base.
docker volume create wsb_pgdata >/dev/null
docker compose --project-directory "$APP_DIR" up -d --wait

echo "Provisionnement terminé. Vérifier : sudo $HERE/check.sh"
echo "Avant de fermer cette session, ouvrir une 2e session : ssh $ADMIN_USER@<ip>"
