"""deployment/backup-copy.sh with synthetic archives and a fake findmnt: no real disk, mount or backup archive."""

import fcntl
import hashlib
import io
import os
import shutil
import subprocess
import sys
import tarfile
import time
from pathlib import Path

import pytest

SCRIPT = Path(__file__).resolve().parents[1] / "deployment" / "backup-copy.sh"
UUID = "0f0e0d0c-0b0a-4908-8706-050403020100"
TOOLS = ("sh", "flock", "sha256sum", "tar", "gzip", "stat", "dd", "sync", "cp", "mv", "sort")

pytestmark = pytest.mark.skipif(
    sys.platform != "linux" or any(shutil.which(tool) is None for tool in TOOLS),
    reason="needs Linux with coreutils, util-linux flock, tar and gzip",
)

# Reports $FAKE_MOUNT as mounted (UUID $FAKE_UUID) while the file $FAKE_MOUNTED exists. Its device is the real
# one of that directory unless $FAKE_MOUNT_DEV says otherwise; / and the source report $FAKE_ROOT_DEV and
# $FAKE_SOURCE_DEV. Like findmnt, a trailing slash on --mountpoint is canonicalised away.
FAKE_FINDMNT = r"""#!/bin/sh
column= mountpoint= target=
while [ "$#" -gt 0 ]; do
    case $1 in
        -o) column=$2; shift ;;
        --mountpoint) mountpoint=$2; shift ;;
        --target) target=$2; shift ;;
    esac
    shift
done
mounted=
[ -e "$FAKE_MOUNTED" ] && mounted=1
if [ -n "$mountpoint" ]; then
    path=$mountpoint
    [ "$path" = / ] || path=${path%/}
elif [ -n "$mounted" ] && case $target in "$FAKE_MOUNT"|"$FAKE_MOUNT"/*) true ;; *) false ;; esac; then
    path=$FAKE_MOUNT
else
    path=source
fi
if [ "$path" = / ]; then
    set -- / root-uuid "$FAKE_ROOT_DEV"
elif [ "$path" = source ]; then
    set -- /srv source-uuid "$FAKE_SOURCE_DEV"
elif [ -n "$mounted" ] && [ "$path" = "$FAKE_MOUNT" ]; then
    set -- "$FAKE_MOUNT" "$FAKE_UUID" "${FAKE_MOUNT_DEV:-$(stat -c %Hd:%Ld "$FAKE_MOUNT")}"
else
    exit 1
fi
case $column in
    TARGET) echo "$1" ;;
    UUID) echo "$2" ;;
    MAJ:MIN) echo "$3" ;;
    *) exit 2 ;;
esac
"""


def stamp(day: int) -> str:
    return f"mealie-202612{day:02d}T031700Z.tar.gz"


def gzip_tar(payload: bytes) -> bytes:
    buffer = io.BytesIO()
    with tarfile.open(fileobj=buffer, mode="w:gz") as tar:
        info = tarfile.TarInfo("data/synthetic.txt")
        info.size = len(payload)
        tar.addfile(info, io.BytesIO(payload))
    return buffer.getvalue()


