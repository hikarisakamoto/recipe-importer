"""Bounded local diagnostics. Log operation names and metrics, never payloads or exception text.

The log is a convenience: when it cannot be written, one warning goes to stderr and the command carries on.
"""

from __future__ import annotations

import fcntl
import logging
import os
import re
import sys
from collections.abc import Iterator
from contextlib import contextmanager
from copy import copy
from logging.handlers import RotatingFileHandler
from pathlib import Path

MAX_LOG_BYTES = 256 * 1024
BACKUP_COUNT = 3
_MAX_MESSAGE_BYTES = 2048
_AUTHORIZATION = re.compile(r"""\bauthorization['"]?\s*(?:[:=]|['"]?\s*,).*""", re.IGNORECASE | re.DOTALL)
_URL = re.compile(r"""https?://[^\s<>'"]+""", re.IGNORECASE)


def log_path() -> Path:
    """Return the XDG state log path. Relative XDG paths are ignored."""
    state_home = Path(os.environ.get("XDG_STATE_HOME", ""))
    if not state_home.is_absolute():
        state_home = Path.home() / ".local" / "state"
    return state_home / "recipe" / "importer.log"


class _Redact(logging.Filter):
    def __init__(self, token: str | None, inbox_token: str | None) -> None:
        super().__init__()
        self.tokens = (token, inbox_token)

    def filter(self, record: logging.LogRecord) -> logging.LogRecord:
        # Replace just the file handler's record so other logging handlers keep their own formatting.
        record = copy(record)
        message = redact_tokens(record.getMessage(), *self.tokens)
        # Discard everything after the header label, including folded lines and reprs of arbitrary auth schemes.
        message = _AUTHORIZATION.sub("Authorization: [redacted]", message)
        message = _URL.sub("[url]", message)
        record.msg = ascii(" ".join(message.splitlines()))[1:-1][:_MAX_MESSAGE_BYTES]
        record.args = ()
        record.exc_info = record.exc_text = record.stack_info = None
        return record


def redact_tokens(text: str, *tokens: str | None) -> str:
    secrets = sorted({token for token in tokens if token}, key=len, reverse=True)
    if secrets:
        text = re.sub("|".join(map(re.escape, secrets)), "[redacted]", text)
    return text


class _RotatingHandler(RotatingFileHandler):
    _warned = False

    def handleError(self, record: logging.LogRecord) -> None:
        # Instead of logging's traceback per failed record (and its record dump): one line, once.
        if not self._warned:
            self._warned = True
            _warn(Path(self.baseFilename), sys.exc_info()[1])

    def _open(self):
        def private_file(path: str, flags: int) -> int:
            return os.open(path, flags, 0o600)

        return open(self.baseFilename, self.mode, encoding=self.encoding, errors=self.errors, opener=private_file)

    def emit(self, record: logging.LogRecord) -> None:
        # Serialize writes and rotation between CLI processes. Reopen for every record so a peer's
        # rotation cannot leave this handler writing to an old inode. delay=True avoids opening before the lock.
        try:
            fd = os.open(Path(self.baseFilename).parent, os.O_RDONLY | os.O_DIRECTORY)
            try:
                fcntl.flock(fd, fcntl.LOCK_EX)
                try:
                    super().emit(record)
                finally:
                    if self.stream is not None:
                        self.stream.close()
                        self.stream = None
            finally:
                os.close(fd)
        except OSError:
            self.handleError(record)


@contextmanager
def file_logging(*, token: str | None, inbox_token: str | None = None) -> Iterator[None]:
    """Write importer events for one CLI invocation; do not capture third-party HTTP or tool logs.

    Never fails because of the log itself: without a usable log directory the block runs without a log.
    """
    path = None
    try:
        path = log_path()
        path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    except (OSError, RuntimeError) as error:  # RuntimeError: no home directory for the default path
        _warn(path, error)
        path = None
    if path is None:
        yield
        return
    handler = _RotatingHandler(path, maxBytes=MAX_LOG_BYTES, backupCount=BACKUP_COUNT, encoding="ascii", delay=True)
    handler.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(name)s: %(message)s"))
    handler.addFilter(_Redact(token, inbox_token))
    logger = logging.getLogger("importer")
    previous_level = logger.level
    logger.setLevel(logging.INFO)
    logger.addHandler(handler)
    try:
        yield
    finally:
        logger.removeHandler(handler)
        logger.setLevel(previous_level)
        handler.close()


def _warn(path: Path | None, error: BaseException | None) -> None:
    reason = getattr(error, "strerror", None) or type(error).__name__
    where = f" {path}" if path is not None else ""
    print(f"recipe: warning: cannot write the log{where} ({reason}); continuing without it.", file=sys.stderr)
