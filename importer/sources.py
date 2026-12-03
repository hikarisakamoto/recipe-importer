"""YouTube retrieval through the system yt-dlp executable.

Call fetch_metadata first, then download_caption/download_video/download_thumbnail
with the same URL and caller-managed work directory. Metadata is cached per video
in that directory; expired download URLs require a fresh work directory. No cleanup
or caption selection/parsing is performed here.

Duration and download size are checked against ``Limits`` before anything is downloaded: the caller's (configured)
limits in fetch_metadata and download_video, and the defaults, which are also the highest allowed values, whenever
cached metadata is read again.
"""

from __future__ import annotations

import json
import logging
import math
import re
import subprocess
from dataclasses import dataclass
from pathlib import Path
from time import monotonic
from urllib.parse import parse_qs, urlsplit

from .prompt_budget import estimated_tokens

# Plain HTTPS only: yt-dlp then fetches exactly the format URL _check_limits checked, never fragments or playlists.
LEGACY_VIDEO_FORMAT = (
    "bv*[height<=480][vcodec^=avc1][protocol=https]+ba[ext=m4a][protocol=https]"
    "/b[height<=480][protocol=https]"
)
# A tall 9:16 rendition gets the same pixel budget as 854×480 landscape. Height > 480
# makes these branches strictly portrait and leaves the original selection intact otherwise.
_TALL_FORMAT = "[width<=480][height>480][height<=854]"
VIDEO_FORMAT = (
    f"bv*{_TALL_FORMAT}[vcodec^=avc1][protocol=https]+ba[ext=m4a][protocol=https]"
    f"/b{_TALL_FORMAT}[protocol=https]/{LEGACY_VIDEO_FORMAT}"
)
MAX_DURATION_SECONDS = 3600  # the default and highest RECIPE_MAX_VIDEO_MINUTES (ADR 0006)
MAX_DOWNLOAD_BYTES = 512 * 1024 * 1024  # the default and highest RECIPE_MAX_DOWNLOAD_MB
_BASE_ARGS = ["yt-dlp", "--ignore-config", "--js-runtimes", "node"]
_ID = re.compile(r"[A-Za-z0-9_-]{11}")
_THUMBNAIL_SUFFIXES = (".jpg", ".jpeg", ".png", ".webp")
_LOG = logging.getLogger(__name__)
_COMMENTS_TIMEOUT = 15
_COMMENTS_FETCH_LIMIT = 5
_COMMENTS_MAX_CHARS = 3000
_COMMENTS_MAX_TOKENS = 1500


class SourceError(Exception):
    """Invalid source or retrieval failure, with an actionable message."""


@dataclass(frozen=True)
class Limits:
    """What one video may cost, from RECIPE_MAX_VIDEO_MINUTES and RECIPE_MAX_DOWNLOAD_MB; at most the defaults."""

    max_duration_seconds: int = MAX_DURATION_SECONDS
    max_download_bytes: int = MAX_DOWNLOAD_BYTES


@dataclass(frozen=True)
class CreatorComment:
    """Only the evidence allowed to leave the anonymous comment lookup."""

    text: str
    pinned: bool
    excerpted: bool


def canonicalise_url(url: str) -> str:
    """Accept HTTP(S) YouTube video URLs, preserving the case-sensitive id."""
    try:
        parts = urlsplit(url)
        if (
            parts.scheme not in ("http", "https")
            or parts.netloc.lower() not in ("youtube.com", "www.youtube.com", "m.youtube.com", "youtu.be")
            or any(char.isspace() for char in url)
        ):
            raise ValueError
        if parts.netloc.lower() == "youtu.be":
            video_id = parts.path.removeprefix("/")
        elif parts.path == "/watch":
            ids = parse_qs(parts.query, keep_blank_values=True).get("v", [])
            video_id = ids[0] if len(ids) == 1 else ""
        else:
            match = re.fullmatch(r"/(?:shorts|live)/([A-Za-z0-9_-]{11})", parts.path)
            video_id = match[1] if match else ""
        if not _ID.fullmatch(video_id):
            raise ValueError
    except ValueError:
        raise SourceError(
            "Use an http(s) YouTube watch, youtu.be, shorts or live video URL "
            "with one valid 11-character video id."
        ) from None
    return f"https://www.youtube.com/watch?v={video_id}"


