"""FFmpeg media processing: timestamped frame sampling, the cover image, and audio for transcription.

Runs the system ``ffmpeg``/``ffprobe`` with argument lists, never through a shell. Every failure raises MediaError
with a short, actionable message; at most the last line of FFmpeg's stderr is quoted.

Frames are picked with a ``select`` filter and labelled with the ``showinfo`` pts, which matches the frame content
within one frame; ``fps=1/N`` mislabels frames by about half an interval. Cover policy and measurements:
docs/FINDINGS.md §5.
"""

from __future__ import annotations

import json
import logging
import math
import os
import re
import subprocess
from dataclasses import dataclass
from fractions import Fraction
from pathlib import Path
from time import monotonic

FRAME_INTERVAL_SECONDS = 10.0
SHORT_VIDEO_SECONDS = 60
SHORT_FRAME_TARGET = 16
MIN_SHORT_FRAME_INTERVAL_SECONDS = 2.0
MAX_FRAMES = 60
SCENE_EDGE = 768  # longest edge for scene and cover judgement (docs/decisions/0004)
READ_EDGE = 1280  # longest edge for frames whose text must be read (docs/decisions/0004)
JPEG_QSCALE = 6  # FFmpeg -q:v 6 ≈ JPEG quality 80 (ImageMagick estimates 79)
COVER_EDGE = 1280  # longest edge of the cover (PROJECT.md §10); smaller sources keep their size
STEP_IMAGE_EDGE = 960  # longest edge of a step picture (PROJECT.md §10); smaller sources keep their size
STEP_IMAGE_QUALITY = 75  # WebP quality of a step picture (PROJECT.md §10); Mealie stores it as uploaded
# Two pictures at least this similar (SSIM of 160x90 grayscale copies) show the same shot. On test video V1, frames
# of the same shot scored 0.42-0.78 and frames of different actions at most 0.27 (docs/FINDINGS.md §5).
NEAR_DUPLICATE_SSIM = 0.4
TIMEOUT_SECONDS = 900
_LOG = logging.getLogger(__name__)

# Anchored to line starts: stderr also holds FFmpeg's dump of the input's metadata tags, which FFmpeg indents
# (continuation lines too), so text inside the video file cannot pose as a showinfo log line.
_SHOWINFO_PREFIX = r"^\[Parsed_showinfo_\d+ @ 0x[0-9a-fA-F]+\] "
_SHOWINFO_FRAME = re.compile(_SHOWINFO_PREFIX + r"n:\s*(\d+) pts:\s*(-?\d+) ", re.MULTILINE)
_SHOWINFO_TIME_BASE = re.compile(_SHOWINFO_PREFIX + r"config in time_base: (\d+)/(\d+)", re.MULTILINE)


class MediaError(Exception):
    """A media file could not be processed; the message says what to check."""


@dataclass(frozen=True)
class Frame:
    path: Path
    timestamp_seconds: int  # whole-second label for the model and the recipe contract (rounded pts)
    pts_seconds: float  # exact presentation time from showinfo, to extract the same frame again later


def frame_interval(duration_seconds: float | None) -> float:
    """Prefer a denser grid for videos up to one minute; keep the usual grid otherwise."""
    if duration_seconds is not None and 0 < duration_seconds <= SHORT_VIDEO_SECONDS:
        return max(MIN_SHORT_FRAME_INTERVAL_SECONDS, duration_seconds / SHORT_FRAME_TARGET)
    return FRAME_INTERVAL_SECONDS


