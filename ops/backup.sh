#!/bin/sh
set -eu
cd "$(dirname "$0")/.."
umask 077
directory="${BACKUP_DIR:-./backups}"
mkdir -p "$directory"
file="$directory/news-$(date -u +%Y%m%dT%H%M%SZ)-$$.dump"
trap 'rm -f "$file.tmp"' EXIT HUP INT TERM
docker compose exec -T postgres sh -c '
  PGPASSWORD="$APP_DB_PASSWORD" exec pg_dump -h 127.0.0.1 \
    -U "$APP_DB_USER" -d "$POSTGRES_DB" --format=custom --no-owner --no-acl
' > "$file.tmp"
test -s "$file.tmp"
docker compose exec -T postgres pg_restore --list < "$file.tmp" > /dev/null
mv "$file.tmp" "$file"
printf '%s\n' "$file"
