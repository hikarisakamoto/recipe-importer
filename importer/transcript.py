"""Build timestamped transcripts from YouTube captions or local Whisper.

Automatic captions are evidence for cross-checking local ASR (ADR 0005).
The caller decides how to use each source.
"""

from __future__ import annotations

import contextlib
import hashlib
import json
import re
import subprocess
import wave
from collections.abc import Callable
from dataclasses import dataclass
from http.client import HTTPException
from pathlib import Path
from tempfile import NamedTemporaryFile, TemporaryDirectory
from typing import Literal
from urllib.request import urlopen

from . import gpu, sources

_NON_SPEECH_ONLY = re.compile(r"(?:\[[^\[\]]+\]\s*|\([^()]+\)\s*|[♩-♯🎵🎶]\ufe0f?\s*)+")
_LANGUAGE_DETECTION = re.compile(
    r"(?m)^whisper_full_with_state: auto-detected language: ([a-z]+) \(p = (0\.\d+|1\.0+)\)$"
)
_NO_VAD_SPEECH = re.compile(r"(?m)^.*: Final speech segments after filtering: 0$")
_MIN_LANGUAGE_PROBABILITY = 0.6
# Language codes from whisper.cpp 1.9.5 (g_lang), for the low-confidence retry.
_WHISPER_LANGUAGES = frozenset(
    "en zh de es ru ko fr ja pt tr pl ca nl ar sv it id hi fi vi he uk el ms cs ro da hu ta no th ur hr bg lt la mi ml "
    "cy sk te fa lv bn sr az sl kn et mk br eu is hy ne mn bs kk sq sw gl mr pa si km sn yo so af oc ka be tg sd gu am "
    "yi lo uz fo ht ps tk nn mt sa lb my bo tl mg as tt haw ln ha ba jw su yue".split()
)
CaptionProvenance = Literal["manual-subtitles", "asr-captions"]


class TranscriptError(Exception):
    """A transcript or its required models could not be obtained."""


class WhisperUnavailable(TranscriptError):
    """Whisper cannot run here: whisper-cli is not installed, or its models cannot be obtained or verified.

    The only Whisper failure after which the original automatic captions may become the transcript (ADR 0005).
    """


@dataclass(frozen=True)
class TranscriptSegment:
    """A span of text on the video timeline, in seconds."""

    start: float
    end: float
    text: str


@dataclass(frozen=True)
class CaptionTrack:
    key: str
    provenance: CaptionProvenance
    language: str


@dataclass(frozen=True)
class Transcript:
    segments: tuple[TranscriptSegment, ...]
    provenance: CaptionProvenance | Literal["whisper", "none"]
    language: str | None
    track_key: str | None = None
    language_warning: str | None = None


@dataclass(frozen=True)
class _WhisperModel:
    name: str
    repo: str
    revision: str
    size: int
    sha256: str


# Sizes and SHA-256 values from the Hugging Face LFS metadata for these revisions.
_WHISPER_MODEL = _WhisperModel(
    "ggml-large-v3-turbo-q8_0.bin",
    "ggerganov/whisper.cpp",
    "5359861c739e955e79d9a303bcbc70fb988958b1",
    874_188_075,
    "317eb69c11673c9de1e1f0d459b253999804ec71ac4c23c17ecf5fbe24e259a1",
)
_VAD_MODEL = _WhisperModel(
    "ggml-silero-v6.2.0.bin",
    "ggml-org/whisper-vad",
    "9ffd54a1e1ee413ddf265af9913beaf518d1639b",
    885_098,
    "2aa269b785eeb53a82983a20501ddf7c1d9c48e33ab63a41391ac6c9f7fb6987",
)


def download_whisper_models(model_dir: Path, *, progress: Callable[[str], None] | None = None) -> None:
    """Ensure both pinned models are verified in model_dir, reusing valid files."""
    try:
        model_dir.mkdir(parents=True, exist_ok=True)
    except OSError:
        raise WhisperUnavailable("Cannot create the Whisper model directory; check its permissions.") from None
    for model in (_WHISPER_MODEL, _VAD_MODEL):
        _ensure_model(model_dir, model, progress=progress)


