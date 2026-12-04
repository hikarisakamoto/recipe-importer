#!/bin/sh
# Copy the finished nightly archives of backup.sh to a private directory on an external disk.
# Runs from its own cron line; it never stops services or changes the source archives. Setup, settings and
# restore: deployment/README.md ("Copy to an external disk").
#
# It writes only into an existing private directory on the filesystem mounted at the exact mountpoint with the
# expected UUID, which must differ from / and from the source. It never creates that directory and works from
# inside it with relative paths, so a disk that disappears cannot redirect writes to the root disk. A copy is
# published (renamed from a private partial file on the same disk) only after its SHA-256 matches the source and
# the archive reads back. Every run reads each kept copy back from the disk and checks its SHA-256 before
# anything is pruned, and prunes only at the end of a run in which everything succeeded.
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

# Copies in the destination (the working directory): archives with a checksum file, newest first. They count as
# kept copies only after check_copy.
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

# File $1 belongs to this user.
mine() {
    case $(stat -c %u:%a -- "$1" 2>/dev/null) in
        "$me":*) return 0 ;;
    esac
    return 1
}

# File $1 is a regular file (not a symlink) of this user without group or other permissions. With POSIX ACLs the
# group digit is the ACL mask, so this also rules out access through named ACL entries.
private() {
    if [ -L "$1" ] || [ ! -f "$1" ]; then
        return 1
    fi
    case $(stat -c %u:%a -- "$1" 2>/dev/null) in
        "$me":*00) return 0 ;;
    esac
    return 1
}

