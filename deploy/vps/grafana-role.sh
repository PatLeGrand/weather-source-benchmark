#!/usr/bin/env bash
# Compte de connexion Grafana (#159). Idempotent. À lancer en root SUR LE VPS, base démarrée,
# migration 0012 appliquée (rôle wsb_lecture) :
#
#   sudo /opt/wsb/app/deploy/vps/grafana-role.sh
#
# - crée ou met à jour le rôle wsb_grafana (LOGIN, membre de wsb_lecture seulement) ;
# - crée /etc/wsb/grafana/{db-password,admin-password} s'ils manquent (jamais affichés) ;
# - pour une rotation : supprimer db-password puis relancer (voir deploy/README.md).
# Le SQL passe par l'entrée standard de psql, dans le conteneur db (socket locale, sans mot de
# passe) : aucun secret dans les arguments de commande, les logs ou l'environnement hôte.
set -euo pipefail

APP_DIR="${WSB_APP_DIR:-/opt/wsb}"
ENV_FILE=/etc/wsb/.env
SECRETS=/etc/wsb/grafana
GRAFANA_UID=472   # uid du conteneur grafana-oss

die() { echo "ERREUR : $*" >&2; exit 1; }
dc() { docker compose --env-file "$ENV_FILE" --project-directory "$APP_DIR" "$@"; }
psql_db() { dc exec -T db sh -c 'exec psql -X -q -v ON_ERROR_STOP=1 -U "$POSTGRES_USER" -d "$POSTGRES_DB"'; }

[ "$(id -u)" -eq 0 ] || die "à lancer en root (sudo)."
[ -r "$ENV_FILE" ] || die "$ENV_FILE introuvable (provision.sh d'abord)."

# Dossier monté dans le conteneur : propriétaire uid 472, lisible par lui seul (et root).
install -d -m 500 -o "$GRAFANA_UID" -g 0 "$SECRETS"

nouveau_secret() { # nouveau_secret <fichier> : écrit un secret aléatoire sans retour à la ligne
  (umask 077 && printf '%s' "$(openssl rand -hex 24)" >"$1")
}
tmp="$(mktemp -p /etc/wsb)"
trap 'rm -f "$tmp"' EXIT

# Rôle PostgreSQL : le mot de passe existant est conservé, sinon un nouveau est généré.
if [ -s "$SECRETS/db-password" ]; then
  cp "$SECRETS/db-password" "$tmp"
else
  nouveau_secret "$tmp"
fi
[[ "$(cat "$tmp")" =~ ^[0-9a-f]{48}$ ]] || die "db-password invalide (48 caractères hexadécimaux attendus)."

psql_db <<SQL
DO \$\$
BEGIN
  IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'wsb_lecture') THEN
    RAISE EXCEPTION 'rôle wsb_lecture absent : appliquer la migration 0012 (alembic upgrade head)';
  END IF;
  IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'wsb_grafana') THEN
    CREATE ROLE wsb_grafana LOGIN;
  END IF;
END
\$\$;
ALTER ROLE wsb_grafana WITH LOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE NOREPLICATION NOBYPASSRLS
  CONNECTION LIMIT 10 PASSWORD '$(cat "$tmp")';
ALTER ROLE wsb_grafana SET search_path = grafana;
ALTER ROLE wsb_grafana SET statement_timeout = '30s';
ALTER ROLE wsb_grafana SET timezone = 'UTC';
-- Seule appartenance : wsb_lecture (retire toute autre appartenance ajoutée à la main).
DO \$\$
DECLARE r record;
BEGIN
  FOR r IN SELECT g.rolname FROM pg_auth_members m
           JOIN pg_roles g ON g.oid = m.roleid
           JOIN pg_roles u ON u.oid = m.member
           WHERE u.rolname = 'wsb_grafana' AND g.rolname <> 'wsb_lecture'
  LOOP
    EXECUTE format('REVOKE %I FROM wsb_grafana', r.rolname);
  END LOOP;
END
\$\$;
GRANT wsb_lecture TO wsb_grafana;
SQL

# Le fichier n'est installé qu'après le succès du SQL : pas de mot de passe désynchronisé.
chown "$GRAFANA_UID:0" "$tmp"; chmod 400 "$tmp"
mv -f "$tmp" "$SECRETS/db-password"

if [ ! -s "$SECRETS/admin-password" ]; then
  nouveau_secret "$SECRETS/admin-password"
  echo "mot de passe admin Grafana créé dans $SECRETS/admin-password (jamais affiché)."
fi
chown "$GRAFANA_UID:0" "$SECRETS/admin-password"
chmod 400 "$SECRETS/admin-password"
echo "Rôle wsb_grafana prêt. Démarrer : cd $APP_DIR && docker compose --env-file $ENV_FILE up -d grafana"
