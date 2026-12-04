#!/bin/sh
# Copy the finished nightly archives of backup.sh to a private directory on an external disk.
# Runs from its own cron line; it never stops services or changes the source archives. Setup, settings and
# restore: deployment/README.md ("Copy to an external disk").
#
# It writes only into an existing private directory on the filesystem mounted at the exact mountpoint with the
# expected UUID, which must differ from / and from the source. It never creates that directory and works from
# inside it with relative paths, so a disk that disappears cannot redirect writes to the root disk. A copy is
# published (renamed from a private partial file on the same disk) only after its SHA-256 matches the source and
# the archive reads back; old copies are pruned only at the end of a run in which everything succeeded.
set -eu

SOURCE=${MEALIE_COPY_SOURCE:-}
MOUNT=${MEALIE_COPY_MOUNT:-}
UUID=${MEALIE_COPY_UUID:-}
DEST=${MEALIE_COPY_DEST:-}
KEEP=${MEALIE_COPY_KEEP:-14}

umask 077
LC_ALL=C
export LC_ALL
NL='
'

log() { printf '%s backup-copy %s\n' "$(date -u +%FT%TZ)" "$*"; }
error() { log "error: $*" >&2; }
fail() {
    error "$@"
    exit 1
}

# Finished archives are named by backup.sh only after they are complete; anything else is ignored.
is_archive() {
    case $1 in
        mealie-[0-9][0-9][0-9][0-9][0-9][0-9][0-9][0-9]T[0-9][0-9][0-9][0-9][0-9][0-9]Z.tar.gz) return 0 ;;
    esac
    return 1
}

# Names of the finished archives (regular files, not symlinks) in directory $1, newest first.
archives() {
    for path in "$1"/mealie-*.tar.gz; do
        name=${path##*/}
        if is_archive "$name" && [ -f "$path" ] && [ ! -L "$path" ]; then
            printf '%s\n' "$name"
        fi
    done | sort -r
}

# Verified copies in the destination (the working directory): archives with their checksum file, newest first.
copies() {
    archives . | while read -r name; do
        if [ -f "$name.sha256" ] && [ ! -L "$name.sha256" ]; then
            printf '%s\n' "$name"
        fi
    done
}

sha256() {
    sum=$(sha256sum <"$1") || return 1
    printf '%s\n' "${sum%% *}"
}

# One findmnt value for exactly one filesystem; fails on no, empty or several lines.
field() {
    value=$(findmnt -n -r -o "$@") || return 1
    case $value in
        '' | *"$NL"*) return 1 ;;
    esac
    printf '%s\n' "$value"
}

# The expected filesystem is mounted at exactly $MOUNT, and it is neither the root nor the source filesystem.
check_mount() {
    target=$(field TARGET --mountpoint "$MOUNT") || fail "nothing is mounted at $MOUNT (disk absent?)"
    [ "$target" = "$MOUNT" ] || fail "$MOUNT is not exactly the mountpoint $target"
    uuid=$(field UUID --mountpoint "$MOUNT") || uuid=
    [ "$uuid" = "$UUID" ] || fail "the filesystem at $MOUNT has UUID '$uuid', expected $UUID"
    disk=$(field MAJ:MIN --mountpoint "$MOUNT") || fail "cannot identify the device mounted at $MOUNT"
    root=$(field MAJ:MIN --mountpoint /) || fail "cannot identify the root filesystem"
    [ "$disk" != "$root" ] || fail "$MOUNT is on the root filesystem"
    origin=$(field MAJ:MIN --target "$SOURCE") || fail "cannot identify the filesystem of $SOURCE"
    [ "$disk" != "$origin" ] || fail "$SOURCE is on the same filesystem as $MOUNT"
}

# The working directory is the destination: inside $MOUNT and on the filesystem check_mount verified.
check_dest() {
    here=$(pwd -P) || fail "cannot resolve the destination $DEST"
    case $here in
        "$MOUNT"/?*) ;;
        *) fail "$DEST resolves to $here, which is not inside $MOUNT" ;;
    esac
    [ "$(stat -c %Hd:%Ld .)" = "$disk" ] || fail "$DEST is not on the filesystem mounted at $MOUNT"
}

# File $1 has SHA-256 $2 and is a readable gzip tar archive, as read back from the disk.
verify() {
    # fsync'ed pages are clean: drop them (best effort) so the checks read what reached the disk.
    dd if="$1" iflag=nocache count=0 status=none 2>/dev/null || :
    got=$(sha256 "$1") || {
        error "cannot read $1"
        return 1
    }
    [ "$got" = "$2" ] || {
        error "$1: SHA-256 differs from the source"
        return 1
    }
    tar -tzf "$1" >/dev/null || {
        error "$1: not a readable gzip tar archive"
        return 1
    }
}

# Publish the checksum file of archive $1 (SHA-256 $2) in `sha256sum -c` format.
write_sum() {
    tmp=.$1.sha256.partial
    if rm -f -- "$tmp" && printf '%s  %s\n' "$2" "$1" >"$tmp" && sync -- "$tmp" &&
        mv -f -- "$tmp" "$1.sha256"; then
        return 0
    fi
    rm -f -- "$tmp"
    error "cannot write $1.sha256"
    return 1
}

