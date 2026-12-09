#!/bin/sh
set -eu
cd "$(dirname "$0")/.."
docker compose ps
for service in postgres admin bot worker nginx; do
  container="$(docker compose ps -q "$service")"
  test -n "$container"
  state="$(docker inspect --format '{{.State.Health.Status}}' "$container")"
  printf '%s %s\n' "$service" "$state"
  test "$state" = healthy
done
docker compose exec -T admin python -m app.runtime_health admin
domain="$(docker compose exec -T nginx printenv SERVER_NAME)"
origin="${1:-https://$domain}"
case "$origin" in https://*) ;; *) echo "Use a public HTTPS origin" >&2; exit 2;; esac
curl --fail --silent --show-error --max-time 10 --url "${origin%/}/health"
