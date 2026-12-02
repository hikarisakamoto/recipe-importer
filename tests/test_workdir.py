import errno
import os
import re
import shutil
import stat
import subprocess
import sys
import tempfile
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from importer import workdir
from importer.workdir import (
    COVER_FILE,
    DIR_PREFIX,
    MARKER_NAME,
    MARKER_TEXT,
    RECIPE_FILE,
    Outcome,
    WorkDirError,
    clean_up,
    disk_usage,
    free_space,
    in_work_root,
    is_active,
    remove_work_dir,
    reopen_work_dir,
    work_dir,
)

REPO = Path(__file__).resolve().parents[1]
NOW = datetime(2026, 12, 1, 12, 0, tzinfo=UTC)
WEEK = timedelta(days=7)
ALL_ARTIFACTS = sorted([MARKER_NAME, "audio.wav", "frames", "video.mp4", RECIPE_FILE, COVER_FILE])


class ImportFailed(Exception):
    pass


@pytest.fixture(params=["tmp_path", "repo-fs"])
def root(request, tmp_path):
    """The work root, missing until work_dir() creates it: under tmp_path and on the repository's filesystem.

    tmp_path is usually on tmpfs, but the real work root (~/.cache/recipe) is on a disk filesystem whose directory
    streams behave differently: on Btrfs a directory descriptor lists only the entries that existed when it was
    opened (recipe-cs7.32, docs/FINDINGS.md). The two may be different filesystems, so hard-link targets must sit
    next to the root, not in tmp_path.
    """
    if request.param == "tmp_path":
        yield tmp_path / "work"
        return
    cache = REPO / ".pytest_cache"  # git-ignored
    cache.mkdir(exist_ok=True)
    parent = Path(tempfile.mkdtemp(prefix="test-workdir-", dir=cache))
    yield parent / "work"
    shutil.rmtree(parent)


class OpenTimeStreams:
    """``os`` for importer.workdir, where a directory descriptor lists only the entries present when it was opened.

    POSIX leaves it unspecified whether a directory stream returns entries added after it was opened, and Btrfs
    does not return them (recipe-cs7.32). This reproduces that on any filesystem.
    """

    def __init__(self) -> None:
        self.entries_at_open: dict[int, set[str]] = {}

    def __getattr__(self, name):
        return getattr(os, name)

    def open(self, path, flags, mode=0o777, *, dir_fd=None):
        fd = os.open(path, flags, mode, dir_fd=dir_fd)
        if flags & os.O_DIRECTORY:  # a reused descriptor number gets a new snapshot
            self.entries_at_open[fd] = set(os.listdir(fd))
        return fd

    def listdir(self, path="."):
        entries = os.listdir(path)
        if isinstance(path, int) and path in self.entries_at_open:
            return [entry for entry in entries if entry in self.entries_at_open[path]]
        return entries


def fill(path: Path) -> None:
    (path / "video.mp4").write_bytes(b"video")
    (path / "audio.wav").write_bytes(b"audio")
    (path / "frames").mkdir()
    (path / "frames" / "t=0s.jpg").write_bytes(b"jpeg")
    (path / RECIPE_FILE).write_text("{}")
    (path / COVER_FILE).write_bytes(b"png")


def abandoned(root: Path) -> Path:
    """A genuine import directory whose import has ended (kept with keep_artifacts)."""
    with work_dir(root, "abandoned", keep_artifacts=True) as work:
        fill(work.path)
    return work.path


def created_at(root: Path, created: str, label: str = "x") -> Path:
    """An abandoned import directory renamed as if the importer had created it at ``created`` (UTC)."""
    return abandoned(root).rename(root.resolve() / f"{DIR_PREFIX}{created}-{label}-0123abcd")


def outcomes(root: Path, **options) -> dict[str, Outcome]:
    return {result.path.name: result.outcome for result in clean_up(root, **{"retention": WEEK, "now": NOW} | options)}


