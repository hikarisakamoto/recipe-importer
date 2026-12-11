#!/bin/sh
# Nightly backup of HomeLab Mealie and inbox: stop running services, archive their data
# (SQLite databases, images, secrets) with compose.yaml and .env, then restart those services.
# Runs from the deploying user's crontab; needs no sudo and no Mealie token. Restore: deployment/README.md.
# The archives hold secrets (API tokens in the database): they are private (umask 077) and must stay private.
#
#   backup.sh             back up                                                (crontab: 17 3 * * *)
#   backup.sh --recover   start what an interrupted backup left stopped          (crontab: @reboot)
#
# It starts again only what it stopped: a service that was already stopped stays stopped. Before it stops anything
# it lists those services in the marker $MEALIE_BACKUP_DIR/.restart-needed, which it removes once they run again.
# TERM, HUP and INT end a run through that restart (dash runs an EXIT trap on exit, not on a signal). A run that is
# killed outright, or cut off by a shutdown (cron does not signal its jobs, and Docker goes away), leaves the
# marker: --recover stops and starts what it lists after the boot, and otherwise the next backup does. A further
# signal does not cut the restart short. After the restart, a signal or an error ends the run with one error line
# instead of the completion line. One run at a time: a lock on $MEALIE_DIR held on file descriptor 8; a
# wrapper's lock on another descriptor is inherited and kept.
set -eu

DIR="${MEALIE_DIR:-$HOME/recipe-mealie}"
DEST="${MEALIE_BACKUP_DIR:-$HOME/recipe-mealie-backups}"
KEEP="${MEALIE_BACKUP_KEEP:-14}"
WAIT="${MEALIE_BACKUP_WAIT:-600}"
mark="$DEST/.restart-needed"

log() { echo "$(date -u +%FT%TZ) backup: $*"; }
error() { log "error: $*" >&2; }

case "${1:-}" in
    '' | --recover) ;;
    *) error "usage: backup.sh [--recover]"; exit 2 ;;
esac
case "$WAIT" in
    '' | *[!0-9]*) error "MEALIE_BACKUP_WAIT must be a whole number of seconds"; exit 2 ;;
esac

# Whether word $2 is in the list $1.
has() {
    for word in $1; do
        [ "$word" = "$2" ] && return 0
    done
    return 1
}

# The services the marker lists (only mealie and inbox count), in that order.
marked() {
    listed=$(cat "$mark" 2>/dev/null) || listed=""
    picked=""
    for service in mealie inbox; do
        if has "$listed" "$service"; then picked="$picked $service"; fi
    done
    echo "${picked# }"
}

# Docker answers within $WAIT seconds (at boot it may start after cron); the last probe can add about 12 s.
docker_up() {
    end=$(($(date +%s) + WAIT))
    until timeout 10 docker version >/dev/null 2>&1; do
        [ "$(date +%s)" -lt "$end" ] || return 1
        sleep 2
    done
}

# Wait for each service in $1 to report healthy; sets health and failed.
check_health() {
    health=""
    failed=0
    for service in $1; do
        container=$(docker compose --env-file .env ps -q "$service")
        for _ in $(seq 1 24); do
            status=$(docker inspect -f '{{.State.Health.Status}}' "$container" 2>/dev/null || echo missing)
            [ "$status" = healthy ] && break
            sleep 5
        done
        health="$health; $service $status"
        [ "$status" = healthy ] || failed=1
    done
}

umask 077

if [ "${1:-}" = --recover ]; then
    [ -f "$mark" ] || exit 0    # nothing was left stopped (the usual case): print nothing
    cd "$DIR"
    exec 8<.
    flock -n 8 || exit 0        # a backup is running: it starts what the marker lists when it ends
    ours=$(marked)
    if [ -z "$ours" ]; then
        rm -f "$mark"
        exit 0
    fi
    if ! docker_up; then
        error "--recover: Docker did not answer within $WAIT s; $ours stay stopped until the next --recover or backup"
        exit 1
    fi
    # Stop first, as restart() does: Docker may still be finishing a stop that a killed run asked for, and start would
    # leave such a container alone. A listed service that runs (its restart was cut off after the start) restarts.
    if ! docker compose --env-file .env stop $ours >/dev/null || ! docker compose --env-file .env start $ours >/dev/null
    then
        error "--recover: could not start $ours; $mark keeps them for the next --recover or backup"
        exit 1
    fi
    rm -f "$mark"
    check_health "$ours"
    log "recovered: started $ours, which an interrupted backup had left stopped (${health#; })"
    [ "$failed" -eq 0 ]
    exit 0
