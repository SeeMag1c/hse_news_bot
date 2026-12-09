#!/bin/sh
set -eu
cd "$(dirname "$0")/.."
exec 9>./.deploy.lock
flock -n 9 || { echo "Another deployment is in progress" >&2; exit 1; }
docker compose config --quiet
docker compose build admin
if [ -n "$(docker compose ps -q --status running postgres)" ]; then
  sh ops/backup.sh
fi
# No application process can race the migration.
docker compose stop nginx bot worker admin
docker compose up -d --wait postgres
docker compose run --rm --no-deps migrate
docker compose run --rm --no-deps migrate python -m app.database.initialize
docker compose up -d --no-build --wait bot worker admin nginx
sh ops/status.sh
