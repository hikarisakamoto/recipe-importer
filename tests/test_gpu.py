import fcntl
import os

import pytest

from importer import gpu
from importer.gpu import GpuLockError, gpu_lock, vram_used


@pytest.fixture
def lock_path(tmp_path, monkeypatch):
    monkeypatch.setenv("XDG_RUNTIME_DIR", str(tmp_path))
    return tmp_path / "recipe-gpu.lock"


def test_lock_is_exclusive_while_held_and_released_afterwards(lock_path):
    updates = []
    with gpu_lock(progress=updates.append) as fd:
        os.fstat(fd)  # a usable descriptor, e.g. for pass_fds
        with lock_path.open("a") as competing, pytest.raises(BlockingIOError):
            fcntl.flock(competing, fcntl.LOCK_EX | fcntl.LOCK_NB)
    with lock_path.open("a") as next_lock:
        fcntl.flock(next_lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
    assert updates == []


def test_waits_until_the_holder_releases_the_lock(lock_path, caplog, monkeypatch):
    caplog.set_level("INFO", logger="importer.gpu")
    times = iter((1.0, 3.5))
    monkeypatch.setattr(gpu, "monotonic", lambda: next(times))
    updates = []

    with lock_path.open("a") as holder:
        fcntl.flock(holder, fcntl.LOCK_EX)

        def release(note):
            updates.append(note)
            fcntl.flock(holder, fcntl.LOCK_UN)

        with gpu_lock(progress=release):
            with pytest.raises(BlockingIOError):
                fcntl.flock(holder, fcntl.LOCK_EX | fcntl.LOCK_NB)

    assert updates == ["waiting for the GPU (another import or GPU job holds it)"]
    assert caplog.messages == ["GPU lock waited waited_s=2.5"]


def test_errors_inside_the_block_are_not_wrapped_and_release_the_lock(lock_path):
    with pytest.raises(ValueError, match="boom"), gpu_lock():
        raise ValueError("boom")
    with lock_path.open("a") as next_lock:
        fcntl.flock(next_lock, fcntl.LOCK_EX | fcntl.LOCK_NB)


def test_missing_runtime_dir(monkeypatch):
    monkeypatch.delenv("XDG_RUNTIME_DIR", raising=False)
    with pytest.raises(GpuLockError, match="XDG_RUNTIME_DIR"), gpu_lock():
        pytest.fail("the block must not run")


def test_unusable_runtime_dir(tmp_path, monkeypatch):
    monkeypatch.setenv("XDG_RUNTIME_DIR", str(tmp_path / "missing"))
    with pytest.raises(GpuLockError, match="Cannot open the shared GPU lock"), gpu_lock():
        pytest.fail("the block must not run")


# VRAM in use (amdgpu sysfs)


def card(drm, name, total=None, used=None):
    device = drm / name / "device"
    device.mkdir(parents=True)
    if total is not None:
        (device / "mem_info_vram_total").write_text(f"{total}\n")
    if used is not None:
        (device / "mem_info_vram_used").write_text(f"{used}\n")


def test_vram_used_reads_the_card_with_the_most_vram(tmp_path):
    card(tmp_path, "card0", total=64 * 2**20, used=16 * 2**20)  # integrated GPU
    card(tmp_path, "card1", total=16 * 2**30, used=12 * 2**30)  # discrete GPU
    card(tmp_path, "card1-DP-1")  # a connector
    card(tmp_path, "card2", total=32 * 2**30)  # no usage counter: skipped
    card(tmp_path, "card3", total="garbage", used=1)
    assert vram_used(tmp_path) == 12 * 2**30


@pytest.mark.parametrize("cards", [[], ["card0-DP-1"], ["renderD128"]])
def test_vram_used_without_an_amdgpu_card(tmp_path, cards):
    for name in cards:
        card(tmp_path, name, total=1, used=1)
    assert vram_used(tmp_path) is None
    assert vram_used(tmp_path / "missing") is None
