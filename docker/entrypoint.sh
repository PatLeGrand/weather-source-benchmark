#!/bin/sh
# Applique les migrations puis lance la commande demandée.
set -eu

# Deux `docker compose run` en parallèle lancent deux `alembic upgrade` concurrents : à revoir avant le service de collecte (#65).
echo "+ alembic upgrade head"
alembic upgrade head

exec "$@"