def _paths(url: str, work_dir: Path) -> tuple[str, Path, str]:
    video_id = canonicalise_url(url).rsplit("=", 1)[1]
    work_dir = work_dir.resolve()
    if not work_dir.is_dir():
        raise SourceError("Create the import work directory before retrieving a source.")
    return video_id, work_dir / f"{video_id}.info.json", f"{video_id}.%(ext)s"


def _run(args: list[str], *, cwd: Path, timeout: int, step: str) -> None:
    started = monotonic()
    try:
        subprocess.run(
            _BASE_ARGS + args, cwd=cwd, check=True, capture_output=True, text=True, timeout=timeout,
        )
    except FileNotFoundError:
        _LOG.info("yt-dlp %s failed cause=FileNotFoundError", step)
        raise SourceError("yt-dlp was not found; install the system yt-dlp and Node.js packages.") from None
    except subprocess.TimeoutExpired:
        _LOG.info("yt-dlp %s failed cause=TimeoutExpired timeout_s=%d", step, timeout)
        raise SourceError("yt-dlp timed out; check connectivity and retry in a fresh work directory.") from None
    except subprocess.CalledProcessError as exc:
        _LOG.info("yt-dlp %s failed exit=%d elapsed_s=%.3f", step, exc.returncode, monotonic() - started)
        for line in reversed((exc.stderr or "").splitlines()):
            line = line.strip()
            if line.startswith("ERROR:"):
                # A URL may contain ")", so only the brackets that end it stay outside the hidden part.
                cause = re.sub(r"https?://\S+?(?=\)*(?:\s|$))", "<url>", line, flags=re.IGNORECASE)
                if len(cause) > 200:
                    cause = cause[:197] + "..."
                message = f"yt-dlp failed (exit {exc.returncode}): {cause}"
                if step == "video" and re.match(r"ERROR: unable to download video data: HTTP Error 403\b", cause):
                    message += (
                        ". The media server refused the download. Retry the import once in a fresh work directory "
                        "to fetch new media URLs. If it still fails, check that the video is playable."
                    )
                raise SourceError(message) from None
        raise SourceError(
            f"yt-dlp failed (exit {exc.returncode}); check video availability, connectivity, "
            "and the system yt-dlp/Node.js installation, then retry in a fresh work directory."
        ) from None
    except OSError as exc:
        _LOG.info("yt-dlp %s failed cause=%s", step, type(exc).__name__)
        raise SourceError("Cannot run yt-dlp; check executable and work-directory permissions.") from None
    _LOG.info("yt-dlp %s succeeded elapsed_s=%.3f", step, monotonic() - started)


def _positive_number(value: object) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value) and value > 0


def is_portrait(metadata: dict) -> bool:
    """Whether the selected video format has known dimensions and is taller than wide."""
    width, height = metadata.get("width"), metadata.get("height")
    return _positive_number(width) and _positive_number(height) and height > width


def _check_download_url(url: object, kind: str) -> None:
    if isinstance(url, str):
        try:
            parts = urlsplit(url)
            if parts.scheme in ("http", "https") and parts.hostname:
                return
        except ValueError:
            pass
    raise SourceError(f"The {kind} URL must use HTTP or HTTPS; fetch metadata in a fresh work directory.")


def _check_limits(info: dict, limits: Limits) -> None:
    duration = info.get("duration")
    if info.get("is_live") or info.get("live_status") in ("is_live", "is_upcoming"):
        raise SourceError("Wait until the live video has finished before importing it.")
    if not _positive_number(duration):
        raise SourceError("Video duration is missing or invalid; retry metadata retrieval in a fresh work directory.")
    if duration > limits.max_duration_seconds:
        raise SourceError(
            f"Video exceeds the maximum duration of {limits.max_duration_seconds / 60:g} minutes "
            "(RECIPE_MAX_VIDEO_MINUTES); use a shorter video."
        )
    total = _estimate(info, duration)
    if total > limits.max_download_bytes:
        raise SourceError(
            f"Video exceeds the maximum download size of {limits.max_download_bytes / 2**20:g} MiB "
            "(RECIPE_MAX_DOWNLOAD_MB); use a smaller video."
        )

    # yt-dlp selects from the full format list again when loading cached metadata.
    available = info.get("formats") or []
    if not isinstance(available, list) or any(not isinstance(fmt, dict) for fmt in available):
        raise SourceError("Invalid available formats; retry metadata retrieval in a fresh work directory.")
    for fmt in [info, *(info.get("requested_formats") or []), *available]:
        if "url" in fmt:
            _check_download_url(fmt["url"], "format")