# Create the empty private file $1 (removing any old one). A default ACL on the directory overrides the umask,
# so set the mode explicitly before any data goes in.
create_private() {
    rm -f -- "$1" && true >"$1" && chmod 600 -- "$1"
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

# File $1, as read back from the disk, has SHA-256 $2.
same() {
    # Written pages are clean once flushed: drop them (best effort) so the hash reads the disk, not the cache.
    dd if="$1" iflag=nocache count=0 status=none 2>/dev/null || :
    got=$(sha256 "$1") && [ "$got" = "$2" ]
}

# File $1 read back from the disk has SHA-256 $2 and is a readable gzip tar archive.
verify() {
    if ! same "$1" "$2"; then
        error "$1: SHA-256 differs from the source"
        return 1
    fi
    if ! tar -tzf "$1" >/dev/null; then
        error "$1: not a readable gzip tar archive"
        return 1
    fi
}

# The SHA-256 in the checksum file of archive $1, which must be exactly "<64 lowercase hex>  <archive name>\n".
stored_sum() {
    line=$(cat -- "$1.sha256") || return 1
    digest=${line%%  *}
    case $digest in
        *[!0-9a-f]*) return 1 ;;
    esac
    [ "${#digest}" -eq 64 ] && [ "$line" = "$digest  $1" ] || return 1
    [ "$(stat -c %s -- "$1.sha256")" -eq $((64 + 2 + ${#1} + 1)) ] || return 1
    printf '%s\n' "$digest"
}

# Publish the private checksum file of archive $1 (SHA-256 $2) in `sha256sum -c` format.
write_sum() {
    tmp=.$1.sha256.partial
    if create_private "$tmp" && printf '%s  %s\n' "$2" "$1" >"$tmp" && sync -- "$tmp" &&
        mv -f -- "$tmp" "$1.sha256"; then
        return 0
    fi
    rm -f -- "$tmp"
    error "cannot write $1.sha256"
    return 1
}

# Archive $1 and its checksum file are already in the destination. They count as a kept copy only if both are
# private files of this user, the checksum file is well formed and matches the source's SHA-256 $2 if the source
# still has the archive, and the archive read back from the disk matches it.
check_copy() {
    if ! private "$1" || ! private "$1.sha256"; then
        error "$DEST/$1 or its checksum file is not a private regular file of uid $me; left untouched"
        return 1
    fi
    if ! digest=$(stored_sum "$1"); then
        error "$DEST/$1.sha256 is malformed; left untouched"
        return 1
    fi
    if [ -n "${2:-}" ] && [ "$digest" != "$2" ]; then
        error "$DEST/$1.sha256 does not match the source; left untouched"
        return 1
    fi
    if ! same "$1" "$digest"; then
        error "$DEST/$1 does not match its checksum (damaged on the disk?); left untouched"
        return 1
    fi
}

# Archive $1 is in the destination without a checksum file (e.g. copied by hand): adopt it only if it is a private
# file of this user and fully verifies against the source's SHA-256 $2.
adopt() {
    if ! private "$1"; then
        error "$DEST/$1 is not a private regular file of uid $me; left untouched"
        return 1
    fi
    if verify "$1" "$2" && write_sum "$1" "$2"; then
        return 0
    fi
    error "$DEST/$1 does not match the source; left untouched"
    return 1
}

# Copy source archive $1 to the destination, or check the copy already there. Sets result.
publish() {
    src=$SOURCE/$1
    part=.$1.partial
    if [ ! -f "$src" ] || [ -L "$src" ]; then
        error "$src is no longer a regular file"
        return 1
    fi
    if ! hash=$(sha256 "$src"); then
        error "cannot read $src"
        return 1
    fi
    if [ -e "$1" ] || [ -L "$1" ]; then
        if [ -e "$1.sha256" ] || [ -L "$1.sha256" ]; then
            check_copy "$1" "$hash" || return 1
        else
            adopt "$1" "$hash" || return 1
        fi
        result=verified
        return 0
    fi
    if ! { create_private "$part" && cp -- "$src" "$part" && sync -- "$part"; }; then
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
me=$(id -u)

# One run at a time per source, even for several destinations: lock the source directory itself (no lock file).
exec 9<"$SOURCE"
flock -w 3600 9 || fail "another copy from $SOURCE is still running after an hour"

check_mount
cd -P "$DEST" 2>/dev/null || fail "$DEST does not exist; it is never created here (deployment/README.md)"
check_dest
case $(stat -c %u:%a .) in
    "$me":*00) ;;
    *) fail "$DEST must be a private (700) directory of uid $me" ;;
esac

# Partial files can only be left by an interrupted run; this run holds the lock.
for stale in .mealie-*.partial; do
    if [ -e "$stale" ] || [ -L "$stale" ]; then
        mine "$stale" || fail "$DEST/$stale is not a file of uid $me; left untouched"
        rm -f -- "$stale" || fail "cannot remove the stale partial file $DEST/$stale"
    fi
done

sources=$(archives "$SOURCE")
[ -n "$sources" ] || fail "no finished archives in $SOURCE"
# The kept copies: the newest $KEEP of source and destination together, newest first. Only these are copied, so
# an archive pruned here is not copied again while backup.sh still keeps it.
window=$({
    printf '%s\n' "$sources"
    copies
} | sort -ru | head -n "$KEEP")

# Every kept copy is verified in this run: a new copy when it is published, an existing one by reading it back.
copied=0
verified=0
failed=0
for name in $window; do
    case $NL$sources$NL in
        *"$NL$name$NL"*)
            if publish "$name"; then
                case $result in
                    copied) copied=$((copied + 1)) ;;
                    *) verified=$((verified + 1)) ;;
                esac
            else
                failed=$((failed + 1))
            fi
            ;;
        *)
            # No longer in the source: its checksum file is the only reference.
            if check_copy "$name"; then
                verified=$((verified + 1))
            else
                failed=$((failed + 1))
            fi
            ;;
    esac
done
if ! sync -- .; then
    error "cannot flush $DEST"
    failed=$((failed + 1))
fi
if [ "$failed" -gt 0 ]; then
    error "$failed problem(s); copied $copied; nothing pruned, the next run retries"
    exit 1
fi

# Delete only from the disk verified at the start, if it is still the one mounted, and only this user's files.
check_mount
check_dest
pruned=0
for old in $(copies); do
    case $NL$window$NL in
        *"$NL$old$NL"*) continue ;;
    esac
    if mine "$old" && mine "$old.sha256"; then
        rm -f -- "$old" "$old.sha256" || fail "cannot prune $DEST/$old"
        pruned=$((pruned + 1))
    else
        error "$DEST/$old or its checksum file is not a file of uid $me; not pruned"
        failed=$((failed + 1))
    fi
done
# Checksum files whose archive is gone (an interrupted publish or prune).
for sum in mealie-*.tar.gz.sha256; do
    name=${sum%.sha256}
    if is_archive "$name" && [ -f "$sum" ] && [ ! -L "$sum" ] && [ ! -e "$name" ] && [ ! -L "$name" ] &&
        mine "$sum"; then
        rm -f -- "$sum" || fail "cannot remove $DEST/$sum"
    fi
done
[ "$failed" -eq 0 ] || fail "$failed old copy(ies) not pruned"
log "ok: copied $copied, verified $verified, pruned $pruned; kept $(copies | wc -l), newest $(copies | head -n 1)"