# Archive $1 already exists in the destination: it counts only if it matches the source (size $2, SHA-256 $3),
# through the checksum file an earlier verified run wrote or, without one, by full verification.
check_existing() {
    if [ -L "$1" ] || [ ! -f "$1" ]; then
        error "$DEST/$1 is not a regular file; left untouched"
        return 1
    fi
    if [ -e "$1.sha256" ] || [ -L "$1.sha256" ]; then
        if [ -f "$1.sha256" ] && [ ! -L "$1.sha256" ] && [ "$(cat -- "$1.sha256")" = "$3  $1" ] &&
            [ "$(stat -c %s -- "$1")" = "$2" ]; then
            return 0
        fi
        error "$DEST/$1 or its checksum file does not match the source; left untouched"
        return 1
    fi
    if verify "$1" "$3" && write_sum "$1" "$3"; then
        return 0
    fi
    error "$DEST/$1 does not match the source; left untouched"
    return 1
}

# Copy source archive $1 to the destination, or validate the copy already there. Sets result.
publish() {
    src=$SOURCE/$1
    part=.$1.partial
    if [ ! -f "$src" ] || [ -L "$src" ]; then
        error "$src is no longer a regular file"
        return 1
    fi
    if ! { size=$(stat -c %s "$src") && hash=$(sha256 "$src"); }; then
        error "cannot read $src"
        return 1
    fi
    if [ -e "$1" ] || [ -L "$1" ]; then
        check_existing "$1" "$size" "$hash" || return 1
        result=present
        return 0
    fi
    if ! { rm -f -- "$part" && cp -- "$src" "$part" && sync -- "$part"; }; then
        rm -f -- "$part"
        error "copying $1 to $DEST failed"
        return 1
    fi
    if ! verify "$part" "$hash"; then
        rm -f -- "$part"
        error "$1 failed verification and was not published"
        return 1
    fi
    # The checksum file first: a published archive always has one.
    if ! { write_sum "$1" "$hash" && mv -f -- "$part" "$1"; }; then
        rm -f -- "$part"
        error "cannot publish $1"
        return 1
    fi
    result=copied
}

[ -n "$SOURCE" ] && [ -n "$MOUNT" ] && [ -n "$UUID" ] && [ -n "$DEST" ] ||
    fail "set MEALIE_COPY_SOURCE, MEALIE_COPY_MOUNT, MEALIE_COPY_UUID and MEALIE_COPY_DEST"
case $SOURCE in
    /*) ;;
    *) fail "MEALIE_COPY_SOURCE must be an absolute path" ;;
esac
case $MOUNT in
    /?*) ;;
    *) fail "MEALIE_COPY_MOUNT must be an absolute path other than /" ;;
esac
case $DEST in
    /*) ;;
    *) fail "MEALIE_COPY_DEST must be an absolute path" ;;
esac
case $KEEP in
    '' | 0* | *[!0-9]*) fail "MEALIE_COPY_KEEP must be a positive whole number" ;;
esac
[ -d "$SOURCE" ] && [ -r "$SOURCE" ] && [ -x "$SOURCE" ] || fail "cannot read the source directory $SOURCE"

# One run at a time per source, even for several destinations: lock the source directory itself (no lock file).
exec 9<"$SOURCE"
flock -w 3600 9 || fail "another copy from $SOURCE is still running after an hour"

check_mount
cd -P "$DEST" 2>/dev/null || fail "$DEST does not exist; it is never created here (deployment/README.md)"
check_dest
owner=$(stat -c %u .) && mode=$(stat -c %a .) || fail "cannot read the owner and mode of $DEST"
[ "$owner" = "$(id -u)" ] || fail "$DEST is owned by uid $owner, not by uid $(id -u)"
case $mode in
    *00) ;;
    *) fail "$DEST has mode $mode; it must be private (700)" ;;
esac

# Partial files can only be left by an interrupted run; this run holds the lock.
for stale in .mealie-*.partial; do
    if [ -e "$stale" ] || [ -L "$stale" ]; then
        rm -f -- "$stale" || fail "cannot remove the stale partial file $DEST/$stale"
    fi
done

sources=$(archives "$SOURCE")
[ -n "$sources" ] || fail "no finished archives in $SOURCE"
# Only archives among the newest $KEEP of source and destination together are copied, newest first, so an
# archive pruned here is not copied again while backup.sh still keeps it.
window=$({
    printf '%s\n' "$sources"
    copies
} | sort -ru | head -n "$KEEP")

copied=0
present=0
failed=0
for name in $window; do
    case $NL$sources$NL in
        *"$NL$name$NL"*) ;;
        *) continue ;;
    esac
    if publish "$name"; then
        case $result in
            copied) copied=$((copied + 1)) ;;
            *) present=$((present + 1)) ;;
        esac
    else
        failed=$((failed + 1))
    fi
done
if ! sync -- .; then
    error "cannot flush $DEST"
    failed=$((failed + 1))
fi
if [ "$failed" -gt 0 ]; then
    error "$failed problem(s); copied $copied; nothing pruned, the next run retries"
    exit 1
fi

# Delete only from the disk verified at the start, if it is still the one mounted.
check_mount
check_dest
pruned=0
for old in $(copies | tail -n +"$((KEEP + 1))"); do
    rm -f -- "$old" "$old.sha256" || fail "cannot prune $DEST/$old"
    pruned=$((pruned + 1))
done
# Checksum files whose archive is gone (an interrupted publish or prune).
for sum in mealie-*.tar.gz.sha256; do
    name=${sum%.sha256}
    if is_archive "$name" && [ -f "$sum" ] && [ ! -e "$name" ] && [ ! -L "$name" ]; then
        rm -f -- "$sum" || fail "cannot remove $DEST/$sum"
    fi
done
log "ok: copied $copied, already present $present, pruned $pruned; kept $(copies | wc -l), newest $(copies | head -n 1)"