def extract_frames(
    video: Path,
    out_dir: Path,
    *,
    longest_edge: int = SCENE_EDGE,
    interval_seconds: float = FRAME_INTERVAL_SECONDS,
    max_frames: int = MAX_FRAMES,
    allow_upscale: bool = False,
) -> list[Frame]:
    """Sample JPEG frames every ``interval_seconds`` (first frame at 0 s), in time order.

    When the interval would give more than ``max_frames`` frames, the spacing grows to spread ``max_frames`` frames
    evenly over the whole video instead of cutting off the end. Frames are scaled to ``longest_edge`` (aspect ratio
    kept) and never upscaled unless ``allow_upscale`` is set (ADR 0004 measured better text reading at 1280 px even
    when upscaled from 480p). ``out_dir`` is created if needed and must be empty; calls with different sizes need
    different directories. Files are named ``t<seconds>.jpg``.
    """
    if isinstance(longest_edge, bool) or not isinstance(longest_edge, int) or not 16 <= longest_edge <= 4096:
        raise MediaError("Frame size must be a whole number of pixels between 16 and 4096.")
    if isinstance(interval_seconds, bool) or not (math.isfinite(interval_seconds) and interval_seconds >= 1):
        raise MediaError("Frame interval must be at least 1 second (frames are labelled in whole seconds).")
    if isinstance(max_frames, bool) or not isinstance(max_frames, int) or max_frames < 1:
        raise MediaError("Frame cap must be a whole number of at least 1.")

    video = _existing_file(video)
    duration = _video_duration(video)
    spacing = max(float(interval_seconds), duration / max_frames)

    out_dir = out_dir.resolve()
    try:
        out_dir.mkdir(exist_ok=True)
        if any(out_dir.iterdir()):
            raise MediaError(f"Frame directory is not empty: {out_dir}. Use a new directory for each extraction.")
    except OSError as exc:
        raise MediaError(f"Cannot use frame directory {out_dir}: {exc.strerror}.") from None

    step = f"{spacing:.6f}"
    filters = ",".join([
        f"select='eq(n\\,0)+gt(floor(t/{step})\\,floor(prev_t/{step}))'",
        "showinfo",
        _scale(longest_edge, allow_upscale=allow_upscale),
    ])
    pattern = str(out_dir).replace("%", "%%") + "/raw-%06d.jpg"  # image2 treats % in the path as a pattern
    try:
        result = _run([
            "ffmpeg", "-nostdin", "-hide_banner", "-loglevel", "info",
            *_video_input(video), "-map", "0:v:0", "-vf", filters, "-fps_mode", "vfr",
            "-q:v", str(JPEG_QSCALE), "-frames:v", str(max_frames), "-start_number", "0", "-f", "image2",
            f"file:{pattern}",
        ], action=f"extract frames from {video.name}")
        frames = _collect_frames(result.stderr, out_dir)
        _LOG.info("Frames extracted count=%d", len(frames))
        return frames
    except BaseException:
        for leftover in [*out_dir.glob("raw-*.jpg"), *out_dir.glob("t*.jpg")]:
            leftover.unlink(missing_ok=True)
        raise


def extract_audio(video: Path, dest: Path) -> Path:
    """Write the first audio track as 16 kHz mono 16-bit PCM WAV (whisper.cpp input); returns ``dest``.

    ``dest`` is replaced only when FFmpeg succeeds; a failed run leaves no partial file.
    """
    video = _existing_file(video)
    if not any(stream.get("codec_type") == "audio" for stream in _probe(video)["streams"]):
        raise MediaError(f"{video.name} has no audio track, so there is nothing to transcribe.")
    return _write_atomically(
        dest,
        [*_video_input(video), "-map", "0:a:0", "-ac", "1", "-ar", "16000", "-c:a", "pcm_s16le", "-f", "wav"],
        action=f"extract audio from {video.name}",
    )


def is_landscape_thumbnail(path: Path) -> bool:
    """Whether this JPEG, PNG or WebP is wider than tall after FFmpeg's autorotation."""
    path = _existing_file(path)
    result = _run([
        "ffmpeg", "-nostdin", "-hide_banner", "-loglevel", "info",
        "-f", _image_demuxer(path), "-i", _input(path), "-map", "0:v:0",
        "-vf", "showinfo", "-frames:v", "1", "-f", "null", "-",
    ], action=f"read the dimensions of {path.name}")
    size = re.search(_SHOWINFO_PREFIX + r"n:\s*0 .*?\bs:(\d+)x(\d+)\b", result.stderr, re.MULTILINE)
    return size is not None and int(size[1]) > int(size[2])