def hold(root: Path) -> tuple[subprocess.Popen, Path]:
    """A running import in another process, holding its directory until killed."""
    script = (
        "import sys\n"
        "from pathlib import Path\n"
        "from importer.workdir import work_dir\n"
        "with work_dir(Path(sys.argv[1]), 'crash') as work:\n"
        "    (work.path / 'video.mp4').write_bytes(b'video')\n"
        "    print(work.path, flush=True)\n"
        "    sys.stdin.read()\n"
    )
    process = subprocess.Popen(
        [sys.executable, "-c", script, str(root)],
        cwd=REPO, stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True,
    )
    return process, Path(process.stdout.readline().strip())


def kill(process: subprocess.Popen) -> None:
    process.kill()  # SIGKILL: a crash, so no cleanup runs
    process.wait(10)
    process.stdin.close()
    process.stdout.close()


def mode(path: Path) -> int:
    return stat.S_IMODE(path.stat().st_mode)


# Lifecycle


def test_success_removes_the_private_marked_directory(root):
    with work_dir(root, "dQw4w9WgXcQ") as work:
        assert work.path.parent == root.resolve()
        assert work.path.name.startswith(DIR_PREFIX) and "-dQw4w9WgXcQ-" in work.path.name
        assert mode(root) == 0o700 and mode(work.path) == 0o700
        assert (work.path / MARKER_NAME).read_bytes() == MARKER_TEXT
        assert work.recipe_file == work.path / RECIPE_FILE and work.cover_file == work.path / COVER_FILE
        fill(work.path)
    assert not work.path.exists()
    assert root.is_dir() and list(root.iterdir()) == []


def test_each_import_gets_its_own_directory(root):
    with work_dir(root, "same") as first, work_dir(root, "same") as second:
        assert first.path != second.path
        assert is_active(first.path, root) and is_active(second.path, root)
    assert list(root.iterdir()) == []


def test_failure_keeps_only_the_recipe_and_cover(root, tmp_path):
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "keep.txt").write_text("keep")
    with pytest.raises(ImportFailed), work_dir(root) as work:
        fill(work.path)
        (work.path / "link").symlink_to(outside / "keep.txt")
        (work.path / "frames" / "dir-link").symlink_to(outside)
        raise ImportFailed
    assert sorted(os.listdir(work.path)) == sorted([MARKER_NAME, RECIPE_FILE, COVER_FILE])
    assert (work.path / RECIPE_FILE).read_text() == "{}"
    assert (outside / "keep.txt").read_text() == "keep"
    assert not is_active(work.path, root)  # retained for a retry, removable by a later cleanup
    remove_work_dir(work.path, root)
    assert not work.path.exists()


def test_failure_keeps_the_step_pictures_too(root, tmp_path):
    outside = tmp_path / "picture.webp"
    outside.write_bytes(b"RIFF")
    with pytest.raises(ImportFailed), work_dir(root) as work:
        fill(work.path)
        for name in ("step-1.webp", "step-12.webp"):
            (work.path / name).write_bytes(b"RIFF")
        for name in ("step-0.webp", "step-01.webp", "step-1.webp.part", "step-x.webp", "step-1.png"):
            (work.path / name).write_bytes(b"RIFF")
        (work.path / "step-2.webp").symlink_to(outside)
        (work.path / "step-3.webp").mkdir()
        raise ImportFailed
    kept = [MARKER_NAME, RECIPE_FILE, COVER_FILE, "step-1.webp", "step-12.webp"]
    assert sorted(os.listdir(work.path)) == sorted(kept)
    assert workdir.step_images(work.path) == {1: work.path / "step-1.webp", 12: work.path / "step-12.webp"}
    assert outside.read_bytes() == b"RIFF"
    remove_work_dir(work.path, root)
    assert not work.path.exists()


def test_step_pictures_alone_are_not_kept(root):
    with pytest.raises(ImportFailed), work_dir(root) as work:
        (work.path / "step-1.webp").write_bytes(b"RIFF")  # useless for a retry without recipe.json
        raise ImportFailed
    assert not work.path.exists()