def unverified_whisper_models(model_dir: Path) -> list[str]:
    """The names of the pinned models that are missing in model_dir or fail verification; reads, never downloads."""
    unverified = []
    for model in (_WHISPER_MODEL, _VAD_MODEL):
        try:
            if _verified(model_dir / model.name, model):
                continue
        except OSError:
            pass
        unverified.append(model.name)
    return unverified


def _verified(path: Path, model: _WhisperModel) -> bool:
    if not path.is_file() or path.stat().st_size != model.size:
        return False
    with path.open("rb") as existing:
        return hashlib.file_digest(existing, "sha256").hexdigest() == model.sha256


def _ensure_model(model_dir: Path, model: _WhisperModel, *, progress: Callable[[str], None] | None) -> None:
    destination = model_dir / model.name
    temporary_path = None
    try:
        if _verified(destination, model):
            return
        url = f"https://huggingface.co/{model.repo}/resolve/{model.revision}/{model.name}"
        digest = hashlib.sha256()
        size = 0
        with NamedTemporaryFile(dir=model_dir, prefix=f".{model.name}.", delete=False) as target:
            temporary_path = Path(target.name)
            if progress is not None:
                progress("downloading the Whisper models (about 0.9 GB, first time only)")
            with urlopen(url, timeout=60) as response:
                while chunk := response.read(1024 * 1024):
                    size += len(chunk)
                    if size > model.size:
                        break
                    digest.update(chunk)
                    target.write(chunk)
        if size != model.size or digest.hexdigest() != model.sha256:
            raise WhisperUnavailable(f"Whisper model {model.name} failed size or SHA-256 verification.")
        temporary_path.replace(destination)
    except (OSError, HTTPException):
        raise WhisperUnavailable(
            f"Cannot download or store Whisper model {model.name}; check connectivity and directory permissions."
        ) from None
    finally:
        if temporary_path is not None:
            temporary_path.unlink(missing_ok=True)


def _spoken_language(metadata: dict) -> str | None:
    language = metadata.get("language")
    if not isinstance(language, str):
        return None
    return language.strip() or None


def _normalise_language(language: str) -> str:
    return language.lower().replace("_", "-")


def select_caption_track(metadata: dict, *, include_manual: bool = True) -> CaptionTrack | None:
    """Prefer manual captions, then a matching automatic -orig track.

    Within each source, prefer the exact language tag, then the base tag,
    then another regional variant. Never guess a language from caption keys:
    YouTube can list -orig tracks for dubbed audio as well. Without
    include_manual (the manual subtitles failed), choose only the automatic track.
    """
    try:
        manual, automatic = sources.caption_metadata(metadata)
    except sources.SourceError as exc:
        raise TranscriptError(str(exc)) from None
    spoken = _spoken_language(metadata)
    if spoken is None:
        return None
    language = _normalise_language(spoken)
    base = language.split("-", 1)[0]

    for tracks, provenance, suffix in (
        (manual if include_manual else {}, "manual-subtitles", ""),
        (automatic, "asr-captions", "-orig"),
    ):
        matches = []
        for key, formats in tracks.items():
            if suffix and (not key.endswith(suffix) or manual.get(key)):
                continue
            track_language = key.removesuffix(suffix)
            tag = _normalise_language(track_language)
            if tag.split("-", 1)[0] == base and sources.caption_json3_error(formats) is None:
                matches.append((tag != language, tag != base, key, track_language))
        if matches:
            _, _, key, track_language = min(matches)
            return CaptionTrack(key, provenance, track_language)
    return None


