"""Importer configuration from environment variables and an optional env file.

Precedence, highest first: process environment, env file, built-in defaults. Empty values count as unset.

The env file lives outside the repository, by default ``$XDG_CONFIG_HOME/recipe/importer.env``
(``~/.config/recipe/importer.env``); ``RECIPE_ENV_FILE`` points at another one. Its format is one ``KEY=VALUE`` per
line, whole-line ``#`` comments, an optional ``export`` prefix and optional surrounding quotes; nothing is expanded.

Secrets: both tokens are left out of ``repr()``, and error messages name a setting but never echo its value.

``RECIPE_CA_FILE`` names a PEM bundle that replaces the built-in list of trusted certificates for HTTPS to Mealie and
the inbox, e.g. a system bundle that also holds a home gateway's own root. Unset, HTTPS uses the built-in list (and
the Mealie clients still honour ``SSL_CERT_FILE``).
"""

from __future__ import annotations

import os
import re
import shlex
import ssl
from collections.abc import Mapping
from dataclasses import dataclass, field
from pathlib import Path
from urllib.parse import urlsplit

ENV_FILE_VAR = "RECIPE_ENV_FILE"

# Config field -> environment variable; the env file uses the same names.
ENV_VARS = {
    "mealie_url": "RECIPE_MEALIE_URL",
    "mealie_token": "RECIPE_MEALIE_TOKEN",
    "inbox_url": "RECIPE_INBOX_URL",
    "inbox_token": "RECIPE_INBOX_TOKEN",
    "ca_file": "RECIPE_CA_FILE",
    "ollama_url": "RECIPE_OLLAMA_URL",
    "ollama_model": "RECIPE_OLLAMA_MODEL",
    "ollama_start": "RECIPE_OLLAMA_START",
    "ollama_stop": "RECIPE_OLLAMA_STOP",
    "work_root": "RECIPE_WORK_ROOT",
    "retention_days": "RECIPE_RETENTION_DAYS",
    "max_video_minutes": "RECIPE_MAX_VIDEO_MINUTES",
    "max_download_mb": "RECIPE_MAX_DOWNLOAD_MB",
    "max_frames": "RECIPE_MAX_FRAMES",
    "max_temp_disk_mb": "RECIPE_MAX_TEMP_DISK_MB",
    "max_step_images": "RECIPE_MAX_STEP_IMAGES",
}

DEFAULT_OLLAMA_URL = "http://127.0.0.1:11434"
DEFAULT_OLLAMA_MODEL = "gemma4:12b"  # docs/decisions/0004-model-and-inference-settings.md
DEFAULT_RETENTION_DAYS = 7
MAX_RETENTION_DAYS = 3650
# Resource limits (PROJECT.md §12): (lowest, default, unit). The default is also the highest value: these
# limits can be lowered, not raised. The prompt budget was measured up to 60 minutes and 60 frames (ADR 0006), and a
# download of at most 512 MiB keeps the work directory's peak (temp disk) below 2048 MiB. Step images are stored in
# Mealie as uploaded, each under the 100 KB target (PROJECT.md §10), so ten keep a recipe's pictures under about 1 MB;
# 0 publishes none.
LIMITS = {
    "max_video_minutes": (1, 60, "minutes"),
    "max_download_mb": (1, 512, "MiB"),
    "max_frames": (1, 60, "frames"),
    "max_temp_disk_mb": (64, 2048, "MiB"),
    "max_step_images": (0, 10, "step images"),
}

_KEY = re.compile(r"[A-Za-z_][A-Za-z0-9_]*")


class ConfigError(Exception):
    """Missing or invalid configuration. Messages never contain configured values."""