@pytest.mark.parametrize("fail", [False, True])
def test_cleanup_sees_entries_added_after_the_directory_was_opened(root, monkeypatch, fail):
    monkeypatch.setattr(workdir, "os", OpenTimeStreams())
    try:
        with work_dir(root) as work:
            fill(work.path)
            if fail:
                raise ImportFailed
    except ImportFailed:
        assert fail
    if fail:
        assert sorted(os.listdir(work.path)) == sorted([MARKER_NAME, RECIPE_FILE, COVER_FILE])
    else:
        assert not work.path.exists()


def test_failure_without_a_recipe_removes_everything(root):
    with pytest.raises(ImportFailed), work_dir(root) as work:
        (work.path / "video.mp4").write_bytes(b"video")
        (work.path / COVER_FILE).write_bytes(b"png")  # useless for a retry without recipe.json
        raise ImportFailed
    assert not work.path.exists()


def test_failure_does_not_keep_a_symlinked_recipe(root, tmp_path):
    target = tmp_path / "elsewhere.json"
    target.write_text("{}")
    with pytest.raises(ImportFailed), work_dir(root) as work:
        (work.path / RECIPE_FILE).symlink_to(target)
        raise ImportFailed
    assert not work.path.exists()
    assert target.read_text() == "{}"


@pytest.mark.parametrize("fail", [False, True])
def test_keep_artifacts_keeps_everything(root, fail):
    try:
        with work_dir(root, keep_artifacts=True) as work:
            fill(work.path)
            if fail:
                raise ImportFailed
    except ImportFailed:
        pass
    assert sorted(os.listdir(work.path)) == ALL_ARTIFACTS
    assert not is_active(work.path, root)
    remove_work_dir(work.path, root)
    assert not work.path.exists()


def test_symlinked_root_is_resolved_once(tmp_path):
    real = tmp_path / "real-root"
    real.mkdir()
    link = tmp_path / "root-link"
    link.symlink_to(real)
    with work_dir(link) as work:
        assert work.path.parent == real.resolve()
        assert is_active(link / work.path.name, link)
    assert list(real.iterdir()) == []


@pytest.mark.parametrize("label", ["", "../x", "a/b", "x" * 65, "white space"])
def test_unsafe_labels_are_rejected_before_anything_is_created(root, label):
    with pytest.raises(ValueError, match="label"), work_dir(root, label):
        pytest.fail("the block must not run")
    assert not root.exists()


def test_relative_root_is_refused():
    with pytest.raises(WorkDirError, match="absolute"), work_dir(Path("relative/root")):
        pytest.fail("the block must not run")


def test_unusable_root(tmp_path):
    root = tmp_path / "a-file"
    root.write_text("not a directory")
    with pytest.raises(WorkDirError, match="Cannot use the work root"), work_dir(root):
        pytest.fail("the block must not run")


@pytest.mark.skipif(os.geteuid() == 0, reason="root ignores directory permissions")
def test_cleanup_errors_do_not_hide_the_import_error(root):
    with pytest.raises(ImportFailed) as caught, work_dir(root) as work:
        frames = work.path / "frames"
        frames.mkdir()
        (frames / "t=0s.jpg").write_bytes(b"jpeg")
        frames.chmod(0o500)  # its file cannot be removed
        raise ImportFailed
    frames.chmod(0o700)
    assert any("also failed" in note for note in caught.value.__notes__)


@pytest.mark.skipif(os.geteuid() == 0, reason="root ignores directory permissions")
def test_failed_cleanup_after_success_is_reported(root):
    try:
        with pytest.raises(WorkDirError, match="Cannot remove the import directory"), work_dir(root) as work:
            frames = work.path / "frames"
            frames.mkdir()
            (frames / "t=0s.jpg").write_bytes(b"jpeg")
            frames.chmod(0o500)
    finally:
        frames.chmod(0o700)


# Active-import lock


def test_a_running_import_is_active_and_not_removable(root):
    with work_dir(root) as work:
        assert is_active(work.path, root)
        with pytest.raises(WorkDirError, match="still running"):
            remove_work_dir(work.path, root)
        assert sorted(os.listdir(work.path)) == [MARKER_NAME]
    assert not work.path.exists()