def digest(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def damage(path: Path) -> None:
    """Flip one byte in the middle: same length, different content."""
    data = bytearray(path.read_bytes())
    data[len(data) // 2] ^= 0xFF
    path.write_bytes(bytes(data))


def without(files: dict[str, bytes], day: int) -> dict[str, bytes]:
    return {name: data for name, data in files.items() if not name.startswith(stamp(day))}


def listing(directory: Path) -> dict[str, bytes]:
    return {path.name: path.read_bytes() for path in sorted(directory.iterdir())}


def write_file(path: Path, data: bytes) -> Path:
    path.write_bytes(data)
    path.chmod(0o600)
    return path


class Rig:
    """A source directory, a pretend mountpoint with a private destination inside, and the script's environment."""

    def __init__(self, tmp_path: Path):
        base = tmp_path.resolve()
        self.source = base / "source"
        self.mount = base / "disk"
        self.dest = self.mount / "recipe-backups"
        self.bin = base / "bin"
        self.mounted = base / "mounted"
        for directory in (self.source, self.mount, self.dest, self.bin):
            directory.mkdir()
        self.source.chmod(0o700)
        self.dest.chmod(0o700)
        self.mounted.touch()
        self.fake("findmnt", FAKE_FINDMNT)
        self.env = {
            "PATH": f"{self.bin}:{os.environ['PATH']}",
            "HOME": str(base),
            "MEALIE_COPY_SOURCE": str(self.source),
            "MEALIE_COPY_MOUNT": str(self.mount),
            "MEALIE_COPY_UUID": UUID,
            "MEALIE_COPY_DEST": str(self.dest),
            "FAKE_MOUNT": str(self.mount),
            "FAKE_UUID": UUID,
            "FAKE_MOUNTED": str(self.mounted),
            "FAKE_ROOT_DEV": "fake:root",
            "FAKE_SOURCE_DEV": "fake:source",
        }

    def fake(self, name: str, body: str) -> None:
        path = self.bin / name
        path.write_text(body)
        path.chmod(0o755)

    def foreign(self, *names: str) -> None:
        """Make stat report the named destination files as owned by another user (uid 4242)."""
        stat = shutil.which("stat")
        self.fake(
            "stat",
            '#!/bin/sh\n'
            'if [ "$1" = -c ] && [ "$2" = %u:%a ]; then\n'
            '    eval "last=\\${$#}"\n'
            f'    case ${{last##*/}} in {"|".join(names)}) echo 4242:600; exit 0 ;; esac\n'
            'fi\n'
            f'exec "{stat}" "$@"\n',
        )

    def archive(self, day: int, payload: bytes | None = None) -> bytes:
        data = gzip_tar(payload or f"synthetic day {day}".encode())
        write_file(self.source / stamp(day), data)
        return data

    def seed_copy(self, day: int) -> bytes:
        """A copy as an earlier run left it: the archive and its checksum file."""
        data = gzip_tar(f"older synthetic day {day}".encode())
        write_file(self.dest / stamp(day), data)
        write_file(self.dest / f"{stamp(day)}.sha256", f"{digest(data)}  {stamp(day)}\n".encode())
        return data

    def run(self, **env: str | None) -> subprocess.CompletedProcess:
        merged = {**self.env, **env}
        merged = {key: value for key, value in merged.items() if value is not None}
        return subprocess.run(
            ["sh", str(SCRIPT)], env=merged, capture_output=True, text=True, timeout=60, check=False
        )

    def real_dev(self) -> str:
        return subprocess.run(
            ["stat", "-c", "%Hd:%Ld", str(self.dest)], capture_output=True, text=True, check=True
        ).stdout.strip()


@pytest.fixture
def rig(tmp_path):
    return Rig(tmp_path)


def assert_ok(result: subprocess.CompletedProcess, summary: str) -> None:
    assert result.returncode == 0, result.stderr
    assert result.stderr == ""
    assert f"backup-copy ok: {summary}" in result.stdout


def assert_failed(result: subprocess.CompletedProcess, message: str) -> None:
    assert result.returncode == 1
    assert "backup-copy error: " in result.stderr
    assert message in result.stderr
    assert "backup-copy ok" not in result.stdout


def test_copies_finished_archives_privately_with_checksums(rig):
    data = {day: rig.archive(day) for day in (1, 2, 3)}
    # Not finished archives: backup.sh's partial file, other names, a symlink and the log.
    write_file(rig.source / f"{stamp(4)}.partial", b"incomplete")
    write_file(rig.source / "mealie-latest.tar.gz", gzip_tar(b"x"))
    write_file(rig.source / "backup.log", b"log")
    (rig.source / stamp(5)).symlink_to(rig.source / stamp(3))
    before = listing(rig.source)

    result = rig.run()

    assert_ok(result, f"copied 3, verified 0, pruned 0; kept 3, newest {stamp(3)}")
    expected = {}
    for day, content in data.items():
        expected[stamp(day)] = content
        expected[f"{stamp(day)}.sha256"] = f"{digest(content)}  {stamp(day)}\n".encode()
    assert listing(rig.dest) == expected
    assert all((path.stat().st_mode & 0o777) == 0o600 for path in rig.dest.iterdir())
    assert listing(rig.source) == before
    check = subprocess.run(
        ["sha256sum", "-c", f"{stamp(1)}.sha256"], cwd=rig.dest, capture_output=True, text=True, check=False
    )
    assert check.returncode == 0, check.stdout + check.stderr


def test_second_run_recognizes_copies_without_rewriting(rig):
    for day in (1, 2):
        rig.archive(day)
    assert_ok(rig.run(), "copied 2")
    before = {path.name: path.stat().st_ino for path in rig.dest.iterdir()}

    assert_ok(rig.run(), f"copied 0, verified 2, pruned 0; kept 2, newest {stamp(2)}")

    assert {path.name: path.stat().st_ino for path in rig.dest.iterdir()} == before


def test_keeps_newest_copies_and_does_not_copy_pruned_ones_again(rig):
    for day in range(1, 6):
        rig.archive(day)

    assert_ok(rig.run(MEALIE_COPY_KEEP="3"), f"copied 3, verified 0, pruned 0; kept 3, newest {stamp(5)}")
    assert sorted(rig.dest.glob("mealie-*.tar.gz")) == [rig.dest / stamp(day) for day in (3, 4, 5)]

    rig.archive(6)  # the next nightly archive; backup.sh still keeps days 1-5
    assert_ok(rig.run(MEALIE_COPY_KEEP="3"), f"copied 1, verified 2, pruned 1; kept 3, newest {stamp(6)}")
    assert sorted(path.name for path in rig.dest.iterdir()) == sorted(
        name for day in (4, 5, 6) for name in (stamp(day), f"{stamp(day)}.sha256")
    )

    assert_ok(rig.run(MEALIE_COPY_KEEP="3"), "copied 0, verified 3, pruned 0; kept 3")


def test_catches_up_after_the_disk_was_absent(rig):
    rig.archive(1)
    assert_ok(rig.run(), "copied 1")
    rig.mounted.unlink()
    rig.archive(2)
    assert_failed(rig.run(), "nothing is mounted at")
    rig.archive(3)
    rig.mounted.touch()

    assert_ok(rig.run(), f"copied 2, verified 1, pruned 0; kept 3, newest {stamp(3)}")


def wrong_uuid(rig):
    return {"FAKE_UUID": "11111111-2222-4333-8444-555555555555"}, "has UUID '11111111-2222"


def disk_absent(rig):
    rig.mounted.unlink()
    return {}, "nothing is mounted at"


def inexact_mountpoint(rig):
    return {"MEALIE_COPY_MOUNT": f"{rig.mount}/"}, "is not exactly the mountpoint"


def dest_on_root_filesystem(rig):
    return {"FAKE_ROOT_DEV": rig.real_dev()}, "is on the root filesystem"


def source_on_backup_filesystem(rig):
    return {"FAKE_SOURCE_DEV": rig.real_dev()}, "is on the same filesystem as"


def dest_not_on_mounted_filesystem(rig):
    # The mountpoint reports another device than the directory really is on, as after an unplugged disk.
    return {"FAKE_MOUNT_DEV": "fake:disk"}, "is not on the filesystem mounted at"


def dest_outside_mount(rig):
    other = rig.mount.parent / "elsewhere"
    other.mkdir(mode=0o700)
    return {"MEALIE_COPY_DEST": str(other)}, "which is not inside"


def dest_through_symlink_outside_mount(rig):
    other = rig.mount.parent / "elsewhere"
    other.mkdir(mode=0o700)
    (rig.mount / "link").symlink_to(other)
    return {"MEALIE_COPY_DEST": str(rig.mount / "link")}, "which is not inside"


def dest_is_mountpoint(rig):
    return {"MEALIE_COPY_DEST": str(rig.mount)}, "which is not inside"


def dest_missing(rig):
    return {"MEALIE_COPY_DEST": str(rig.mount / "missing")}, "does not exist; it is never created"


def dest_not_private(rig):
    rig.dest.chmod(0o750)
    return {}, "must be a private (700) directory of uid"


def dest_owned_by_another_user(rig):
    rig.fake("id", "#!/bin/sh\necho 4242\n")
    return {}, "must be a private (700) directory of uid 4242"


def setting_missing(rig):
    return {"MEALIE_COPY_UUID": None}, "set MEALIE_COPY_SOURCE"


def relative_source(rig):
    return {"MEALIE_COPY_SOURCE": "source"}, "must be an absolute path"


@pytest.mark.parametrize("keep", ["0", "014", "x", "-1"])
def test_rejects_invalid_retention(rig, keep):
    rig.archive(1)
    assert_failed(rig.run(MEALIE_COPY_KEEP=keep), "MEALIE_COPY_KEEP must be a positive whole number")
    assert listing(rig.dest) == {}


@pytest.mark.parametrize(
    "setup",
    [
        wrong_uuid,
        disk_absent,
        inexact_mountpoint,
        dest_on_root_filesystem,
        source_on_backup_filesystem,
        dest_not_on_mounted_filesystem,
        dest_outside_mount,
        dest_through_symlink_outside_mount,
        dest_is_mountpoint,
        dest_missing,
        dest_not_private,
        dest_owned_by_another_user,
        setting_missing,
        relative_source,
    ],
)
def test_refuses_unverified_destination_without_copying_or_pruning(rig, setup):
    for day in (1, 2, 3, 4):
        rig.seed_copy(day)
    rig.archive(9)
    seeded = listing(rig.dest)
    env, message = setup(rig)

    assert_failed(rig.run(MEALIE_COPY_KEEP="2", **env), message)

    assert listing(rig.dest) == seeded
    assert {path.name for path in rig.mount.iterdir()} <= {"recipe-backups", "link"}  # nothing created
    elsewhere = rig.mount.parent / "elsewhere"
    assert not elsewhere.exists() or not any(elsewhere.iterdir())


def test_unreadable_archive_is_not_published_and_nothing_is_pruned(rig):
    for day in (1, 2, 3):
        rig.seed_copy(day)
    rig.archive(8)
    write_file(rig.source / stamp(9), b"not a gzip archive")

    result = rig.run(MEALIE_COPY_KEEP="2")

    assert_failed(result, f"{stamp(9)} failed verification and was not published")
    assert "not a readable gzip tar archive" in result.stderr
    assert sorted(path.name for path in rig.dest.glob("mealie-*.tar.gz")) == [stamp(day) for day in (1, 2, 3, 8)]
    assert not list(rig.dest.glob(".*"))

    rig.archive(9)  # a good archive under that name: the next run catches up and only then prunes
    assert_ok(rig.run(MEALIE_COPY_KEEP="2"), f"copied 1, verified 1, pruned 3; kept 2, newest {stamp(9)}")
    assert sorted(path.name for path in rig.dest.iterdir()) == sorted(
        name for day in (8, 9) for name in (stamp(day), f"{stamp(day)}.sha256")
    )


def test_copy_that_differs_from_the_source_is_not_published(rig):
    cp = shutil.which("cp")
    rig.fake("cp", f'#!/bin/sh\n"{cp}" "$@" || exit\neval "last=\\${{$#}}"\nprintf x >>"$last"\n')
    rig.seed_copy(1)
    rig.archive(5)
    seeded = listing(rig.dest)

    result = rig.run(MEALIE_COPY_KEEP="1")

    assert_failed(result, "SHA-256 differs from the source")
    assert f"{stamp(5)} failed verification and was not published" in result.stderr
    assert listing(rig.dest) == seeded


def test_disk_removed_during_the_run_prevents_pruning(rig):
    tar = shutil.which("tar")
    rig.fake("tar", f'#!/bin/sh\nrm -f "$FAKE_MOUNTED"\nexec "{tar}" "$@"\n')
    for day in (1, 2):
        rig.seed_copy(day)
    rig.archive(5)

    assert_failed(rig.run(MEALIE_COPY_KEEP="1"), "nothing is mounted at")

    assert (rig.dest / stamp(1)).exists() and (rig.dest / stamp(2)).exists()


def test_existing_identical_copy_without_checksum_is_adopted(rig):
    data = rig.archive(1)
    write_file(rig.dest / stamp(1), data)
    inode = (rig.dest / stamp(1)).stat().st_ino

    assert_ok(rig.run(), "copied 0, verified 1")

    assert (rig.dest / stamp(1)).stat().st_ino == inode
    assert (rig.dest / f"{stamp(1)}.sha256").read_text() == f"{digest(data)}  {stamp(1)}\n"


@pytest.mark.parametrize("kind", ["different content", "wrong checksum file", "symlink"])
def test_existing_copy_that_does_not_match_is_left_untouched(rig, kind):
    for day in (1, 2, 3):
        rig.seed_copy(day)
    data = rig.archive(5)
    target = rig.dest / stamp(5)
    if kind == "different content":
        write_file(target, gzip_tar(b"something else"))
    elif kind == "wrong checksum file":
        write_file(target, data)
        write_file(rig.dest / f"{stamp(5)}.sha256", f"{'0' * 64}  {stamp(5)}\n".encode())
    else:
        target.symlink_to(rig.source / stamp(5))
    seeded = {path.name: os.readlink(path) if path.is_symlink() else path.read_bytes() for path in rig.dest.iterdir()}

    result = rig.run(MEALIE_COPY_KEEP="1")

    assert_failed(result, "left untouched")
    assert {
        path.name: os.readlink(path) if path.is_symlink() else path.read_bytes() for path in rig.dest.iterdir()
    } == seeded


def test_removes_stale_partial_files_and_orphaned_checksums_only(rig):
    rig.archive(2)
    write_file(rig.dest / f".{stamp(2)}.partial", b"interrupted copy")
    write_file(rig.dest / f".{stamp(2)}.sha256.partial", b"interrupted checksum")
    write_file(rig.dest / f"{stamp(1)}.sha256", b"checksum without its archive")
    write_file(rig.dest / "notes.txt", b"not ours")

    assert_ok(rig.run(), "copied 1")

    assert sorted(path.name for path in rig.dest.iterdir()) == sorted(
        [stamp(2), f"{stamp(2)}.sha256", "notes.txt"]
    )


def test_runs_are_serialized(rig):
    rig.archive(1)
    lock = os.open(rig.source, os.O_RDONLY)
    try:
        fcntl.flock(lock, fcntl.LOCK_EX)
        process = subprocess.Popen(
            ["sh", str(SCRIPT)], env=rig.env, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True
        )
        time.sleep(1)
        assert process.poll() is None
        assert listing(rig.dest) == {}
    finally:
        os.close(lock)
    stdout, stderr = process.communicate(timeout=60)
    assert process.returncode == 0, stderr
    assert "copied 1" in stdout


def test_copies_no_longer_in_the_source_are_read_back_before_pruning(rig):
    for day in (1, 2, 3):
        rig.seed_copy(day)
    rig.archive(4)

    assert_ok(rig.run(MEALIE_COPY_KEEP="3"), f"copied 1, verified 2, pruned 1; kept 3, newest {stamp(4)}")

    assert sorted(path.name for path in rig.dest.glob("mealie-*.tar.gz")) == [stamp(day) for day in (2, 3, 4)]


def test_same_length_damage_to_a_copy_still_in_the_source_prevents_pruning(rig):
    for day in (1, 2, 3):
        rig.archive(day)
    assert_ok(rig.run(MEALIE_COPY_KEEP="3"), "copied 3")
    damage(rig.dest / stamp(2))
    damaged = listing(rig.dest)
    rig.archive(4)  # day 1 is due for pruning

    result = rig.run(MEALIE_COPY_KEEP="3")

    assert_failed(result, f"{stamp(2)} does not match its checksum (damaged on the disk?); left untouched")
    assert "nothing pruned" in result.stderr
    after = listing(rig.dest)
    assert without(after, 4) == damaged
    assert stamp(4) in after


def test_same_length_damage_to_a_copy_only_on_the_disk_prevents_pruning(rig):
    for day in (1, 2, 3):
        rig.seed_copy(day)
    damage(rig.dest / stamp(3))
    seeded = listing(rig.dest)
    rig.archive(4)

    result = rig.run(MEALIE_COPY_KEEP="3")

    assert_failed(result, f"{stamp(3)} does not match its checksum (damaged on the disk?); left untouched")
    after = listing(rig.dest)
    assert without(after, 4) == seeded
    assert stamp(4) in after


@pytest.mark.parametrize(
    "content",
    [
        "{digest_upper}  {name}\n",
        "{digest}  {name}\n\n",
        "{digest}  {name}",
        "{digest} {name}\n",
        "{digest} *{name}\n",
        "{digest}  {other}\n",
        "{digest}  {name}\n{digest}  {name}\n",
        "{short}  {name}\n",
        "",
    ],
    ids=[
        "uppercase", "blank line", "no newline", "one space", "binary mode", "other name", "two lines", "short", "empty"
    ],
)
def test_malformed_checksum_file_prevents_pruning(rig, content):
    rig.seed_copy(1)
    data = rig.seed_copy(2)
    value = digest(data)
    sum_file = rig.dest / f"{stamp(2)}.sha256"
    sum_file.write_text(
        content.format(digest=value, digest_upper=value.upper(), short=value[:-1], name=stamp(2), other=stamp(7))
    )
    seeded = listing(rig.dest)
    rig.archive(5)

    result = rig.run(MEALIE_COPY_KEEP="2")

    assert_failed(result, f"{stamp(2)}.sha256 is malformed; left untouched")
    assert without(listing(rig.dest), 5) == seeded


@pytest.mark.parametrize("in_source", [False, True], ids=["only on the disk", "also in the source"])
@pytest.mark.parametrize("kind", ["group-readable copy", "other-readable checksum", "foreign copy", "foreign checksum"])
def test_copy_that_is_not_private_and_ours_prevents_pruning(rig, kind, in_source):
    rig.seed_copy(1)
    data = rig.seed_copy(2)
    if in_source:
        write_file(rig.source / stamp(2), data)
    if kind == "group-readable copy":
        (rig.dest / stamp(2)).chmod(0o640)
    elif kind == "other-readable checksum":
        (rig.dest / f"{stamp(2)}.sha256").chmod(0o604)
    elif kind == "foreign copy":
        rig.foreign(stamp(2))
    else:
        rig.foreign(f"{stamp(2)}.sha256")
    seeded = {path.name: (path.read_bytes(), path.stat().st_mode) for path in rig.dest.iterdir()}
    rig.archive(5)

    result = rig.run(MEALIE_COPY_KEEP="2")

    assert_failed(result, "or its checksum file is not a private regular file of uid")
    after = {path.name: (path.read_bytes(), path.stat().st_mode) for path in rig.dest.iterdir()}
    assert {name: value for name, value in after.items() if not name.startswith(stamp(5))} == seeded


def test_old_copy_of_another_user_is_not_pruned(rig):
    rig.seed_copy(1)
    rig.seed_copy(2)
    rig.archive(5)
    rig.archive(6)
    rig.foreign(stamp(1))

    result = rig.run(MEALIE_COPY_KEEP="2")

    assert_failed(result, f"{stamp(1)} or its checksum file is not a file of uid")
    assert sorted(path.name for path in rig.dest.glob("mealie-*.tar.gz")) == [stamp(day) for day in (1, 5, 6)]


def test_new_files_are_private_even_with_a_default_acl(rig):
    setfacl = shutil.which("setfacl")
    if setfacl is None or subprocess.run([setfacl, "-d", "-m", "o::rwx", str(rig.dest)], check=False).returncode:
        pytest.skip("needs setfacl and a filesystem with POSIX ACLs")
    rig.archive(1)
    write_file(rig.dest / stamp(2), rig.archive(2))  # adopted: gets a new checksum file

    assert_ok(rig.run(), "copied 1, verified 1")

    assert {path.name: path.stat().st_mode & 0o777 for path in rig.dest.iterdir()} == {
        name: 0o600 for day in (1, 2) for name in (stamp(day), f"{stamp(day)}.sha256")
    }