def parse_json3(path: Path) -> tuple[TranscriptSegment, ...]:
    """Read timed line events, skipping window events and non-speech cues."""
    try:
        events = json.loads(path.read_text(encoding="utf-8"))["events"]
        if not isinstance(events, list):
            raise ValueError
        segments = []
        for event in events:
            # Join fragments before collapsing whitespace: fragments need not
            # align with word boundaries, and may supply their own leading spaces.
            text = "".join(fragment.get("utf8", "") for fragment in event.get("segs", []))
            text = " ".join(text.split())
            if not text or _NON_SPEECH_ONLY.fullmatch(text):
                continue
            start_ms = event["tStartMs"]
            duration_ms = event["dDurationMs"]
            if type(start_ms) is not int or type(duration_ms) is not int or min(start_ms, duration_ms) < 0:
                raise ValueError
            segments.append(TranscriptSegment(start_ms / 1000, (start_ms + duration_ms) / 1000, text))
    except (OSError, ValueError, KeyError, TypeError, AttributeError, OverflowError):
        raise TranscriptError("Cannot read timed json3 captions; retrieve the caption track again.") from None
    return tuple(segments)


def caption_transcript(url: str, track: CaptionTrack, work_dir: Path) -> Transcript:
    """Download and parse the track chosen by select_caption_track from the fetched metadata.

    A track without speech keeps its provenance and track key, but has no segments.
    """
    path = sources.download_caption(url, track.key, work_dir)
    return Transcript(parse_json3(path), track.provenance, track.language, track.key)


def _run_whisper(args: list[str], lock_fd: int) -> str:
    try:
        # Inherit the held lock: a surviving child still owns it if its caller exits.
        result = subprocess.run(
            args, check=True, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE,
            encoding="utf-8", errors="replace", pass_fds=(lock_fd,), timeout=1800,
        )
    except FileNotFoundError:
        raise WhisperUnavailable("whisper-cli was not found; install the system whisper-cpp package.") from None
    except subprocess.TimeoutExpired:
        raise TranscriptError("Whisper timed out while processing the WAV.") from None
    except subprocess.CalledProcessError as error:
        raise TranscriptError(
            f"Whisper failed (exit {error.returncode}); check the WAV, models and Whisper installation."
        ) from None
    return result.stderr