def test_lock_is_released_when_the_import_process_dies(root):
    process, path = hold(root)
    try:
        assert path.parent == root.resolve()
        assert is_active(path, root)
        with pytest.raises(WorkDirError, match="still running"):
            remove_work_dir(path, root)
    finally:
        kill(process)
    assert sorted(os.listdir(path)) == [MARKER_NAME, "video.mp4"]
    assert not is_active(path, root)
    remove_work_dir(path, root)
    assert not path.exists()


# Deletion safety


def test_removal_never_follows_links_inside(root):
    target = root.parent / "target"  # the hard link below must stay on the root's filesystem
    target.mkdir()
    (target / "keep.txt").write_text("keep")
    path = abandoned(root)
    (path / "frames" / "escape").symlink_to(target)
    (path / "file-link").symlink_to(target / "keep.txt")
    (path / "hard-link").hardlink_to(target / "keep.txt")
    remove_work_dir(path, root)
    assert not path.exists()
    assert root.is_dir()
    assert sorted(os.listdir(target)) == ["keep.txt"] and (target / "keep.txt").read_text() == "keep"


def test_refuses_the_root_itself(root):
    path = abandoned(root)
    for candidate in (root, root / path.name / "..", root / "."):
        with pytest.raises(WorkDirError, match="work root itself"):
            remove_work_dir(candidate, root)
        with pytest.raises(WorkDirError, match="work root itself"):
            is_active(candidate, root)
    assert sorted(os.listdir(path)) == ALL_ARTIFACTS


def test_refuses_paths_outside_the_root(root, tmp_path):
    root.mkdir()
    other = abandoned(tmp_path / "other-root")  # a genuine import directory, but under another root
    inner = abandoned(root) / "frames"
    candidates = [other, root / ".." / "other-root" / other.name, inner, Path("/"), tmp_path]
    for candidate in candidates:
        with pytest.raises(WorkDirError, match="not directly inside the work root"):
            remove_work_dir(candidate, root)
    assert sorted(os.listdir(other)) == ALL_ARTIFACTS
    assert inner.is_dir()


def test_refuses_unmarked_directories(root, tmp_path):
    root.mkdir()
    plain = root / "import-plain"
    plain.mkdir()
    (plain / "data").write_text("user data")
    forged = root / "import-forged"
    forged.mkdir()
    (forged / MARKER_NAME).write_text("something else")
    linked = root / "import-linked-marker"
    linked.mkdir()
    (linked / MARKER_NAME).symlink_to(abandoned(tmp_path / "other-root") / MARKER_NAME)
    fifo = root / "import-fifo-marker"
    fifo.mkdir()
    os.mkfifo(fifo / MARKER_NAME)
    folder = root / "import-dir-marker"
    folder.mkdir()
    (folder / MARKER_NAME).mkdir()
    for candidate in (plain, forged, linked, fifo, folder):
        with pytest.raises(WorkDirError, match="no valid importer marker"):
            remove_work_dir(candidate, root)
        with pytest.raises(WorkDirError, match="no valid importer marker"):
            is_active(candidate, root)
        assert MARKER_NAME in os.listdir(candidate) or candidate == plain
    assert (plain / "data").read_text() == "user data"


def test_refuses_marked_directories_without_the_import_prefix(root):
    renamed = root / "my-files"
    abandoned(root).rename(renamed)
    with pytest.raises(WorkDirError, match="does not start with 'import-'"):
        remove_work_dir(renamed, root)
    assert sorted(os.listdir(renamed)) == ALL_ARTIFACTS


def test_refuses_files_and_missing_paths(root):
    root.mkdir()
    (root / "import-file").write_text("data")
    with pytest.raises(WorkDirError, match="not a directory"):
        remove_work_dir(root / "import-file", root)
    with pytest.raises(WorkDirError, match="Cannot inspect"):
        remove_work_dir(root / "import-missing", root)
    assert (root / "import-file").read_text() == "data"