fi

mkdir -p "$DEST"
cd "$DIR"
exec 8<.
if ! flock -w "$WAIT" 8; then
    error "another backup.sh run still holds $DIR after $WAIT s; nothing was done"
    exit 75
fi
# A partial archive can only be left by a run that was killed: this run holds the lock.
rm -f -- "$DEST"/mealie-*.tar.gz.partial
archive="$DEST/mealie-$(date -u +%Y%m%dT%H%M%SZ).tar.gz"

# Stop the running services; also start again those an earlier interrupted run left stopped.
left=$(marked)
running=$(docker compose --env-file .env ps --status running --services)
stop=""
ours=""
for service in mealie inbox; do
    if has "$running" "$service"; then
        stop="$stop $service"
        ours="$ours $service"
    elif has "$left" "$service"; then
        ours="$ours $service"
    fi
done
stop=${stop# }
ours=${ours# }
[ -z "$left" ] || log "an earlier backup left $left stopped; this run starts them again after the copy"

# Start $ours again. After a signal or error, first finish a stop that was interrupted: Docker would otherwise
# complete it after the start. Both run in a session of their own (setsid -w passes their exit status on), because
# Compose handles TERM and INT even while the shell ignores them: a second signal to the job would cut them short.
# They do not get the lock's descriptor, so if this run is killed they finish alone and the lock is free at once.
# The marker goes only once both worked.
stopping=""
restart() {
    ok=1
    if [ -n "$stopping" ]; then
        setsid -w docker compose --env-file .env stop $stopping >/dev/null 8<&- || ok=""
    fi
    if [ -n "$ours" ]; then
        setsid -w docker compose --env-file .env start $ours >/dev/null 8<&- || ok=""
    fi
    [ -n "$ok" ] || return 1
    rm -f "$mark"
}

# Sets reason from why and the exit status $1. A signal can end the run through the exit status of Compose, which
# handles it, before the shell's trap runs.
cause() {
    case "$why:$1" in
        :129) why=HUP ;;
        :130) why=INT ;;
        :143) why=TERM ;;
    esac
    reason=${why:-"an error (exit status $1)"}
}

# Restart even if stop or tar fails or the run is signalled; no SQLite writer may run during the copy.
on_exit() {
    status=$?
    trap '' TERM HUP INT    # finish the restart even if signalled again; KILL leaves the marker
    rm -f "$archive.partial"
    cause "$status"
    if [ -z "$ours" ]; then
        error "ended by $reason; nothing was stopped"
    elif restart; then
        error "ended by $reason; started $ours again"
    else
        error "ended by $reason; $ours may not run again; $mark keeps them for backup.sh --recover"
    fi
}
why=""
trap on_exit EXIT
trap 'why=TERM; exit 143' TERM
trap 'why=HUP; exit 129' HUP
trap 'why=INT; exit 130' INT
if [ -n "$ours" ]; then
    printf '%s\n' $ours >"$mark.new"
    mv -f "$mark.new" "$mark"
fi
if [ -n "$stop" ]; then
    stopping=$stop
    docker compose --env-file .env stop $stop >/dev/null
    stopping=""
fi
if [ -d inbox/data ]; then
    tar -czf "$archive.partial" data inbox/data compose.yaml .env
else
    tar -czf "$archive.partial" data compose.yaml .env
fi
mv "$archive.partial" "$archive"
restart

# Nothing is left to start: from here a signal (the traps above stay) or an error ends the run with one line instead
# of the completion line. The archive is complete; the next run prunes old ones.
finished=""
after_restart() {
    status=$?
    trap '' TERM HUP INT
    [ -z "$finished" ] || return 0
    cause "$status"
    if [ -n "$ours" ]; then
        error "ended by $reason after the copy; $(basename "$archive") is complete; started $ours again, health not reported"
    else
        error "ended by $reason after the copy; $(basename "$archive") is complete; nothing was stopped"
    fi
}
trap after_restart EXIT

# Check each restarted service; a deployment without inbox still uses the same script.
check_health "$ours"

# Keep the newest $KEEP archives (names sort by time).
ls -1 "$DEST"/mealie-*.tar.gz | sort -r | tail -n +"$((KEEP + 1))" | while read -r old; do rm -f -- "$old"; done

echo "$(date -u +%FT%TZ) backup $(basename "$archive") $(du -k "$archive" | cut -f1) KiB; kept $(ls -1 "$DEST"/mealie-*.tar.gz | wc -l)$health"
finished=1
[ "$failed" -eq 0 ]