def _write_language_windows(wav_path: Path, directory: Path) -> tuple[Path, Path]:
    first = directory / "first.wav"
    middle = directory / "middle.wav"
    try:
        with wave.open(str(wav_path), "rb") as audio:
            params = audio.getparams()
            frames = min(30 * params.framerate, params.nframes)
            for path, start in ((first, 0), (middle, (params.nframes - frames) // 2)):
                audio.setpos(start)
                with wave.open(str(path), "wb") as window:
                    window.setparams(params)
                    window.writeframes(audio.readframes(frames))
    except (wave.Error, EOFError):
        raise TranscriptError("Cannot read the Whisper WAV; extract the audio again.") from None
    return first, middle


def _detect_language(args: list[str], lock_fd: int) -> tuple[str, float] | None:
    # whisper-cli 1.9.5 writes the language probability to stderr, not JSON.
    log = _run_whisper([*args, "--detect-language"], lock_fd)
    if _NO_VAD_SPEECH.search(log):
        return None
    match = _LANGUAGE_DETECTION.search(log)
    if match:
        return match[1], float(match[2])
    raise TranscriptError("Whisper did not report a language or a no-speech result.")


def same_language(first: str | None, second: str | None) -> bool:
    """Whether two language tags are known and share their primary subtag ("en", "en-US" and "en_GB" do)."""
    if first is None or second is None:
        return False
    return _normalise_language(first).split("-", 1)[0] == _normalise_language(second).split("-", 1)[0]


def _select_whisper_language(
    hint: str | None, first: tuple[str, float] | None, middle: tuple[str, float] | None,
    *, has_matching_original_captions: bool,
) -> tuple[str | None, str | None]:
    detections = [detection for detection in (first, middle) if detection is not None]
    languages = {language for language, _ in detections}
    if hint is not None:
        languages.add(hint)
    warning = None
    if len(languages) > 1:
        samples = ", ".join(f"{language} (p={probability:g})" for language, probability in detections)
        metadata = f" with metadata ({hint})" if hint is not None else ""
        warning = f"Whisper language detections disagree{metadata}: {samples}."

    confident = [detection for detection in detections if detection[1] >= _MIN_LANGUAGE_PROBABILITY]
    if not confident:
        if detections and has_matching_original_captions and hint in _WHISPER_LANGUAGES:
            return hint, warning
        return None, warning
    if hint is None:
        return max(confident, key=lambda detection: detection[1])[0], warning
    if len(confident) == 2 and confident[0][0] == confident[1][0]:
        return confident[0][0], warning
    return hint, warning


def _parse_whisper_json(path: Path) -> tuple[TranscriptSegment, ...]:
    try:
        # whisper-cli can emit raw control characters and incomplete UTF-8 in text.
        events = json.loads(path.read_text(encoding="utf-8", errors="replace"), strict=False)["transcription"]
        if not isinstance(events, list):
            raise ValueError
        segments = []
        for event in events:
            text = " ".join(event["text"].split())
            if not text or _NON_SPEECH_ONLY.fullmatch(text):
                continue
            start_ms = event["offsets"]["from"]
            end_ms = event["offsets"]["to"]
            if type(start_ms) is not int or type(end_ms) is not int or not 0 <= start_ms <= end_ms:
                raise ValueError
            segments.append(TranscriptSegment(start_ms / 1000, end_ms / 1000, text))
    except (OSError, ValueError, KeyError, TypeError, AttributeError, OverflowError):
        raise TranscriptError("Cannot read timed Whisper JSON; retry transcription.") from None
    return tuple(segments)


def transcribe_audio(
    wav_path: Path,
    model_dir: Path,
    *,
    language: str | None = None,
    has_matching_original_captions: bool = False,
    keep_audio: bool = False,
    progress: Callable[[str], None] | None = None,
) -> Transcript:
    """Transcribe a scratch 16 kHz mono WAV using previously verified models.

    Hold the shared GPU lock across detection and transcription. Use the metadata
    language unless the first and centered 30-second samples confidently agree
    on another language. Without metadata, use the most confident detection.
    Report language disagreements separately. If neither window reaches 0.6,
    try one decode in the supported metadata language only if a window passed
    VAD and the caller found non-empty original ASR captions in that language.
    Return no speech if no decode is selected or full-audio VAD finds none.
    The scratch files are removed, and so is the WAV unless keep_audio is set,
    even on failure. Removal is best effort and never replaces the result or
    the error: the caller's work directory cleanup removes whatever is left.
    """
    try:
        args = [
            "whisper-cli", "-m", str((model_dir / _WHISPER_MODEL.name).absolute()),
            "--vad", "-vm", str((model_dir / _VAD_MODEL.name).absolute()),
        ]
        hint = _normalise_language(language or "").strip().split("-", 1)[0] or None
        with TemporaryDirectory(prefix=".whisper-", dir=wav_path.parent, ignore_cleanup_errors=True) as directory:
            scratch = Path(directory).absolute()
            prefix = scratch / "transcript"
            first, middle = _write_language_windows(wav_path, scratch)
            with gpu.gpu_lock(progress=progress) as lock_fd:
                if progress is not None:
                    progress("transcribing the audio with Whisper")
                selected, warning = _select_whisper_language(
                    hint,
                    _detect_language([*args, "-f", str(first)], lock_fd),
                    _detect_language([*args, "-f", str(middle)], lock_fd),
                    has_matching_original_captions=has_matching_original_captions,
                )
                if selected is None:
                    return Transcript((), "whisper", None, language_warning=warning)
                log = _run_whisper(
                    [*args, "-f", str(wav_path.absolute()), "-l", selected, "-oj", "-of", str(prefix)], lock_fd,
                )
            if _NO_VAD_SPEECH.search(log):
                return Transcript((), "whisper", None, language_warning=warning)
            return Transcript(
                _parse_whisper_json(prefix.with_suffix(".json")), "whisper", selected, language_warning=warning,
            )
    except gpu.GpuLockError as error:
        raise TranscriptError(str(error)) from None
    except OSError:
        raise TranscriptError("Cannot run Whisper in the scratch directory or acquire the shared GPU lock.") from None
    finally:
        if not keep_audio:
            with contextlib.suppress(OSError):
                wav_path.unlink(missing_ok=True)