def write_cover(
    dest: Path,
    *,
    video: Path,
    frames: list[Frame],
    cover_timestamp: int | None,
    thumbnail: Path | None,
) -> Path | None:
    """Write the recipe cover as a metadata-free PNG at ``dest`` and return it, or return None if there is none.

    Extract the selected cover frame from ``video``: ``cover_timestamp`` must match one of the sampled ``frames``.
    Otherwise use ``thumbnail`` (a JPEG, PNG or WebP image), or return None if neither is available. Longest edge at
    most ``COVER_EDGE``, aspect ratio kept, never upscaled. PNG adds no second lossy step before Mealie re-encodes
    the upload to WebP (docs/decisions/0003).
    """
    if dest.suffix.lower() != ".png":
        raise MediaError(f"The cover is written as PNG; name it *.png, not {dest.name}.")
    frame = next((f for f in frames if f.timestamp_seconds == cover_timestamp), None)
    if frame is not None:
        video = _existing_file(video)
        source = _frame_source(video, frame)
        action = f"extract the cover at {frame.timestamp_seconds} s from {video.name}"
    elif thumbnail is not None:
        thumbnail = _existing_file(thumbnail)
        source = ["-f", _image_demuxer(thumbnail), "-i", _input(thumbnail)]
        action = f"convert the thumbnail {thumbnail.name} into the cover"
    else:
        return None
    return _write_atomically(
        dest,
        [*source, "-map", "0:v:0", "-frames:v", "1", "-vf", _picture_filters(COVER_EDGE),
         "-c:v", "png", "-update", "1", "-f", "image2"],
        action=action,
    )


