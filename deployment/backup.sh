#!/bin/sh
# Nightly backup of HomeLab Mealie and inbox: stop running services, archive their data
# (SQLite databases, images, secrets) with compose.yaml and .env, then restart those services.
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

running=$(docker compose --env-file .env ps --status running --services)
set --
for service in $running; do
    case "$service" in
        mealie|inbox) set -- "$@" "$service" ;;
    esac
done

restart() {
    if [ "$#" -gt 0 ]; then
        docker compose --env-file .env start "$@" >/dev/null
    fi
}

# Restart even if stop or tar fails; no SQLite writer may run during the copy.
trap 'restart "$@"' EXIT
if [ "$#" -gt 0 ]; then
    docker compose --env-file .env stop "$@" >/dev/null
fi
if [ -d inbox/data ]; then
    tar -czf "$archive.partial" data inbox/data compose.yaml .env
else
    tar -czf "$archive.partial" data compose.yaml .env
fi
mv "$archive.partial" "$archive"
restart "$@"
trap - EXIT

# Check each restarted service; a deployment without inbox still uses the same script.
health=""
failed=0
for service do
    container=$(docker compose --env-file .env ps -q "$service")
    for _ in $(seq 1 24); do
        status=$(docker inspect -f '{{.State.Health.Status}}' "$container" 2>/dev/null || echo missing)
        [ "$status" = healthy ] && break
        sleep 5
    done
    health="$health; $service $status"
    [ "$status" = healthy ] || failed=1
done

# Keep the newest $KEEP archives (names sort by time).
ls -1 "$DEST"/mealie-*.tar.gz | sort -r | tail -n +"$((KEEP + 1))" | while read -r old; do rm -f -- "$old"; done

echo "$(date -u +%FT%TZ) backup $(basename "$archive") $(du -k "$archive" | cut -f1) KiB; kept $(ls -1 "$DEST"/mealie-*.tar.gz | wc -l)$health"
[ "$failed" -eq 0 ]