def test_refuses_symlink_tricks(root, tmp_path):
    outside = abandoned(tmp_path / "elsewhere")
    inside = abandoned(root)
    (root / "import-link").symlink_to(outside)
    (root / "import-alias").symlink_to(inside)
    (root / "import-parent").symlink_to(outside.parent)
    (root / "import-root").symlink_to(root)
    for candidate in (root / "import-link", root / "import-alias"):
        with pytest.raises(WorkDirError, match="symbolic link"):
            remove_work_dir(candidate, root)
    with pytest.raises(WorkDirError, match="not directly inside the work root"):
        remove_work_dir(root / "import-parent" / outside.name, root)
    with pytest.raises(WorkDirError, match="work root itself"):
        remove_work_dir(root / "import-root", root)
    assert sorted(os.listdir(outside)) == ALL_ARTIFACTS
    assert sorted(os.listdir(inside)) == ALL_ARTIFACTS
    assert all((root / name).is_symlink() for name in ("import-link", "import-alias", "import-parent", "import-root"))


def test_missing_root_is_refused_for_removal(root, tmp_path):
    with pytest.raises(WorkDirError, match="Cannot use the work root"):
        remove_work_dir(root / "import-x", root)
    assert not root.exists()


# recipe cleanup


def test_cleanup_removes_only_expired_directories(root):
    old = created_at(root, "20261120T120000Z", "old")
    boundary = created_at(root, "20261124T120000Z", "boundary")  # exactly the retention period old
    fresh = created_at(root, "20261124T120001Z", "fresh")
    results = list(clean_up(root, retention=WEEK, now=NOW))
    assert [(result.path, result.outcome) for result in results] == [
        (old, Outcome.REMOVED), (boundary, Outcome.REMOVED), (fresh, Outcome.KEPT),
    ]
    assert results[2].created == datetime(2026, 11, 24, 12, 0, 1, tzinfo=UTC)
    assert os.listdir(root) == [fresh.name]
    assert sorted(os.listdir(fresh)) == ALL_ARTIFACTS


def test_cleanup_dry_run_lists_without_removing(root):
    old = created_at(root, "20261101T000000Z", "old")
    fresh = created_at(root, "20261130T000000Z", "fresh")
    assert outcomes(root, dry_run=True) == {old.name: Outcome.EXPIRED, fresh.name: Outcome.KEPT}
    for path in (old, fresh):
        assert sorted(os.listdir(path)) == ALL_ARTIFACTS
    assert not is_active(old, root)  # the dry run's shared lock is gone


def test_cleanup_with_zero_retention_removes_every_inactive_directory(root):
    abandoned(root)
    with pytest.raises(ImportFailed), work_dir(root) as work:
        (work.path / RECIPE_FILE).write_text("{}")
        raise ImportFailed
    assert work.path.exists()  # kept for a publish retry
    results = list(clean_up(root, retention=timedelta(0)))
    assert [result.outcome for result in results] == [Outcome.REMOVED, Outcome.REMOVED]
    assert os.listdir(root) == []


@pytest.mark.parametrize("dry_run", [False, True])
def test_cleanup_never_touches_a_running_import(root, dry_run):
    with work_dir(root, "running") as work:
        (work.path / "video.mp4").write_bytes(b"video")
        assert outcomes(root, retention=timedelta(0), now=None, dry_run=dry_run) == {work.path.name: Outcome.ACTIVE}
        assert sorted(os.listdir(work.path)) == [MARKER_NAME, "video.mp4"]
        assert is_active(work.path, root)
    assert not work.path.exists()


def test_cleanup_skips_an_import_running_in_another_process_until_it_dies(root):
    process, path = hold(root)
    try:
        assert outcomes(root, retention=timedelta(0), now=None) == {path.name: Outcome.ACTIVE}
        assert sorted(os.listdir(path)) == [MARKER_NAME, "video.mp4"]
    finally:
        kill(process)
    assert outcomes(root, retention=timedelta(0), now=None) == {path.name: Outcome.REMOVED}
    assert os.listdir(root) == []


