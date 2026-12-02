"""Per-import work directories under the managed work root, and their cleanup (docs/PROJECT.md §11).

Each import runs in its own directory ``<work root>/import-<UTC time>-<label>-<random>/`` (mode 0700), created by
``work_dir()``. The marker file ``.recipe-import`` inside it says that the importer created it, and the import holds
an exclusive ``flock`` on the marker until it ends. The kernel drops that lock when the process dies, so
``is_active()`` tells a running import from one that a crash left behind.

When the block ends normally the directory is removed. When it ends with an exception, ``recipe.json``,
``cover.png`` and the step pictures ``step-<n>.webp`` stay, with the marker, so publishing can be retried without
inference (docs/ARCHITECTURE.md §3 step 10).
Everything else (video, audio, frames) is removed, and without a ``recipe.json`` the whole directory goes.
``keep_artifacts`` keeps everything for debugging (``--keep-artifacts``). ``reopen_work_dir()`` holds such a
directory again for a publish retry (``recipe publish``) and removes it once the retry has succeeded.

Directories left behind (kept for a retry or for debugging, or abandoned by a crash) expire a retention period after
their creation time, which is part of their name. ``clean_up()`` (``recipe cleanup``) removes expired ones that no
import holds. The marker is removed last, so a directory whose removal fails stays recognisable for the next cleanup.

Safety (the work root is user-configurable): deletion only touches directories directly inside the work root that
are named ``import-*``, belong to the current user and carry a valid marker. The root itself is never removed and
symbolic links are never followed. The root's own path is configuration: it is resolved once. Everything inside it is
opened relative to the root's file descriptor with ``O_NOFOLLOW``, and links inside a work directory are unlinked.
"""

from __future__ import annotations

import errno
import fcntl
import os
import re
import secrets
import shutil
import stat
from collections.abc import Iterator
from contextlib import ExitStack, contextmanager, suppress
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from enum import StrEnum
from pathlib import Path

DIR_PREFIX = "import-"
MARKER_NAME = ".recipe-import"
MARKER_TEXT = b"recipe-importer work directory\n"
RECIPE_FILE = "recipe.json"
COVER_FILE = "cover.png"
STEP_IMAGE_FILE = re.compile(r"step-([1-9][0-9]{0,2})\.webp")  # a step picture (media.write_step_images), by number

_TIME_FORMAT = "%Y%m%dT%H%M%SZ"
_CREATED = re.compile(re.escape(DIR_PREFIX) + r"([0-9]{8}T[0-9]{6}Z)-")
_LABEL = re.compile(r"[A-Za-z0-9_-]{1,64}")
_DIR_FLAGS = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC
_NEW_MARKER_FLAGS = os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW | os.O_CLOEXEC
# O_NONBLOCK: opening a FIFO planted under the marker's name must not hang.
_READ_MARKER_FLAGS = os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CLOEXEC


class WorkDirError(Exception):
    """An import directory cannot be created or removed, or a path is refused as not being one."""


@dataclass(frozen=True)
class WorkDir:
    path: Path

    @property
    def recipe_file(self) -> Path:
        """Where the validated recipe goes; kept for a publish retry if the import fails."""
        return self.path / RECIPE_FILE

    @property
    def cover_file(self) -> Path:
        """Where the cover goes (``media.write_cover()``); kept with ``recipe_file`` if the import fails."""
        return self.path / COVER_FILE


@contextmanager
def work_dir(root: Path, label: str | None = None, *, keep_artifacts: bool = False) -> Iterator[WorkDir]:
    """Create a new import directory under ``root``, hold it for the block, and clean it up afterwards.

    ``root`` must be absolute; it is created with mode 0700 if missing. ``label`` (e.g. the video id) makes the
    directory recognisable. An exception leaving the block is the import's failure: it propagates unchanged, with a
    note if cleanup failed too. A failed cleanup after a successful block raises WorkDirError. After the block,
    ``path.exists()`` says whether anything was kept.
    """
    if label is not None and not _LABEL.fullmatch(label):
        raise ValueError("label must be 1-64 characters from A-Z, a-z, 0-9, '_' and '-'")
    name = f"{DIR_PREFIX}{datetime.now(UTC):{_TIME_FORMAT}}-{label + '-' if label else ''}{secrets.token_hex(4)}"
    with ExitStack() as fds:  # closed last: the marker (releasing the lock) after cleanup has finished
        root_real, root_fd = _open_root(fds, root, create=True)
        try:
            work_fd = _create(fds, root_fd, name)
        except OSError as error:
            raise WorkDirError(f"Cannot create an import directory in {root_real}: {_why(error)}.") from None
        work = WorkDir(root_real / name)
        try:
            yield work
        except BaseException as error:
            if not keep_artifacts:
                try:
                    _clean(root_fd, name, work_fd, retain=True)
                except OSError as cleanup_error:
                    error.add_note(f"Cleaning up {work.path} also failed: {_why(cleanup_error)}.")
            raise
        if not keep_artifacts:
            try:
                _clean(root_fd, name, work_fd, retain=False)
            except OSError as error:
                raise WorkDirError(f"Cannot remove the import directory {work.path}: {_why(error)}.") from None


