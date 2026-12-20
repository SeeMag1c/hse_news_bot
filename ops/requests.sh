#!/bin/sh
set -eu
cd "$(dirname "$0")/.."
case "${1:-}" in
  "") set -- --follow ;;
  --recent) set -- ;;
  *) echo "Usage: sh ops/requests.sh [--recent]" >&2; exit 2 ;;
esac
docker compose -f docker-compose.yml -f docker-compose.local.yml -f docker-compose.team.yml \
  logs --no-color --tail 50 "$@" admin team-api bot |
  grep --line-buffered -E ' INFO (http|telegram)[.]access '
