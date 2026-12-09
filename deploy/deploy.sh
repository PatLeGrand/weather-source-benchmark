#!/usr/bin/env bash
# Déploie la démo wsb sur le VPS (#139) : code, migrations, API, front et Caddy.
# À lancer en root SUR LE VPS. Voir deploy/README.md (« Déployer »).
#
#   sudo bash deploy.sh wsb-<commit>.tar.gz [--front front.tar.gz] [--rafraichir]
#
# - wsb-<commit>.tar.gz : `git archive` d'un commit (jamais une copie de travail) ;
# - --front : archive du build du front (contenu de frontend/dist) ;
# - --rafraichir : lance une collecte puis la normalisation avant de reprendre les timers.
# Les timers sont suspendus pendant le déploiement et repris seulement s'il réussit.
# Aucun secret n'est affiché (ni le mot de passe démo, ni l'URL propriétaire de la base).
set -euo pipefail

# --- Paramètres (surchargeables par l'environnement) ---
IP="${WSB_IP:-169.58.142.183}"
SITE="${WSB_SITE:-${IP//./-}.sslip.io}"   # sslip.io résout <ip-avec-tirets> vers l'IP
APP=/opt/wsb/app
FRONT=/opt/wsb/front
JOBS_ENV=/etc/wsb/jobs.env               # compte des jobs et de l'API
DEMO_PASSWORD=/etc/wsb/demo-password
TIMERS=(wsb-collecte.timer wsb-normalisation.timer wsb-quotidien.timer wsb-completude.timer wsb-alertes.timer wsb-station-wu.timer wsb-voisines.timer wsb-selections.timer)

usage() { sed -n '5p' "$0" | sed 's/^# *//' >&2; exit 2; }
log() { printf '==> %s\n' "$*"; }

[ "$(id -u)" -eq 0 ] || { echo "à lancer en root (sudo)." >&2; exit 2; }
[ $# -ge 1 ] || usage
ARCHIVE="$1"; shift
FRONT_ARCHIVE=""; RAFRAICHIR=0
while [ $# -gt 0 ]; do
  case "$1" in
    --front) [ $# -ge 2 ] || usage; FRONT_ARCHIVE="$2"; shift 2 ;;
    --rafraichir) RAFRAICHIR=1; shift ;;
    *) usage ;;
  esac
done
[ -f "$ARCHIVE" ] || { echo "archive introuvable : $ARCHIVE" >&2; exit 2; }
[ -z "$FRONT_ARCHIVE" ] || [ -f "$FRONT_ARCHIVE" ] || { echo "archive du front introuvable : $FRONT_ARCHIVE" >&2; exit 2; }
[[ "$SITE" =~ ^[A-Za-z0-9.-]+$ ]] || { echo "SITE invalide : $SITE" >&2; exit 2; }

# Commit de l'archive : `git archive <commit>` l'écrit dans l'en-tête pax ; sans lui, refus.
COMMIT="$(python3 -I - "$ARCHIVE" <<'PY'
import sys, tarfile
with tarfile.open(sys.argv[1], "r:*") as t:
    print(t.pax_headers.get("comment", ""))
PY
)"
[[ "$COMMIT" =~ ^[0-9a-f]{40}$ ]] || { echo "pas une archive git d'un commit (git archive <commit>)." >&2; exit 2; }

SRC="$(mktemp -d)"
TMP_CADDY=""
suspendus=0; termine=0
fin() {
  rm -rf "$SRC"; [ -z "$TMP_CADDY" ] || rm -f "$TMP_CADDY"
  if [ "$suspendus" = 1 ] && [ "$termine" != 1 ]; then
    echo "ÉCHEC du déploiement : les timers restent suspendus." >&2
    echo "Après correction : systemctl start ${TIMERS[*]}" >&2
  fi
}
trap fin EXIT

log "commit $COMMIT, site $SITE"
mkdir "$SRC/app"
tar -xf "$ARCHIVE" -C "$SRC/app" --no-same-owner
[ -f "$SRC/app/uv.lock" ] && [ -f "$SRC/app/deploy/Caddyfile.demo" ] || { echo "archive incomplète." >&2; exit 1; }
cmp -s "$0" "$SRC/app/deploy/deploy.sh" || echo "attention : ce script diffère de deploy/deploy.sh du commit." >&2
if [ -n "$FRONT_ARCHIVE" ]; then
  mkdir "$SRC/front"
  tar -xf "$FRONT_ARCHIVE" -C "$SRC/front" --no-same-owner
  [ -f "$SRC/front/index.html" ] || { echo "index.html absent de l'archive du front." >&2; exit 1; }
fi

log "suspension des timers et attente des jobs en cours (10 min max)"
suspendus=1
for t in "${TIMERS[@]}"; do
  [ "$(systemctl show -P LoadState "$t")" = not-found ] || systemctl stop "$t"