def test_cleanup_skips_what_the_importer_did_not_create(root, tmp_path):
    outside = created_at(tmp_path / "elsewhere", "20261101T000000Z")
    root.mkdir()
    plain = root / "import-20261101T000000Z-plain-0123abcd"
    plain.mkdir()
    (plain / "data").write_text("user data")
    (root / "import-20261101T000000Z-file").write_text("data")
    (root / "import-20261101T000000Z-link").symlink_to(outside)
    (root / "notes").mkdir()
    renamed = abandoned(root).rename(root / "import-renamed")  # marked, but without a creation time
    bad_date = abandoned(root).rename(root / "import-20261301T000000Z-x")
    results = {result.path.name: result for result in clean_up(root, retention=timedelta(0), now=NOW)}
    assert sorted(results) == sorted(["import-20261101T000000Z-file", "import-20261101T000000Z-link",
                                      plain.name, renamed.name, bad_date.name])
    assert {result.outcome for result in results.values()} == {Outcome.SKIPPED}
    assert "no valid importer marker" in results[plain.name].reason
    assert "not a directory" in results["import-20261101T000000Z-file"].reason
    assert "symbolic link" in results["import-20261101T000000Z-link"].reason
    assert "no creation time" in results[renamed.name].reason
    assert "no creation time" in results[bad_date.name].reason
    assert sorted(os.listdir(root)) == sorted([*results, "notes"])
    assert (plain / "data").read_text() == "user data"
    for path in (outside, renamed, bad_date):
        assert sorted(os.listdir(path)) == ALL_ARTIFACTS


def test_cleanup_never_follows_links_inside(root):
    target = root.parent / "target"
    target.mkdir()
    (target / "keep.txt").write_text("keep")
    path = created_at(root, "20261101T000000Z")
    (path / "frames" / "escape").symlink_to(target)
    (path / "hard-link").hardlink_to(target / "keep.txt")
    assert outcomes(root) == {path.name: Outcome.REMOVED}
    assert os.listdir(root) == []
    assert sorted(os.listdir(target)) == ["keep.txt"] and (target / "keep.txt").read_text() == "keep"


@pytest.mark.skipif(os.geteuid() == 0, reason="root ignores directory permissions")
def test_failed_removal_keeps_the_marker_for_the_next_cleanup(root, monkeypatch):
    listed = workdir._entries
    monkeypatch.setattr(workdir, "_entries", lambda fd: sorted(listed(fd), key=lambda name: name != MARKER_NAME))
    path = created_at(root, "20261101T000000Z")
    (path / "frames").chmod(0o500)  # its file cannot be removed
    try:
        (result,) = clean_up(root, retention=WEEK, now=NOW)
    finally:
        (path / "frames").chmod(0o700)
    assert result.outcome is Outcome.FAILED
    assert result.reason == f"Cannot remove the import directory {path}: Permission denied."
    assert {MARKER_NAME, "frames"} <= set(os.listdir(path))  # listed first, but removed only at the end
    assert outcomes(root) == {path.name: Outcome.REMOVED}
    assert os.listdir(root) == []


def test_cleanup_of_a_missing_root_finds_nothing(root):
    assert list(clean_up(root, retention=WEEK)) == []
    assert not root.exists()


def test_cleanup_refuses_a_relative_or_unusable_root(tmp_path):
    with pytest.raises(WorkDirError, match="absolute"):
        list(clean_up(Path("relative/root"), retention=WEEK))
    (tmp_path / "dangling").symlink_to(tmp_path / "missing")
    with pytest.raises(WorkDirError, match="Cannot use the work root"):
        list(clean_up(tmp_path / "dangling", retention=WEEK))


# Publish retry


def test_reopen_holds_the_directory_and_removes_it_after_success(root):
    path = abandoned(root)
    with reopen_work_dir(path, root) as work:
        assert work.path == path and work.recipe_file == path / RECIPE_FILE
        assert is_active(path, root)
        assert outcomes(root, retention=timedelta(0), now=None) == {path.name: Outcome.ACTIVE}
        with pytest.raises(WorkDirError, match="still running"), reopen_work_dir(path, root):
            pytest.fail("the block must not run")
        with pytest.raises(WorkDirError, match="still running"):
            remove_work_dir(path, root)
        assert sorted(os.listdir(path)) == ALL_ARTIFACTS
    assert not path.exists()
    assert os.listdir(root) == []


