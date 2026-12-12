#!/bin/sh
# Restore into a NEW validation database; never overwrite the application DB.
set -eu
cd "$(CDPATH='' cd -- "$(dirname -- "$0")/../.." && pwd)"
compose() {
  if [ -n "${CODECLASSROOM_ENV_FILE:-}" ]; then
    docker compose --env-file "$CODECLASSROOM_ENV_FILE" "$@"
  else
    docker compose "$@"
  fi
}
if [ "$#" -lt 1 ] || [ "$#" -gt 2 ]; then
  echo 'Usage: deploy/scripts/restore-check.sh BACKUP.dump [new_validation_database]' >&2
  exit 2
fi
backup_file=$1
restore_db=${2:-"classroom_restore_$(date -u +%Y%m%d%H%M%S)"}
case "$restore_db" in
  classroom_restore_*) ;;
  *) echo 'Validation DB name must begin classroom_restore_.' >&2; exit 2 ;;
esac
case "$restore_db" in *[!a-z0-9_]*) echo 'Invalid database name.' >&2; exit 2 ;; esac
test -s "$backup_file"
# createdb refuses an existing name, so an old restore is never overwritten.
compose exec -T postgres createdb -U classroom "$restore_db"
compose exec -T postgres pg_restore -U classroom -d "$restore_db" --exit-on-error --no-owner < "$backup_file"
compose exec -T postgres psql -U classroom -d "$restore_db" -v ON_ERROR_STOP=1 -c \
  'SELECT (SELECT count(*) FROM users) AS users, (SELECT count(*) FROM projects) AS projects, (SELECT count(*) FROM nodes) AS nodes, (SELECT count(*) FROM submissions) AS submissions;'
echo "Restore completed into $restore_db; compare snapshots/feedback before declaring A17 passed."
echo "After verification remove only this validation DB: docker compose exec postgres dropdb -U classroom $restore_db"