@contextmanager
def reopen_work_dir(path: Path, root: Path, *, keep_artifacts: bool = False) -> Iterator[WorkDir]:
    """Hold the import directory ``path`` that an import left behind, and remove it if the block succeeds.

    For a publish retry (``recipe publish``): the lock keeps ``recipe cleanup`` and other retries away until the block
    ends. An exception leaving the block keeps the directory unchanged. ``keep_artifacts`` keeps it after success too.
    Raises WorkDirError, without changing anything, for what ``remove_work_dir()`` refuses, including a directory
    that an import or another retry still holds.
    """
    with ExitStack() as fds:
        root_fd, name, work_fd, marker_fd = _open_import_dir(fds, path, root)
        path = Path(os.path.abspath(path))
        try:
            fcntl.flock(marker_fd, fcntl.LOCK_EX | fcntl.LOCK_NB)  # held until the block and any removal have ended
        except BlockingIOError:
            raise _refused(path, "an import or publish is still running in it") from None
        yield WorkDir(path)
        if not keep_artifacts:
            try:
                _clean(root_fd, name, work_fd, retain=False)
            except OSError as error:
                raise WorkDirError(f"Cannot remove the import directory {path}: {_why(error)}.") from None


def in_work_root(path: Path, root: Path) -> bool:
    """Whether ``path`` names an entry directly inside the work root ``root``, as ``remove_work_dir()`` judges it."""
    return Path(os.path.realpath(Path(os.path.abspath(path)).parent)) == Path(os.path.realpath(root))


def is_active(path: Path, root: Path) -> bool:
    """Whether a running import or publish retry holds the import directory ``path`` (for ``recipe cleanup``).

    Raises WorkDirError if ``path`` is not an import directory inside ``root`` (see ``remove_work_dir()``).
    """
    with ExitStack() as fds:
        marker_fd = _open_import_dir(fds, path, root)[3]
        try:
            fcntl.flock(marker_fd, fcntl.LOCK_SH | fcntl.LOCK_NB)  # released when the descriptor closes
        except BlockingIOError:
            return True
        return False


def remove_work_dir(path: Path, root: Path) -> None:
    """Remove the import directory ``path`` that no running import holds.

    Raises WorkDirError, without removing anything, unless ``path`` is a directory directly inside ``root``, not a
    symbolic link, named ``import-*``, owned by the current user and marked by the importer, and no import holds it.
    """
    with reopen_work_dir(path, root):
        pass


class Outcome(StrEnum):
    """What ``clean_up()`` did with one ``import-*`` entry of the work root."""

    REMOVED = "removed"
    EXPIRED = "expired"  # dry run: would be removed
    ACTIVE = "active"  # expired, but an import or publish retry holds it
    KEPT = "kept"  # not expired yet
    SKIPPED = "skipped"  # refused: not an import directory of this user, or it cannot be inspected
    FAILED = "failed"  # expired and inactive, but removing it failed


@dataclass(frozen=True)
class CleanupResult:
    path: Path
    outcome: Outcome
    created: datetime | None = None  # UTC, from the name; set for import directories
    reason: str | None = None  # why it was skipped or why removal failed


def clean_up(
    root: Path, *, retention: timedelta, dry_run: bool = False, now: datetime | None = None,
) -> Iterator[CleanupResult]:
    """Remove the import directories in ``root`` that are older than ``retention`` and that no import holds.

    Yields one result per ``import-*`` entry directly in ``root``, oldest first; a missing root yields nothing. Age
    counts from the creation time in the directory's name. Every check of ``remove_work_dir()`` applies: anything
    else is skipped and left alone, and so is a marked directory whose name holds no creation time. ``dry_run``
    removes nothing and reports the directories it would remove as ``EXPIRED``.
    """
    root = Path(root)
    if root.is_absolute() and not os.path.lexists(root):
        return
    now = datetime.now(UTC) if now is None else now
    with ExitStack() as fds:
        root_real, root_fd = _open_root(fds, root, create=False)
        names = sorted(name for name in _entries(root_fd) if name.startswith(DIR_PREFIX))
    for name in names:
        yield _clean_up_one(root_real / name, root, expires_at=now - retention, dry_run=dry_run)


