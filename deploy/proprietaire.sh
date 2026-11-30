#!/usr/bin/env bash
# Lance une commande wsb avec le compte PROPRIÉTAIRE de la base (#139), sans afficher de secret.
# À lancer en root sur le VPS, par exemple :
#   sudo /opt/wsb/app/deploy/proprietaire.sh alembic upgrade head
#   sudo /opt/wsb/app/deploy/proprietaire.sh wsb seed
# L'URL est construite depuis /etc/wsb/.env et passée seulement dans l'environnement de la commande.
set -euo pipefail
APP="${WSB_APP:-/opt/wsb/app}"
OWNER_ENV=/etc/wsb/.env

[ "$(id -u)" -eq 0 ] || { echo "à lancer en root (sudo)." >&2; exit 2; }
[ $# -ge 1 ] || { echo "usage : $0 <alembic|wsb> [arguments…]" >&2; exit 2; }
case "$1" in alembic|wsb) ;; *) echo "commande non prévue : $1 (alembic ou wsb)" >&2; exit 2;; esac

set -a
# shellcheck disable=SC1090
. "$OWNER_ENV"
set +a
DATABASE_URL="$(python3 -I - <<'PY'
import os
from urllib.parse import quote
e = os.environ
print("postgresql+psycopg://"
      f"{quote(e['POSTGRES_USER'], safe='')}:{quote(e['POSTGRES_PASSWORD'], safe='')}"
      f"@127.0.0.1:5432/{quote(e['POSTGRES_DB'], safe='')}")
PY
)"
unset POSTGRES_USER POSTGRES_PASSWORD POSTGRES_DB
export DATABASE_URL TZ=UTC
cd "$APP"
exec "$APP/.venv/bin/$1" "${@:2}"
