#!/bin/sh
set -eu
cd "$(dirname "$0")/.."
if [ "$#" -ne 3 ] || [ "$3" != "--replace" ]; then
  echo "Usage: sh ops/restore.sh BACKUP.dump TARGET_DATABASE --replace" >&2
  exit 2
fi
file="$1"
target="$2"
case "$target" in ""|postgres|template0|template1|*[!a-zA-Z0-9_]*) echo "Invalid target database" >&2; exit 2;; esac
test -r "$file"
if [ -n "$(docker compose ps --status running --services bot worker admin)" ]; then
  echo "Stop bot, worker and admin before restore, or use an isolated Compose project" >&2
  exit 2
fi
docker compose exec -T postgres pg_restore --list < "$file" > /dev/null
# Target is passed as a psql variable, never composed into SQL.
docker compose exec -T postgres sh -c '
  psql -U postgres -d postgres --set=ON_ERROR_STOP=1 \
    --set=target="$1" --set=owner="$APP_DB_USER"
' sh "$target" <<'SQL'
SELECT format('CREATE DATABASE %I OWNER %I', :'target', :'owner')
WHERE NOT EXISTS (SELECT FROM pg_database WHERE datname = :'target') \gexec
SQL
docker compose exec -T postgres sh -c '
  PGPASSWORD="$APP_DB_PASSWORD" exec pg_restore -h 127.0.0.1 \
    -U "$APP_DB_USER" -d "$1" --clean --if-exists --single-transaction \
    --exit-on-error --no-owner --no-acl
' sh "$target" < "$file"
echo "Restore completed"