def _clean_up_one(path: Path, root: Path, *, expires_at: datetime, dry_run: bool) -> CleanupResult:
    with ExitStack() as fds:
        try:
            root_fd, name, work_fd, marker_fd = _open_import_dir(fds, path, root)
        except WorkDirError as error:
            return CleanupResult(path, Outcome.SKIPPED, reason=str(error))
        created = _created(name)
        if created is None:
            return CleanupResult(path, Outcome.SKIPPED, reason=str(_refused(path, "its name holds no creation time")))
        if created > expires_at:
            return CleanupResult(path, Outcome.KEPT, created)
        try:  # shared for a dry run, like is_active(); exclusive and held until removal has finished otherwise
            fcntl.flock(marker_fd, (fcntl.LOCK_SH if dry_run else fcntl.LOCK_EX) | fcntl.LOCK_NB)
        except BlockingIOError:
            return CleanupResult(path, Outcome.ACTIVE, created)
        if dry_run:
            return CleanupResult(path, Outcome.EXPIRED, created)
        try:
            _clean(root_fd, name, work_fd, retain=False)
        except OSError as error:
            reason = f"Cannot remove the import directory {path}: {_why(error)}."
            return CleanupResult(path, Outcome.FAILED, created, reason)
        return CleanupResult(path, Outcome.REMOVED, created)


def _created(name: str) -> datetime | None:
    match = _CREATED.match(name)
    try:
        return datetime.strptime(match[1], _TIME_FORMAT).replace(tzinfo=UTC) if match else None
    except ValueError:  # e.g. month 13
        return None


def disk_usage(path: Path) -> int:
    """Bytes allocated on disk for ``path`` and everything under it, like ``du``; 0 if it is gone.

    For the resource report: entries removed meanwhile are skipped, and symbolic links are counted, never followed.
    """
    total = 0
    for directory, subdirectories, files in os.walk(path):
        for name in (".", *subdirectories, *files):
            with suppress(OSError):
                total += os.lstat(os.path.join(directory, name)).st_blocks * 512
    return total


def free_space(path: Path) -> int:
    """Bytes an unprivileged process may still write on the filesystem holding ``path``."""
    try:
        info = os.statvfs(path)
    except OSError as error:
        raise WorkDirError(f"Cannot check the free disk space at {path}: {_why(error)}.") from None
    return info.f_bavail * info.f_frsize


def _open_root(fds: ExitStack, root: Path, *, create: bool) -> tuple[Path, int]:
    root = Path(root)
    if not root.is_absolute():
        raise WorkDirError(f"The work root must be an absolute path, not {root}.")
    try:
        if create:
            os.makedirs(root, mode=0o700, exist_ok=True)
        real = Path(os.path.realpath(root, strict=True))
        return real, _open(fds, real, _DIR_FLAGS)
    except OSError as error:
        raise WorkDirError(f"Cannot use the work root {root}: {_why(error)}.") from None


def _create(fds: ExitStack, root_fd: int, name: str) -> int:
    """Create the marked, locked directory ``name`` in the root and return its descriptor."""
    os.mkdir(name, 0o700, dir_fd=root_fd)
    try:
        work_fd = _open(fds, name, _DIR_FLAGS, dir_fd=root_fd)
        marker_fd = _open(fds, MARKER_NAME, _NEW_MARKER_FLAGS, mode=0o600, dir_fd=work_fd)
        fcntl.flock(marker_fd, fcntl.LOCK_EX | fcntl.LOCK_NB)  # a new file: nobody else can hold it
        # Written after locking, so a valid marker is never seen unlocked while the import runs.
        if os.write(marker_fd, MARKER_TEXT) != len(MARKER_TEXT):
            raise OSError(errno.ENOSPC, os.strerror(errno.ENOSPC))
    except OSError:
        with suppress(OSError):
            shutil.rmtree(name, dir_fd=root_fd)  # just created by us; rmtree never follows links
        raise
    return work_fd