done
libre=0
for _ in $(seq 1 120); do
  actifs="$(systemctl list-units --state=activating,active,deactivating --no-legend 'wsb-job@*')"
  if [ -z "$actifs" ]; then libre=1; break; fi
  sleep 5
done
[ "$libre" = 1 ] || { echo "un job wsb est encore actif." >&2; exit 1; }

log "code et dépendances"
install -d -m 755 "$APP"
rsync -a --delete --exclude /.venv "$SRC/app/" "$APP/"
chown -R root:root "$APP"
(cd "$APP" && uv sync --locked --no-dev -q)
echo "$COMMIT" > /opt/wsb/commit-deploye

log "migrations (compte propriétaire, URL jamais affichée)"
WSB_APP="$APP" "$APP/deploy/proprietaire.sh" alembic upgrade head

log "référentiel (idempotent)"
WSB_APP="$APP" "$APP/deploy/proprietaire.sh" wsb seed

if [ -n "$FRONT_ARCHIVE" ]; then
  log "front statique"
  install -d -m 755 "$FRONT"
  rsync -a --delete "$SRC/front/" "$FRONT/"
  chown -R root:root "$FRONT"; chmod -R a+rX "$FRONT"
else
  [ -f "$FRONT/index.html" ] || echo "attention : aucun front dans $FRONT (option --front)." >&2
fi

log "unités systemd (API et jobs)"
install -m 644 "$APP/deploy/wsb-api.service" /etc/systemd/system/wsb-api.service
install -m 644 "$APP"/deploy/vps/systemd/wsb-* /etc/systemd/system/
systemctl daemon-reload
systemctl enable -q wsb-api.service "${TIMERS[@]}"
systemctl restart wsb-api.service

if [ "$RAFRAICHIR" = 1 ]; then
  run_wsb() {
    systemd-run --wait --pipe -q -p User=wsb -p EnvironmentFile="$JOBS_ENV" \
      -p WorkingDirectory="$APP" -p Environment=TZ=UTC "$APP/.venv/bin/wsb" "$@"
  }
  log "collecte (les incidents fournisseur ne bloquent pas)"
  run_wsb collect-providers || echo "attention : collecte avec incidents." >&2
  log "normalisation"
  run_wsb normalize-forecasts --lot 200 || echo "attention : payloads en échec." >&2
fi

log "Caddy ($SITE)"
command -v caddy >/dev/null || DEBIAN_FRONTEND=noninteractive apt-get install -y -q caddy >/dev/null
if [ ! -s "$DEMO_PASSWORD" ]; then
  (umask 077; python3 -I -c 'import secrets; print(secrets.token_urlsafe(12))' > "$DEMO_PASSWORD")
  echo "mot de passe démo créé dans $DEMO_PASSWORD (root seulement)."
fi
# Le fichier peut ne pas finir par un retour à la ligne, que caddy hash-password exige.
HASH="$({ tr -d '\n' < "$DEMO_PASSWORD" && echo; } | caddy hash-password)"
[[ "$HASH" =~ ^\$2[aby]?\$[0-9]{2}\$[./A-Za-z0-9]{53}$ ]] || { echo "hash bcrypt invalide." >&2; exit 1; }
TMP_CADDY="$(mktemp)"
sed -e "s|__HASH__|$HASH|" -e "s|__SITE__|$SITE|" "$APP/deploy/Caddyfile.demo" > "$TMP_CADDY"
unset HASH
caddy validate --config "$TMP_CADDY" --adapter caddyfile >/dev/null \
  || { echo "Caddyfile invalide : rien n'est installé." >&2; exit 1; }
install -m 640 -o root -g caddy "$TMP_CADDY" /etc/caddy/Caddyfile
systemctl enable -q caddy
systemctl restart caddy

log "vérifications"
attendre() { # attendre <essais> commande... : réessaie toutes les 2 s
  local n="$1"; shift
  for _ in $(seq 1 "$n"); do "$@" >/dev/null 2>&1 && return 0; sleep 2; done
  "$@" >/dev/null
}
systemctl is-active -q wsb-api caddy
attendre 15 curl -fsS http://127.0.0.1:8001/api/sante   # 503 = base injoignable
curl -fsS -o /dev/null http://127.0.0.1:8001/api/sources
# HTTPS de bout en bout, sans mot de passe : le certificat doit être valide et la page protégée.
code_https() { [ "$(curl -sS -o /dev/null -w '%{http_code}' --resolve "$SITE:443:127.0.0.1" "https://$SITE/api/sante")" = 401 ]; }
attendre 30 code_https || { echo "HTTPS $SITE : pas de 401 sans mot de passe." >&2; exit 1; }

if ! systemctl start "${TIMERS[@]}"; then
  systemctl stop "${TIMERS[@]}" || echo "arrêt des timers impossible : vérifier systemctl list-timers." >&2
  exit 1
fi
termine=1
log "déployé : $COMMIT sur https://$SITE (identifiant demo, mot de passe dans $DEMO_PASSWORD)"
