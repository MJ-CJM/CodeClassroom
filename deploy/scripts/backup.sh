#!/bin/sh
# Dump only this Compose project's database. No secrets are printed.
set -eu
umask 077
cd "$(CDPATH='' cd -- "$(dirname -- "$0")/../.." && pwd)"
compose() {
  if [ -n "${CODECLASSROOM_ENV_FILE:-}" ]; then
    docker compose --env-file "$CODECLASSROOM_ENV_FILE" "$@"
  else
    docker compose "$@"
  fi
}
destination=${1:-"backups/classroom-$(date -u +%Y%m%dT%H%M%SZ).dump"}
mkdir -p "$(dirname -- "$destination")"
if [ -e "$destination" ]; then
  echo 'Refusing to overwrite an existing backup.' >&2
  exit 1
fi
partial=$(mktemp "${destination}.partial.XXXXXX")
trap 'rm -f "$partial"' EXIT HUP INT TERM
compose exec -T postgres pg_dump -U classroom -d classroom --format=custom > "$partial"
test -s "$partial"
mv "$partial" "$destination"
echo "Backup written: $destination"