def download_estimate(metadata: dict) -> int:
    """Estimated bytes of the selected streams (see fetch_metadata), from metadata that fetch_metadata returned."""
    return math.ceil(_estimate(metadata, metadata["duration"]))


def _estimate(info: dict, duration: float) -> float:
    formats = info.get("requested_formats") or [info]
    if not isinstance(formats, list):
        raise SourceError("Invalid selected formats; retry metadata retrieval in a fresh work directory.")
    total = 0
    for fmt in formats:
        if not isinstance(fmt, dict):
            raise SourceError("Invalid selected format; retry metadata retrieval in a fresh work directory.")
        size = fmt.get("filesize") or fmt.get("filesize_approx")
        if not _positive_number(size):
            bitrate = fmt.get("tbr")
            if not _positive_number(bitrate):
                raise SourceError("Cannot estimate download size from metadata; use a video with size or bitrate metadata.")
            size = bitrate * 1000 / 8 * duration
        total += size
    return total


def _read_metadata(path: Path, video_id: str, limits: Limits = Limits()) -> dict:
    try:
        info = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeError, ValueError):
        raise SourceError("Cannot read video metadata; fetch metadata in a fresh work directory first.") from None
    if not isinstance(info, dict) or info.get("id") != video_id or info.get("_type", "video") != "video":
        raise SourceError("Metadata does not describe the requested video; use a fresh work directory.")
    _check_limits(info, limits)
    return info


def fetch_metadata(url: str, work_dir: Path, *, limits: Limits = Limits()) -> dict:
    """Fetch once per directory, returning yt-dlp metadata after resource checks against ``limits``.

    Size is the sum of selected streams, using filesize, filesize_approx, then
    duration * tbr. Unknown sizes fail closed; estimates are not exact byte caps.
    """
    video_id, info_path, template = _paths(url, work_dir)
    if not info_path.exists():
        # Keep the individual selected streams so the size check sums both.
        _run([
            "--no-playlist", "--skip-download", "--write-info-json", "--no-clean-info-json",
            "-f", VIDEO_FORMAT, "-o", template, "--", video_id,
        ], cwd=info_path.parent, timeout=180, step="metadata")
    return _read_metadata(info_path, video_id, limits)


def fetch_creator_comments(metadata: dict) -> tuple[CreatorComment, ...]:
    """Look up optional comments using only the video ID and channel ID from validated metadata."""
    video_id = metadata["id"]
    try:
        result = subprocess.run(
            _BASE_ARGS + [
                "--no-cache-dir", "--no-plugin-dirs", "--no-playlist", "--skip-download", "--socket-timeout", "8",
                "--extractor-retries", "0", "--retries", "0", "--ignore-no-formats-error",
                "--write-comments", "--extractor-args",
                f"youtube:max_comments={_COMMENTS_FETCH_LIMIT},all,0,0,1;comment_sort=top;"
                "player_client=web;player_skip=configs,js,webpage",
                "-J", "--", video_id,
            ],
            check=True, capture_output=True, timeout=_COMMENTS_TIMEOUT,
        )
        info = json.loads(result.stdout)
        if not isinstance(info, dict) or info.get("id") != video_id or not isinstance(info.get("comments"), list):
            raise ValueError
        return _creator_comments(info["comments"], metadata.get("channel_id"))
    except (OSError, subprocess.SubprocessError, ValueError, RecursionError):
        # Neither stdout nor stderr (including any exception that carries them) is safe to log.
        _LOG.warning("Creator comments unavailable; continuing without them.")
        return ()