def test_reopen_keeps_the_directory_unchanged_when_the_block_fails(root):
    path = abandoned(root)
    with pytest.raises(ImportFailed), reopen_work_dir(path, root):
        raise ImportFailed
    assert sorted(os.listdir(path)) == ALL_ARTIFACTS
    assert not is_active(path, root)


def test_reopen_with_keep_artifacts_keeps_the_directory(root):
    path = abandoned(root)
    with reopen_work_dir(path, root, keep_artifacts=True):
        pass
    assert sorted(os.listdir(path)) == ALL_ARTIFACTS
    assert not is_active(path, root)


def test_reopen_refuses_a_running_import(root):
    with work_dir(root) as work:
        with pytest.raises(WorkDirError, match="an import or publish is still running in it"), \
                reopen_work_dir(work.path, root):
            pytest.fail("the block must not run")
        assert os.listdir(work.path) == [MARKER_NAME]
    assert not work.path.exists()


def test_reopen_refuses_what_remove_refuses(root, tmp_path):
    root.mkdir()
    plain = root / "import-plain"
    plain.mkdir()
    other = abandoned(tmp_path / "other-root")
    for candidate, reason in ((plain, "no valid importer marker"), (other, "not directly inside the work root")):
        with pytest.raises(WorkDirError, match=reason), reopen_work_dir(candidate, root):
            pytest.fail("the block must not run")
    assert plain.is_dir() and sorted(os.listdir(other)) == ALL_ARTIFACTS


def test_in_work_root(root, tmp_path):
    root.mkdir()
    link = tmp_path / "root-link"
    link.symlink_to(root)
    assert in_work_root(root / "import-x", root)
    assert in_work_root(root / "import-x" / ".." / "import-y", root)
    assert in_work_root(link / "import-x", root) and in_work_root(root / "import-x", link)
    assert not in_work_root(root, root)
    assert not in_work_root(root / "import-x" / "frames", root)
    assert not in_work_root(tmp_path / "import-x", root)


# Resource report


def test_disk_usage_counts_allocated_space_without_following_links(root, tmp_path):
    path = abandoned(root)
    (path / "frames" / "big.jpg").write_bytes(os.urandom(2**20))  # incompressible, in case the filesystem compresses
    outside = root.parent / "outside.bin"
    outside.write_bytes(os.urandom(2**20))
    (path / "link").symlink_to(outside)
    (path / "dir-link").symlink_to(root.parent)
    usage = disk_usage(path)
    assert 2**20 <= usage < 2 * 2**20
    assert disk_usage(path / "frames") <= usage
    assert disk_usage(root / "import-missing") == 0


def test_free_space(root, tmp_path):
    root.mkdir()
    assert free_space(root) == os.statvfs(root).f_bavail * os.statvfs(root).f_frsize > 0
    with pytest.raises(WorkDirError, match="Cannot check the free disk space"):
        free_space(tmp_path / "missing")


# Failure modes


class FullDisk:
    """``os`` for importer.workdir where the function ``name`` fails with ENOSPC."""

    def __init__(self, name):
        self.name = name

    def __getattr__(self, attribute):
        if attribute != self.name:
            return getattr(os, attribute)

        def full(*args, **kwargs):
            raise OSError(errno.ENOSPC, os.strerror(errno.ENOSPC))

        return full


@pytest.mark.parametrize("call", ["mkdir", "write"])
def test_a_full_disk_while_creating_the_directory_leaves_nothing(root, monkeypatch, call):
    root.mkdir()
    monkeypatch.setattr(workdir, "os", FullDisk(call))
    message = rf"^Cannot create an import directory in {re.escape(str(root.resolve()))}: No space left on device\.$"
    with pytest.raises(WorkDirError, match=message), work_dir(root):
        pytest.fail("the block must not run")
    assert os.listdir(root) == []