@dataclass(frozen=True)
class Config:
    mealie_url: str | None
    mealie_token: str | None = field(repr=False)
    ollama_url: str
    ollama_model: str
    work_root: Path
    env_file: Path  # the env file consulted (it may not exist)
    whisper_model_dir: Path | None = None  # set by load_config from its environment; None in a Config built directly
    retention_days: int = DEFAULT_RETENTION_DAYS  # import directories older than this expire (``recipe cleanup``)
    max_video_minutes: int = LIMITS["max_video_minutes"][1]
    max_download_mb: int = LIMITS["max_download_mb"][1]  # MiB, from the metadata's size estimate
    max_frames: int = LIMITS["max_frames"][1]
    max_temp_disk_mb: int = LIMITS["max_temp_disk_mb"][1]  # MiB, the estimated peak of one import's work directory
    max_step_images: int = LIMITS["max_step_images"][1]  # pictures published in a recipe's steps, besides the cover
    inbox_url: str | None = None
    inbox_token: str | None = field(default=None, repr=False)
    ollama_start: tuple[str, ...] = ()
    ollama_stop: tuple[str, ...] = ()
    ca_file: Path | None = None  # trusted certificates for HTTPS to Mealie and the inbox; None: the built-in list

    def tls_verify(self) -> ssl.SSLContext | bool:
        """The ``verify`` value for an HTTPS client of Mealie or the inbox. Raises ConfigError."""
        return _tls_context(self.ca_file) if self.ca_file else True

    def require(self, *names: str) -> None:
        """Raise ConfigError listing every named setting that is not set, e.g. require("mealie_token")."""
        missing = [ENV_VARS[name] for name in names if getattr(self, name) is None]
        if missing:
            raise ConfigError(
                f"Missing configuration: {', '.join(missing)}. "
                "Set it in the environment or in the env file (template: importer.env.example)."
            )


def load_config(environ: Mapping[str, str] | None = None) -> Config:
    """Build the configuration from ``environ`` (default: the process environment) and the env file."""
    env = os.environ if environ is None else environ
    explicit_file = _get(env, ENV_FILE_VAR)
    env_file = _expand_path(ENV_FILE_VAR, explicit_file) if explicit_file else default_env_file(env)
    file_values = read_env_file(env_file, must_exist=explicit_file is not None)

    def value(name: str) -> str | None:
        var = ENV_VARS[name]
        return _get(env, var) or _get(file_values, var)

    mealie_url = value("mealie_url")
    inbox_url = value("inbox_url")
    inbox_token = value("inbox_token")
    if inbox_token is not None and not re.fullmatch(r"[A-Za-z0-9._~+/-]+=*", inbox_token):
        raise ConfigError("RECIPE_INBOX_TOKEN must be a valid Bearer token.")
    work_root = value("work_root")
    retention_days = value("retention_days")
    ca_file = _absolute_path("ca_file", raw) if (raw := value("ca_file")) else None
    if ca_file:
        _tls_context(ca_file)  # report a missing or unreadable bundle now, not at the first HTTPS request
    return Config(
        mealie_url=_http_url("mealie_url", mealie_url) if mealie_url else None,
        mealie_token=value("mealie_token"),
        inbox_url=_inbox_base(inbox_url) if inbox_url else None,
        inbox_token=inbox_token,
        ollama_url=_http_url("ollama_url", value("ollama_url") or DEFAULT_OLLAMA_URL),
        ollama_model=value("ollama_model") or DEFAULT_OLLAMA_MODEL,
        ollama_start=_command("ollama_start", value("ollama_start")),
        ollama_stop=_command("ollama_stop", value("ollama_stop")),
        ca_file=ca_file,
        work_root=(
            _absolute_path("work_root", work_root)
            if work_root
            else _xdg_dir(env, "XDG_CACHE_HOME", ".cache") / "recipe"
        ),
        env_file=env_file,
        whisper_model_dir=_xdg_dir(env, "XDG_DATA_HOME", ".local/share") / "recipe" / "models",
        retention_days=(
            _whole_number("retention_days", retention_days, 0, MAX_RETENTION_DAYS, "days")
            if retention_days else DEFAULT_RETENTION_DAYS
        ),
        **{
            name: _whole_number(name, raw, low, high, unit) if (raw := value(name)) else high
            for name, (low, high, unit) in LIMITS.items()
        },
    )


def default_env_file(env: Mapping[str, str]) -> Path:
    return _xdg_dir(env, "XDG_CONFIG_HOME", ".config") / "recipe" / "importer.env"