def _creator_comments(rows: list, channel_id: str | None) -> tuple[CreatorComment, ...]:
    eligible = []
    for row in rows[:_COMMENTS_FETCH_LIMIT]:
        if not isinstance(row, dict) or row.get("parent") != "root" or row.get("author_is_uploader") is not True:
            continue
        author_id, text = row.get("author_id"), row.get("text")
        if (channel_id and author_id and author_id != channel_id) or not isinstance(text, str) or not text.strip():
            continue
        text.encode("utf-8")  # JSON can decode an isolated surrogate; reject it before constructing prompts.
        eligible.append((row.get("is_pinned") is True, text.strip()))

    kept = []
    seen = set()
    chars_left, tokens_left = _COMMENTS_MAX_CHARS, _COMMENTS_MAX_TOKENS
    for pinned, text in sorted(eligible, key=lambda item: item[0], reverse=True):
        if text in seen:
            continue
        clipped = _clip_comment(text, chars_left, tokens_left)
        if not clipped or clipped in seen:
            continue
        kept.append(CreatorComment(clipped, pinned, clipped != text))
        seen.update((text, clipped))
        chars_left -= len(clipped)
        tokens_left -= estimated_tokens(clipped)
        if len(kept) == 2 or not (chars_left and tokens_left):
            break
    return tuple(kept)


def _clip_comment(text: str, chars: int, tokens: int) -> str:
    low, high = 0, min(len(text), chars)
    while low < high:
        middle = (low + high + 1) // 2
        if estimated_tokens(text[:middle]) <= tokens:
            low = middle
        else:
            high = middle - 1
    prefix = text[:low]
    if low == len(text):
        return text
    if "\n" in prefix and text[low] != "\n":
        prefix = prefix.rsplit("\n", 1)[0]
    elif prefix and not (prefix[-1].isspace() or text[low].isspace()):
        words = prefix.rsplit(None, 1)
        if len(words) == 2:
            prefix = words[0]
    return prefix.rstrip()


def caption_metadata(metadata: dict) -> tuple[dict[str, list[dict]], dict[str, list[dict]]]:
    """Validate and return the manual and automatic caption groups."""
    advice = "Fetch metadata in a fresh work directory."
    if not isinstance(metadata, dict):
        raise SourceError(f"Invalid caption metadata: expected a video metadata object. {advice}")
    groups = []
    for field in ("subtitles", "automatic_captions"):
        tracks = metadata.get(field)
        if tracks is None:
            tracks = {}
        if not isinstance(tracks, dict):
            raise SourceError(f"Invalid caption metadata: {field} must be an object. {advice}")
        for key, formats in tracks.items():
            if not isinstance(key, str) or not isinstance(formats, list) or any(
                not isinstance(track, dict) for track in formats
            ):
                raise SourceError(
                    f"Invalid caption metadata: {field} must map language keys to lists of format objects. {advice}"
                )
            if any(
                not isinstance(track.get("url"), str) or not track["url"]
                for track in formats if track.get("ext") == "json3"
            ):
                raise SourceError(f"Invalid caption metadata: {field} has a json3 format without a URL. {advice}")
        groups.append(tracks)
    return groups[0], groups[1]


def caption_json3_error(formats: list[dict]) -> str | None:
    """Describe why a validated track cannot provide original json3 captions."""
    urls = [track["url"] for track in formats if track.get("ext") == "json3"]
    if not urls:
        return "The chosen caption key has no original json3 track; choose another key or use local ASR."
    try:
        if any("tlang" in parse_qs(urlsplit(url).query, keep_blank_values=True) for url in urls):
            return "Machine-translated caption tracks are not supported; choose an original track."
    except ValueError:
        return "Invalid json3 caption URL; fetch metadata in a fresh work directory or choose another track."
    return None