def select_step_frames(
    frames: list[Frame], steps: list[int | None], *, cover_timestamp: int | None, limit: int,
) -> list[tuple[int, Frame]]:
    """Choose the steps that get a picture, as (step number from 1, frame) in step order (PROJECT.md §10).

    ``steps`` holds each step's ``imageTimestampSeconds``; only times of the ``frames`` that were sent count. A step
    gets no picture when its frame is the cover's or an earlier step's, or when it looks nearly the same as the cover
    frame or the previous chosen picture (``NEAR_DUPLICATE_SSIM``). Of the rest, at most ``limit`` are kept, one
    from each of ``limit`` equal runs of them, so the pictures spread over the recipe.
    """
    if limit <= 0:
        return []
    by_time = {frame.timestamp_seconds: frame for frame in frames}
    cover = by_time.get(cover_timestamp) if cover_timestamp is not None else None
    used = {cover_timestamp} if cover is not None else set()
    chosen: list[tuple[int, Frame]] = []
    for number, timestamp in enumerate(steps, start=1):
        frame = by_time.get(timestamp) if timestamp is not None else None
        if frame is None or timestamp in used:
            continue
        used.add(timestamp)
        earlier = [other for other in (cover, chosen[-1][1] if chosen else None) if other is not None]
        if any(similarity(frame.path, other.path) >= NEAR_DUPLICATE_SSIM for other in earlier):
            continue
        chosen.append((number, frame))
    if len(chosen) > limit:
        chosen = [chosen[(2 * index + 1) * len(chosen) // (2 * limit)] for index in range(limit)]
    return chosen


def write_step_images(out_dir: Path, *, video: Path, chosen: list[tuple[int, Frame]]) -> dict[int, Path]:
    """Write each chosen step's picture as ``step-<number>.webp`` in ``out_dir``; return them by step number.

    Each frame is taken again from ``video`` at its exact pts, longest edge at most ``STEP_IMAGE_EDGE``, never
    upscaled, WebP at ``STEP_IMAGE_QUALITY`` without metadata: Mealie stores assets byte for byte (docs/FINDINGS.md §4).
    """
    if not chosen:
        return {}
    video = _existing_file(video)
    try:
        out_dir.mkdir(parents=True, exist_ok=True)
    except OSError as exc:
        raise MediaError(f"Cannot create {out_dir}: {exc.strerror}.") from None
    return {
        number: _write_atomically(
            out_dir / f"step-{number}.webp",
            [*_frame_source(video, frame), "-map", "0:v:0", "-frames:v", "1",
             "-vf", _picture_filters(STEP_IMAGE_EDGE), "-c:v", "libwebp", "-quality", str(STEP_IMAGE_QUALITY),
             "-f", "webp"],
            action=f"extract the picture of step {number} at {frame.timestamp_seconds} s from {video.name}",
        )
        for number, frame in chosen
    }


def similarity(first: Path, second: Path) -> float:
    """SSIM of two JPEG, PNG or WebP pictures compared as 160x90 grayscale: 1.0 is identical."""
    result = _run([
        "ffmpeg", "-nostdin", "-hide_banner", "-loglevel", "info",
        "-f", _image_demuxer(first), "-i", _input(_existing_file(first)),
        "-f", _image_demuxer(second), "-i", _input(_existing_file(second)),
        "-lavfi", "[0:v]scale=160:90,format=gray[a];[1:v]scale=160:90,format=gray[b];[a][b]ssim",
        "-f", "null", "-",
    ], action=f"compare {first.name} with {second.name}")
    match = re.search(r" All:([+-]?[0-9.]+)", result.stderr)
    if match is None:
        raise MediaError(f"Cannot compare {first.name} with {second.name}: FFmpeg reported no SSIM.")
    return float(match[1])


def _collect_frames(stderr: str, out_dir: Path) -> list[Frame]:
    time_base = _SHOWINFO_TIME_BASE.search(stderr)
    entries = [(int(n), int(pts)) for n, pts in _SHOWINFO_FRAME.findall(stderr)]
    raw_files = sorted(out_dir.glob("raw-*.jpg"))
    if time_base is None or len(entries) != len(raw_files) or [n for n, _ in entries] != list(range(len(entries))):
        raise MediaError("FFmpeg output did not match its frame log; check the ffmpeg installation and retry.")
    base = Fraction(int(time_base[1]), int(time_base[2]))

    frames: list[Frame] = []
    for n, pts in entries:
        raw = out_dir / f"raw-{n:06d}.jpg"
        seconds = pts * base
        label = math.floor(seconds + Fraction(1, 2))
        if frames and label == frames[-1].timestamp_seconds:
            raw.unlink()  # same whole-second label only on sparse (< 2 fps) video; keep the first
            continue
        path = out_dir / f"t{label:05d}.jpg"
        raw.rename(path)
        frames.append(Frame(path=path, timestamp_seconds=label, pts_seconds=float(seconds)))
    return frames


def _video_duration(video: Path) -> float:
    info = _probe(video)
    stream = next((s for s in info["streams"] if s.get("codec_type") == "video"), None)
    if stream is None:
        raise MediaError(f"{video.name} has no video track; download the video again.")
    for value in (stream.get("duration"), info.get("format", {}).get("duration")):
        try:
            duration = float(value)
        except (TypeError, ValueError):
            continue
        if math.isfinite(duration) and duration > 0:
            return duration
    raise MediaError(f"Cannot determine the duration of {video.name}; download the video again.")


def _probe(video: Path) -> dict:
    result = _run([
        "ffprobe", "-v", "error", "-show_entries", "stream=codec_type,duration:format=duration",
        "-of", "json", *_video_input(video),
    ], action=f"read {video.name}")
    try:
        info = json.loads(result.stdout)
    except ValueError:
        info = None
    if not isinstance(info, dict) or not isinstance(info.get("streams"), list):
        raise MediaError(f"ffprobe returned no stream list for {video.name}; check that it is a complete video file.")
    return info


def _frame_source(video: Path, frame: Frame) -> list[str]:
    # Seek just before the exact pts: FFmpeg then outputs the first frame at or after it, i.e. that frame.
    return ["-ss", f"{max(frame.pts_seconds - 0.001, 0):.6f}", *_video_input(video)]


def _picture_filters(edge: int) -> str:
    # Strip EXIF after FFmpeg's autorotation. The sidedata filter needs the numeric AV_FRAME_DATA_EXIF
    # value (31); deleting all side data would also drop the ICC profile. Drop stereo and HDR tags too.
    return ",".join([
        _scale(edge, allow_upscale=False),
        "sidedata=mode=delete:type=31",
        "sidedata=mode=delete:type=STEREO3D",
        "sidedata=mode=delete:type=CONTENT_LIGHT_LEVEL",
        "sidedata=mode=delete:type=MASTERING_DISPLAY_METADATA",
    ])


def _scale(edge: int, *, allow_upscale: bool) -> str:
    """Scale filter for a longest edge of ``edge`` px; -2 keeps the aspect ratio with an even size."""
    width = f"if(gte(iw,ih),{edge},-2)" if allow_upscale else f"if(gte(iw,ih),min({edge},iw),-2)"
    height = f"if(gte(iw,ih),-2,{edge})" if allow_upscale else f"if(gte(iw,ih),-2,min({edge},ih))"
    return f"scale=w='{width}':h='{height}':flags=lanczos"


def _write_atomically(dest: Path, args: list[str], *, action: str) -> Path:
    """Run FFmpeg into ``dest`` via a partial file, without copying container metadata."""
    dest = dest.resolve()
    partial = dest.with_name(dest.name + ".part")
    try:
        _run([
            "ffmpeg", "-nostdin", "-hide_banner", "-loglevel", "error", "-y", *args,
            "-map_metadata", "-1", "-fflags", "+bitexact", "-flags", "+bitexact", f"file:{partial}",
        ], action=action)
        if not partial.is_file() or (size := partial.stat().st_size) == 0:
            raise MediaError(f"Cannot {action}: FFmpeg wrote no output.")
        os.replace(partial, dest)
        _LOG.info("FFmpeg output bytes=%d", size)
    except OSError as exc:
        partial.unlink(missing_ok=True)
        raise MediaError(f"Cannot write {dest}: {exc.strerror}.") from None
    except BaseException:
        partial.unlink(missing_ok=True)
        raise
    return dest


def _image_demuxer(path: Path) -> str:
    # Chosen from the file signature and forced with -f, so FFmpeg never probes the file: a playlist (HLS, DASH,
    # ffconcat) cannot make it read other media, whatever the file is called.
    try:
        with path.open("rb") as file:
            head = file.read(12)
    except OSError as exc:
        raise MediaError(f"Cannot read {path}: {exc.strerror}.") from None
    if head.startswith(b"\xff\xd8\xff"):
        return "jpeg_pipe"
    if head.startswith(b"\x89PNG\r\n\x1a\n"):
        return "png_pipe"
    if head[:4] == b"RIFF" and head[8:12] == b"WEBP":
        return "webp_pipe"
    raise MediaError(f"The thumbnail {path.name} is not a JPEG, PNG or WebP image, so it cannot be the cover.")


def _existing_file(path: Path) -> Path:
    path = path.resolve()
    if not path.is_file():
        raise MediaError(f"File not found: {path}")
    return path


def _input(path: Path) -> str:
    # The file: protocol stops FFmpeg from reading anything in the path as another protocol or an option.
    return f"file:{path}"


def _video_input(path: Path) -> list[str]:
    # The downloader produces MP4; autodetection could open a playlist disguised as that file.
    return ["-f", "mp4", "-i", _input(path)]


def _run(args: list[str], *, action: str) -> subprocess.CompletedProcess[str]:
    tool = args[0]
    started = monotonic()
    try:
        result = subprocess.run(
            args, check=True, capture_output=True, text=True, errors="replace", timeout=TIMEOUT_SECONDS,
        )
    except FileNotFoundError:
        _LOG.info("%s failed cause=FileNotFoundError", tool)
        raise MediaError(f"{tool} was not found; install the system ffmpeg package.") from None
    except subprocess.TimeoutExpired:
        _LOG.info("%s failed cause=TimeoutExpired timeout_s=%d", tool, TIMEOUT_SECONDS)
        raise MediaError(f"Cannot {action}: {tool} timed out after {TIMEOUT_SECONDS} s.") from None
    except subprocess.CalledProcessError as exc:
        _LOG.info("%s failed exit=%d elapsed_s=%.3f", tool, exc.returncode, monotonic() - started)
        raise MediaError(
            f"Cannot {action}: {tool} exited with code {exc.returncode} ({_last_line(exc.stderr)}). "
            "Check that the file is a complete video; download it again if needed."
        ) from None
    except OSError as exc:
        _LOG.info("%s failed cause=%s", tool, type(exc).__name__)
        raise MediaError(f"Cannot {action}: {tool} could not run ({exc.strerror}).") from None
    _LOG.info("%s succeeded elapsed_s=%.3f", tool, monotonic() - started)
    return result


def _last_line(stderr: str | None) -> str:
    lines = [line.strip() for line in (stderr or "").splitlines() if line.strip()]
    if not lines:
        return "no error output"
    return lines[-1] if len(lines[-1]) <= 200 else lines[-1][:197] + "..."