def read_env_file(path: Path, *, must_exist: bool) -> dict[str, str]:
    """Parse a ``KEY=VALUE`` env file. A missing file is an error only when ``must_exist``."""
    setting = ENV_FILE_VAR if must_exist else "XDG_CONFIG_HOME"
    try:
        text = path.read_text(encoding="utf-8")
    except FileNotFoundError:
        if must_exist:
            raise ConfigError(f"{ENV_FILE_VAR}: env file not found") from None
        return {}
    except (OSError, ValueError) as exc:
        raise ConfigError(f"{setting}: cannot read env file ({type(exc).__name__})") from None

    values: dict[str, str] = {}
    for number, raw in enumerate(text.splitlines(), start=1):
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        if line.startswith("export "):
            line = line.removeprefix("export ").lstrip()
        key, sep, val = line.partition("=")
        key, val = key.strip(), val.strip()
        if not sep or not _KEY.fullmatch(key):
            # Do not quote the line: it may hold a secret.
            raise ConfigError(f"{setting}: env file line {number}: expected KEY=VALUE")
        if len(val) >= 2 and val[0] == val[-1] and val[0] in "\"'":
            val = val[1:-1]
        values[key] = val
    return values


def _get(values: Mapping[str, str], key: str) -> str | None:
    return values.get(key, "").strip() or None


def _xdg_dir(env: Mapping[str, str], var: str, fallback: str) -> Path:
    # The XDG spec says relative values are invalid and must be ignored.
    value = _get(env, var)
    if value and Path(value).is_absolute():
        return _expand_path(var, value)
    try:
        return Path.home() / fallback
    except RuntimeError:
        raise ConfigError(f"{var} must be set to an absolute path when the home directory is unavailable") from None


def _http_url(name: str, value: str) -> str:
    var = ENV_VARS[name]
    try:
        parts = urlsplit(value)
        _ = parts.port  # The port is validated only when this property is read.
    except ValueError:
        raise ConfigError(f"{var} must be a valid HTTP or HTTPS URL with a valid port if specified") from None
    if parts.scheme not in ("http", "https") or not parts.hostname:
        raise ConfigError(f"{var} must be a valid HTTP or HTTPS URL with a host")
    if re.search(r"[\s\x00-\x1f\x7f]", value):
        raise ConfigError(f"{var} must not include unescaped whitespace or control characters")
    if parts.username is not None:
        raise ConfigError(f"{var} must not include a username or password")
    return value.rstrip("/")


def _inbox_base(value: str) -> str:
    url = _http_url("inbox_url", value)
    if any(char in url for char in "\\?#"):
        raise ConfigError("RECIPE_INBOX_URL must be a base URL without a query or fragment.")
    return url


def _tls_context(path: Path) -> ssl.SSLContext:
    try:
        return ssl.create_default_context(cafile=str(path))
    except (OSError, ssl.SSLError, ValueError):
        raise ConfigError(f"{ENV_VARS['ca_file']} must name a readable PEM certificate bundle") from None


def _command(name: str, value: str | None) -> tuple[str, ...]:
    if value is None:
        return ()
    try:
        args = tuple(shlex.split(value))
        if args and args[0] and not any("\0" in arg for arg in args):
            return args
    except ValueError:
        pass
    raise ConfigError(f"{ENV_VARS[name]} must be a command with valid shell-style quoting.")


def _whole_number(name: str, value: str, low: int, high: int, unit: str) -> int:
    if not re.fullmatch(r"[0-9]+", value) or not low <= int(value) <= high:
        raise ConfigError(f"{ENV_VARS[name]} must be a whole number of {unit} from {low} to {high}")
    return int(value)


def _absolute_path(name: str, value: str) -> Path:
    var = ENV_VARS[name]
    path = _expand_path(var, value)
    if not path.is_absolute():
        raise ConfigError(f"{var} must be an absolute path (~ is allowed)")
    return path


def _expand_path(var: str, value: str) -> Path:
    if "\0" in value:
        raise ConfigError(f"{var} must be a valid path")
    try:
        return Path(value).expanduser()
    except RuntimeError:
        raise ConfigError(f"{var} uses a home directory that could not be resolved") from None
