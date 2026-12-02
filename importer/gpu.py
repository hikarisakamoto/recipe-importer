"""The shared GPU lock: Whisper and Ollama never use the GPU at the same time (docs/ARCHITECTURE.md §5).

An advisory ``flock`` on ``$XDG_RUNTIME_DIR/recipe-gpu.lock``, the same lock as
``flock "$XDG_RUNTIME_DIR/recipe-gpu.lock" <command>`` in a shell, so manual GPU jobs can take part.
A job holds it for its whole GPU session; waiters block and continue the moment it is released.

``vram_used()`` reads how much VRAM is in use on the AMD card, for the per-import resource report. Ollama runs as its
own service, so its VRAM is visible only as card usage from amdgpu sysfs (``ollama ps`` misreports it,
docs/FINDINGS.md §6). That total includes the desktop and any other GPU user.
"""

from __future__ import annotations

import fcntl
import logging
import os
import re
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from pathlib import Path
from time import monotonic

LOCK_NAME = "recipe-gpu.lock"
DRM_DIR = Path("/sys/class/drm")
_CARD = re.compile(r"card[0-9]+")  # not connectors such as card1-DP-1
_LOG = logging.getLogger(__name__)


class GpuLockError(Exception):
    """The shared GPU lock cannot be located or acquired."""


@contextmanager
def gpu_lock(*, progress: Callable[[str], None] | None = None) -> Iterator[int]:
    """Block until the shared GPU lock is free, hold it for the block and yield its file descriptor.

    Pass the descriptor to child processes (``pass_fds``) so that a child that outlives its caller still holds the
    lock. When the lock is busy, report the wait before blocking.
    Errors raised inside the block are not wrapped.
    """
    try:
        lock = lock_path().open("a")
    except OSError:
        raise GpuLockError("Cannot open the shared GPU lock in XDG_RUNTIME_DIR; check its permissions.") from None
    with lock:
        try:
            try:
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                if progress is not None:
                    progress("waiting for the GPU (another import or GPU job holds it)")
                started = monotonic()
                fcntl.flock(lock, fcntl.LOCK_EX)
                _LOG.info("GPU lock waited waited_s=%.1f", monotonic() - started)
        except OSError:
            raise GpuLockError("Cannot acquire the shared GPU lock.") from None
        yield lock.fileno()


def lock_path() -> Path:
    """The shared GPU lock file in ``$XDG_RUNTIME_DIR``; raises GpuLockError if that is not set."""
    runtime_dir = os.environ.get("XDG_RUNTIME_DIR")
    if not runtime_dir:
        raise GpuLockError("Set XDG_RUNTIME_DIR to locate the shared recipe GPU lock.")
    return Path(runtime_dir) / LOCK_NAME


def lock_held(path: Path) -> bool:
    """Whether a job holds the GPU lock at ``path`` right now; never waits, and never creates the file."""
    try:
        fd = os.open(path, os.O_RDONLY | os.O_CLOEXEC)
    except FileNotFoundError:
        return False
    try:
        fcntl.flock(fd, fcntl.LOCK_SH | fcntl.LOCK_NB)  # released at once by closing
    except BlockingIOError:
        return True
    finally:
        os.close(fd)
    return False


def vram_used(drm_dir: Path = DRM_DIR) -> int | None:
    """Bytes of VRAM in use on the amdgpu card with the most VRAM, by all processes; None without such a card.

    On a system with an integrated and a discrete AMD GPU, that is the discrete one. Unreadable cards are skipped.
    """
    largest = None
    for card in sorted(drm_dir.glob("card*")):
        if not _CARD.fullmatch(card.name):
            continue
        try:
            total = int((card / "device" / "mem_info_vram_total").read_text())
            used = int((card / "device" / "mem_info_vram_used").read_text())
        except (OSError, ValueError):
            continue
        if largest is None or total > largest[0]:
            largest = (total, used)
    return None if largest is None else largest[1]
