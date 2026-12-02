#!/bin/sh
# Nightly backup of the HomeLab Mealie (recipe-i8j.4): stop Mealie for a few seconds, archive its data
# (SQLite database, images, secrets) with compose.yaml and .env, start it again, keep the newest archives.
# Runs from the deploying user's crontab; needs no sudo and no Mealie token. Restore: deployment/README.md.
# The archives hold secrets (API tokens in the database): they are private (umask 077) and must stay private.
set -eu

DIR="${MEALIE_DIR:-$HOME/recipe-mealie}"
DEST="${MEALIE_BACKUP_DIR:-$HOME/recipe-mealie-backups}"
KEEP="${MEALIE_BACKUP_KEEP:-14}"

umask 077
mkdir -p "$DEST"
cd "$DIR"
archive="$DEST/mealie-$(date -u +%Y%m%dT%H%M%SZ).tar.gz"

docker compose --env-file .env stop >/dev/null 2>&1
# Mealie comes back even if archiving fails (SQLite is copied only while it is stopped).
trap 'docker compose --env-file .env start >/dev/null 2>&1' EXIT
tar -czf "$archive.partial" data compose.yaml .env
mv "$archive.partial" "$archive"
docker compose --env-file .env start >/dev/null 2>&1
trap - EXIT

# Wait up to two minutes for the health check, so a failed start shows up in the log.
status=unknown
for _ in $(seq 1 24); do
    status=$(docker inspect -f '{{.State.Health.Status}}' recipe-mealie 2>/dev/null || echo missing)
    [ "$status" = healthy ] && break
    sleep 5
done

# Keep the newest $KEEP archives (names sort by time).
ls -1 "$DEST"/mealie-*.tar.gz | sort -r | tail -n +"$((KEEP + 1))" | while read -r old; do rm -f -- "$old"; done

echo "$(date -u +%FT%TZ) backup $(basename "$archive") $(du -k "$archive" | cut -f1) KiB; kept $(ls -1 "$DEST"/mealie-*.tar.gz | wc -l); mealie $status"
[ "$status" = healthy ]