def download_caption(url: str, track_key: str, work_dir: Path) -> Path:
    """Download exactly one manual or original automatic json3 caption track.

    The caller chooses the key. Manual tracks take precedence for identical
    keys. Automatic keys must end in -orig; any json3 URL with tlang is refused.
    """
    video_id, info_path, template = _paths(url, work_dir)
    info = _read_metadata(info_path, video_id)
    if not re.fullmatch(r"[A-Za-z0-9_-]+", track_key):
        raise SourceError("Choose one exact caption language key from the video metadata.")
    manual, automatic = caption_metadata(info)
    tracks = manual.get(track_key)
    flag = "--write-subs"
    if not tracks:
        tracks = automatic.get(track_key) if track_key.endswith("-orig") else None
        flag = "--write-auto-subs"
    error = caption_json3_error(tracks or [])
    if error:
        raise SourceError(error)
    # Disallow yt-dlp's internal webpage_url re-extraction on cached-download
    # failure: metadata (and the preflight checks) must not be bypassed.
    _run([
        "--load-info-json", info_path.name, "--use-extractors", "^$",
        "--skip-download", flag,
        "--sub-langs", f"^{track_key}$", "--sub-format", "json3",
        "-o", template, "--", video_id,
    ], cwd=info_path.parent, timeout=180, step="captions")
    return _require_output(info_path.parent / f"{video_id}.{track_key}.json3")


def download_video(url: str, work_dir: Path, *, limits: Limits = Limits()) -> Path:
    """Download the checked video format and original audio as MP4, refusing more than ``limits`` allow."""
    video_id, info_path, template = _paths(url, work_dir)
    info = _read_metadata(info_path, video_id, limits)
    # Older caches only estimated the <=480-high selection. Don't reselect a taller stream
    # after checking that estimate. New caches only need the new selector if it chose a tall stream.
    selector = VIDEO_FORMAT if is_portrait(info) and info["height"] > 480 else LEGACY_VIDEO_FORMAT
    # yt-dlp's own FFmpeg steps would autodetect the downloaded parts and follow a manifest disguised as media:
    # the merger reads each part as MP4 only, and the fixup remuxes, which only adjust container details, are off.
    _run([
        "--load-info-json", info_path.name, "--use-extractors", "^$", "-f", selector,
        "--merge-output-format", "mp4", "--ppa", "Merger+ffmpeg_i:-f mp4", "--fixup", "never",
        "--max-filesize", str(limits.max_download_bytes), "-o", template, "--", video_id,
    ], cwd=info_path.parent, timeout=900, step="video")
    return _require_output(info_path.parent / f"{video_id}.mp4")


def download_thumbnail(url: str, work_dir: Path) -> Path | None:
    """Download the best thumbnail the cached metadata lists, or return None if it lists none.

    For the cover fallback (docs/FINDINGS.md §5). yt-dlp tries the listed thumbnails from best to worst and keeps
    the format it gets (usually WebP or JPEG), saved as ``<id>.thumbnail.<ext>``. Only a .jpg, .jpeg, .png or
    .webp file is returned; any other extension raises SourceError.
    """
    video_id, info_path, template = _paths(url, work_dir)
    info = _read_metadata(info_path, video_id)
    thumbnails = info.get("thumbnails")
    if not isinstance(thumbnails, list) or not thumbnails:
        return None
    for thumbnail in thumbnails:
        _check_download_url(thumbnail.get("url") if isinstance(thumbnail, dict) else None, "thumbnail")
    _run([
        "--load-info-json", info_path.name, "--use-extractors", "^$", "--skip-download", "--write-thumbnail",
        "-o", template, "-o", f"thumbnail:{video_id}.thumbnail.%(ext)s", "--", video_id,
    ], cwd=info_path.parent, timeout=180, step="thumbnail")
    # yt-dlp writes <id>.<ext> and then moves it here, so only a complete download matches.
    found = list(info_path.parent.glob(f"{video_id}.thumbnail.*"))
    if len(found) != 1:
        raise SourceError("yt-dlp did not produce one thumbnail file; check thumbnail availability and retry.")
    # The extension comes from the metadata, and yt-dlp also allows playlists (m3u8, mpd) that FFmpeg would follow.
    if found[0].suffix.lower() not in _THUMBNAIL_SUFFIXES:
        raise SourceError("The thumbnail is not a JPEG, PNG or WebP file, so it is not used as the cover.")
    return _require_output(found[0])


def _require_output(path: Path) -> Path:
    try:
        if path.is_file() and (size := path.stat().st_size) > 0:
            _LOG.info("yt-dlp output bytes=%d", size)
            return path
    except OSError:
        pass
    raise SourceError("yt-dlp did not produce the requested file; check format availability and retry.")