def _open_import_dir(fds: ExitStack, path: Path, root: Path) -> tuple[int, str, int, int]:
    """Check that ``path`` is an import directory in ``root``; return the root, name, directory and marker fds."""
    root_real, root_fd = _open_root(fds, root, create=False)
    path = Path(os.path.abspath(path))  # lexical: symbolic links are judged below, never followed
    if Path(os.path.realpath(path)) == root_real:
        raise _refused(path, "it is the work root itself")
    if path.name in ("", ".", "..") or Path(os.path.realpath(path.parent)) != root_real:
        raise _refused(path, f"it is not directly inside the work root {root_real}")
    name = path.name
    if not name.startswith(DIR_PREFIX):
        raise _refused(path, f"its name does not start with {DIR_PREFIX!r}")
    try:
        mode = os.lstat(name, dir_fd=root_fd).st_mode
        if stat.S_ISLNK(mode):
            raise _refused(path, "it is a symbolic link")
        if not stat.S_ISDIR(mode):
            raise _refused(path, "it is not a directory")
        work_fd = _open(fds, name, _DIR_FLAGS, dir_fd=root_fd)
        if os.fstat(work_fd).st_uid != os.getuid():
            raise _refused(path, "it belongs to another user")
        try:
            marker_fd = _open(fds, MARKER_NAME, _READ_MARKER_FLAGS, dir_fd=work_fd)
        except OSError:
            marker_fd = None
        if marker_fd is None or not _valid_marker(marker_fd):
            raise _refused(path, "it has no valid importer marker, so the importer did not create it")
    except OSError as error:
        raise WorkDirError(f"Cannot inspect {path}: {_why(error)}.") from None
    return root_fd, name, work_fd, marker_fd


def _valid_marker(fd: int) -> bool:
    info = os.fstat(fd)
    return (
        stat.S_ISREG(info.st_mode)
        and info.st_uid == os.getuid()
        and os.pread(fd, len(MARKER_TEXT) + 1, 0) == MARKER_TEXT
    )


def _clean(root_fd: int, name: str, work_fd: int, *, retain: bool) -> None:
    """Empty the import directory through its descriptor and remove it; ``retain`` keeps what a retry needs."""
    keep = _retry_files(work_fd) if retain else frozenset()
    for entry in _entries(work_fd):
        if entry in keep or entry == MARKER_NAME:
            continue
        if stat.S_ISDIR(os.lstat(entry, dir_fd=work_fd).st_mode):
            shutil.rmtree(entry, dir_fd=work_fd)  # fd-based: links inside are unlinked, never followed
        else:
            os.unlink(entry, dir_fd=work_fd)
    if not keep:
        with suppress(FileNotFoundError):  # last: if anything above fails, a later cleanup can still remove it
            os.unlink(MARKER_NAME, dir_fd=work_fd)
        os.rmdir(name, dir_fd=root_fd)


def _entries(dir_fd: int) -> list[str]:
    """The names in the directory ``dir_fd`` now, read from a directory stream opened now.

    A directory stream need not return entries added after it was opened (POSIX readdir), and on Btrfs it does not:
    listing the descriptor opened when the import directory was created shows it empty (recipe-cs7.32). ``"."``
    relative to ``dir_fd`` opens that same directory again without a path lookup or following a link.
    """
    fd = os.open(".", _DIR_FLAGS, dir_fd=dir_fd)
    try:
        return os.listdir(fd)
    finally:
        os.close(fd)


def step_images(directory: Path) -> dict[int, Path]:
    """The step pictures saved next to a recipe.json in ``directory``, as regular files, by step number."""
    found = {}
    for name in os.listdir(directory):
        match = STEP_IMAGE_FILE.fullmatch(name)
        if match and stat.S_ISREG(os.lstat(directory / name).st_mode):
            found[int(match[1])] = directory / name
    return dict(sorted(found.items()))


def _retry_files(work_fd: int) -> frozenset[str]:
    """recipe.json, the cover and the step pictures as regular files, plus the marker; nothing without a recipe.json."""
    names = [RECIPE_FILE, COVER_FILE, *(name for name in _entries(work_fd) if STEP_IMAGE_FILE.fullmatch(name))]
    present = {name for name in names if _is_regular_file(name, work_fd)}
    return frozenset({*present, MARKER_NAME}) if RECIPE_FILE in present else frozenset()


def _is_regular_file(name: str, dir_fd: int) -> bool:
    try:
        return stat.S_ISREG(os.lstat(name, dir_fd=dir_fd).st_mode)
    except FileNotFoundError:
        return False


def _open(fds: ExitStack, path: str | Path, flags: int, *, mode: int = 0o777, dir_fd: int | None = None) -> int:
    fd = os.open(path, flags, mode, dir_fd=dir_fd)
    fds.callback(os.close, fd)
    return fd


def _refused(path: Path, reason: str) -> WorkDirError:
    return WorkDirError(f"Refusing {path}: {reason}.")


def _why(error: OSError) -> str:
    return error.strerror or type(error).__name__
