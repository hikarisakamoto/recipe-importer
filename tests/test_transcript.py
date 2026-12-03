import errno
import fcntl
import hashlib
import io
import shutil
import subprocess
import wave
from dataclasses import replace
from pathlib import Path
from unittest.mock import Mock
from urllib.error import URLError

import pytest

from importer import sources, transcript
from importer.transcript import (
    CaptionTrack,
    Transcript,
    TranscriptError,
    TranscriptSegment,
    WhisperUnavailable,
    caption_transcript,
    parse_json3,
    same_language,
    select_caption_track,
)

FIXTURES = Path(__file__).parent / "fixtures/transcript"
URL = "https://www.youtube.com/watch?v=AbCdEfGhI_0"
JSON3 = [{"ext": "json3", "url": "https://example.test/caption?lang=en"}]
TRANSLATED = [{"ext": "json3", "url": "https://example.test/caption?lang=de&tlang=en"}]
NO_VAD_SPEECH = "whisper_vad_segments_from_probs: Final speech segments after filtering: 0\n"


def test_parse_line_events():
    assert parse_json3(FIXTURES / "speech.json3") == (
        TranscriptSegment(1.25, 2.025, "Chop the onion."),
        TranscriptSegment(2.5, 3.0, "加える"),
        TranscriptSegment(3.1, 3.75, "[Chef] add salt ♪"),
    )


@pytest.mark.parametrize("content", [
    "{",
    '{"events": {}}',
    '{"events": [{"segs": [{"utf8": "words"}]}]}',
    '{"events": [{"tStartMs": 0, "dDurationMs": -1, "segs": [{"utf8": "words"}]}]}',
])
def test_invalid_caption_file(tmp_path, content):
    path = tmp_path / "captions.json3"
    path.write_text(content, encoding="utf-8")
    with pytest.raises(TranscriptError, match="Cannot read timed json3 captions"):
        parse_json3(path)


@pytest.mark.parametrize(("language", "manual_keys", "expected"), [
    ("en-US", ["en", "en-US"], CaptionTrack("en-US", "manual-subtitles", "en-US")),
    ("en-US", ["en-GB", "en"], CaptionTrack("en", "manual-subtitles", "en")),
    ("en", ["en-US"], CaptionTrack("en-US", "manual-subtitles", "en-US")),
    ("en_US", ["en-US"], CaptionTrack("en-US", "manual-subtitles", "en-US")),
    ("en-US", ["ja"], CaptionTrack("en-orig", "asr-captions", "en")),
])
def test_caption_track_precedence(language, manual_keys, expected):
    metadata = {
        "language": language,
        "subtitles": dict.fromkeys(manual_keys, JSON3),
        "automatic_captions": {"ja-orig": JSON3, "en-orig": JSON3},
    }
    assert select_caption_track(metadata) == expected


def test_unusable_manual_tracks_do_not_hide_original_automatic_track():
    metadata = {
        "language": "en-US",
        "subtitles": {"en-US": TRANSLATED, "en": [{"ext": "vtt"}]},
        "automatic_captions": {"en-orig": JSON3},
    }
    assert select_caption_track(metadata) == CaptionTrack("en-orig", "asr-captions", "en")


@pytest.mark.parametrize(("automatic", "expected"), [
    ({"en-orig": JSON3, "ja-orig": JSON3}, CaptionTrack("en-orig", "asr-captions", "en")),
    ({"en": JSON3, "en-orig": TRANSLATED}, None),
    ({}, None),
], ids=["original-track", "translated-only", "none-listed"])
def test_after_failed_manual_subtitles_only_the_original_automatic_track_is_chosen(automatic, expected):
    metadata = {"language": "en", "subtitles": {"en": JSON3}, "automatic_captions": automatic}
    assert select_caption_track(metadata) == CaptionTrack("en", "manual-subtitles", "en")
    assert select_caption_track(metadata, include_manual=False) == expected


@pytest.mark.parametrize(("metadata", "message"), [
    ([], "expected a video metadata object"),
    ({"subtitles": []}, "subtitles must be an object"),
    ({"automatic_captions": ""}, "automatic_captions must be an object"),
    ({"subtitles": {"en": "invalid"}}, "lists of format objects"),
    ({"subtitles": {1: JSON3}}, "language keys"),
    ({"automatic_captions": {"en-orig": [None]}}, "lists of format objects"),
    ({"automatic_captions": {"ja-orig": [{"ext": "json3", "url": 3}]}}, "without a URL"),
])
def test_malformed_caption_metadata_raises_transcript_error(metadata, message):
    if isinstance(metadata, dict):
        metadata = {"language": "en", **metadata}
    with pytest.raises(TranscriptError, match=message):
        select_caption_track(metadata)


@pytest.mark.parametrize("metadata", [
    {},
    {"automatic_captions": {"en-orig": JSON3}},
    {"language": "en", "subtitles": {"ja": JSON3}},
    {"language": "en", "automatic_captions": {"en": JSON3, "ja-orig": JSON3}},
    {"language": "en", "automatic_captions": {"en-orig": TRANSLATED}},
])
def test_no_captions_does_not_download(metadata, monkeypatch):
    download = Mock()
    monkeypatch.setattr(sources, "download_caption", download)
    assert select_caption_track(metadata) is None
    download.assert_not_called()


@pytest.mark.parametrize(("group", "key", "provenance"), [
    ("automatic_captions", "en-orig", "asr-captions"),
    ("subtitles", "en", "manual-subtitles"),  # with no spoken lines, the import falls back to Whisper (ADR 0005)
])
@pytest.mark.parametrize(("fixture", "count"), [("speech.json3", 3), ("music.json3", 0)])
def test_caption_download_and_provenance(fixture, count, group, key, provenance, tmp_path, monkeypatch):
    download = Mock(return_value=FIXTURES / fixture)
    monkeypatch.setattr(sources, "download_caption", download)
    metadata = {"language": "en-US", group: {key: JSON3}}
    transcript = caption_transcript(URL, select_caption_track(metadata), tmp_path)
    download.assert_called_once_with(URL, key, tmp_path)
    assert (transcript.provenance, transcript.language, transcript.track_key) == (provenance, "en", key)
    assert len(transcript.segments) == count


@pytest.fixture
def wav(tmp_path, monkeypatch):
    monkeypatch.setenv("XDG_RUNTIME_DIR", str(tmp_path))
    path = tmp_path / "audio sample.wav"
    with wave.open(str(path), "wb") as audio:
        audio.setparams((1, 2, 16000, 0, "NONE", "not compressed"))
        audio.writeframes(b"".join(second.to_bytes(2, "little") * 16000 for second in range(74)))
    return path


def detection_log(language, probability):
    return f"whisper_full_with_state: auto-detected language: {language} (p = {probability:.6f})\n"


@pytest.mark.parametrize(("hint", "first", "middle", "selected", "disagrees", "fixture", "keep_audio"), [
    ("en-US", ("en", 0.6), ("en", 0.9), "en", False, "whisper-speech.json", False),
    ("en", ("ja", 0.99), ("en", 0.6), "en", True, "whisper-speech.json", False),
    ("en", ("en", 0.6), ("ja", 0.99), "en", True, "whisper-speech.json", False),
    ("en", ("ja", 0.6), ("ja", 0.6), "ja", True, "whisper-speech.json", True),
    ("en", ("ja", 0.599999), ("ja", 0.99), "en", True, "whisper-speech.json", False),
    ("en", ("ja", 0.9), ("ko", 0.9), "en", True, "whisper-speech.json", False),
    (None, ("ja", 0.6), ("ja", 0.9), "ja", False, "whisper-speech.json", False),
    (None, ("ja", 0.6), ("en", 0.9), "en", True, "whisper-speech.json", False),
    (None, None, ("ja", 0.9), "ja", False, "whisper-speech.json", False),
    ("en", None, ("ja", 0.9), "en", True, "whisper-speech.json", False),
    ("en-US", ("en", 0.6), ("en", 0.9), "en", False, "whisper-empty.json", False),
    ("en-US", ("en", 0.6), ("en", 0.9), "en", False, "whisper-non-speech.json", False),
])
def test_transcribe_audio(wav, tmp_path, monkeypatch, hint, first, middle, selected, disagrees, fixture, keep_audio):
    model_dir = tmp_path / "whisper models"
    lock_path = tmp_path / "recipe-gpu.lock"
    common_args = [
        "whisper-cli", "-m", str(model_dir / "ggml-large-v3-turbo-q8_0.bin"),
        "--vad", "-vm", str(model_dir / "ggml-silero-v6.2.0.bin"),
    ]
    windows = iter([(0, first), (22, middle)])

    def run(args, *, pass_fds, **kwargs):
        assert isinstance(args, list)
        assert kwargs["check"]
        assert not kwargs.get("shell")
        assert len(pass_fds) == 1
        with lock_path.open("a") as competing_lock:
            with pytest.raises(BlockingIOError):
                fcntl.flock(competing_lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        if args[-1] == "--detect-language":
            path = Path(args[-2])
            assert args == [*common_args, "-f", str(path), "--detect-language"]
            assert path != wav and path.parent.parent == tmp_path
            start, detection = next(windows)
            with wave.open(str(path), "rb") as window:
                assert (window.getnchannels(), window.getsampwidth(), window.getframerate()) == (1, 2, 16000)
                assert window.getnframes() == 30 * 16000
                assert int.from_bytes(window.readframes(1), "little") == start
                window.setpos(window.getnframes() - 1)
                assert int.from_bytes(window.readframes(1), "little") == start + 29
            log = NO_VAD_SPEECH if detection is None else detection_log(*detection)
            return subprocess.CompletedProcess(args, 0, stderr=log)
        assert args[:-1] == [*common_args, "-f", str(wav), "-l", selected, "-oj", "-of"]
        output = Path(args[-1]).with_suffix(".json")
        output.write_bytes((FIXTURES / fixture).read_bytes())
        return subprocess.CompletedProcess(args, 0, stderr="")

    mock_run = Mock(side_effect=run)
    monkeypatch.setattr(subprocess, "run", mock_run)
    notes = []

    def report(note):
        with lock_path.open("a") as competing:
            with pytest.raises(BlockingIOError):
                fcntl.flock(competing, fcntl.LOCK_EX | fcntl.LOCK_NB)
        notes.append(note)

    result = transcript.transcribe_audio(
        wav, model_dir, language=hint, has_matching_original_captions=True, keep_audio=keep_audio, progress=report,
    )
    assert notes == ["transcribing the audio with Whisper"]
    expected_segments = (
        TranscriptSegment(1.25, 2.025, "[Chef] Stir well."),
    ) if fixture == "whisper-speech.json" else ()
    assert replace(result, language_warning=None) == Transcript(expected_segments, "whisper", selected)
    if disagrees:
        assert "disagree" in result.language_warning
        if hint:
            assert f"metadata ({hint})" in result.language_warning
        for detection in (first, middle):
            if detection is not None:
                language, probability = detection
                assert f"{language} (p={probability:g})" in result.language_warning
    else:
        assert result.language_warning is None
    assert mock_run.call_count == 3
    assert wav.exists() == keep_audio
    assert not list(tmp_path.glob(".whisper-*"))
    with lock_path.open("a") as next_lock:
        fcntl.flock(next_lock, fcntl.LOCK_EX | fcntl.LOCK_NB)


@pytest.mark.parametrize(("logs", "calls"), [
    ([detection_log("en", 0.599999)] * 2, 2),
    ([NO_VAD_SPEECH] * 2, 2),
    ([NO_VAD_SPEECH, detection_log("en", 0.599999)], 2),
    ([detection_log("en", 0.99)] * 2 + [NO_VAD_SPEECH], 3),
])
def test_no_speech_from_detection_or_full_audio_vad(wav, tmp_path, monkeypatch, logs, calls):
    run = Mock(side_effect=[subprocess.CompletedProcess([], 0, stderr=log) for log in logs])
    monkeypatch.setattr(subprocess, "run", run)
    assert transcript.transcribe_audio(wav, tmp_path, language="en") == Transcript((), "whisper", None)
    assert run.call_count == calls
    assert not wav.exists()


@pytest.mark.parametrize(("hint", "first_log", "middle_log", "captions_match", "decode"), [
    ("mr-IN", detection_log("en", 0.121854), detection_log("gu", 0.139695), True, True),
    ("mr", NO_VAD_SPEECH, detection_log("en", 0.599999), True, True),
    ("mr", NO_VAD_SPEECH, NO_VAD_SPEECH, True, False),
    ("mr", detection_log("en", 0.2), NO_VAD_SPEECH, False, False),
    ("xx", detection_log("en", 0.2), NO_VAD_SPEECH, True, False),
    ("auto", detection_log("en", 0.2), NO_VAD_SPEECH, True, False),
    (None, detection_log("en", 0.2), NO_VAD_SPEECH, True, False),
])
def test_low_confidence_metadata_retry(wav, tmp_path, monkeypatch, hint, first_log, middle_log, captions_match, decode):
    probes = iter((first_log, middle_log))

    def run(args, lock_fd):
        if args[-1] == "--detect-language":
            return next(probes)
        assert args == [
            "whisper-cli", "-m", str(tmp_path / transcript._WHISPER_MODEL.name),
            "--vad", "-vm", str(tmp_path / transcript._VAD_MODEL.name),
            "-f", str(wav), "-l", "mr", "-oj", "-of", args[-1],
        ]
        Path(args[-1]).with_suffix(".json").write_bytes((FIXTURES / "whisper-speech.json").read_bytes())
        return ""

    mocked = Mock(side_effect=run)
    monkeypatch.setattr(transcript, "_run_whisper", mocked)
    result = transcript.transcribe_audio(wav, tmp_path, language=hint, has_matching_original_captions=captions_match)
    expected = Transcript(
        (TranscriptSegment(1.25, 2.025, "[Chef] Stir well."),) if decode else (), "whisper", "mr" if decode else None,
    )
    assert replace(result, language_warning=None) == expected
    if decode:
        assert "disagree with metadata (mr)" in result.language_warning
    assert mocked.call_count == 2 + decode
    assert not wav.exists()


@pytest.mark.parametrize("outcome", [NO_VAD_SPEECH, subprocess.CalledProcessError(10, ["whisper-cli"])])
def test_metadata_retry_preserves_no_speech_and_decode_failure(wav, tmp_path, monkeypatch, outcome):
    run = Mock(side_effect=[
        subprocess.CompletedProcess([], 0, stderr=detection_log("en", 0.2)),
        subprocess.CompletedProcess([], 0, stderr=NO_VAD_SPEECH),
        outcome if isinstance(outcome, Exception) else subprocess.CompletedProcess([], 0, stderr=outcome),
    ])
    monkeypatch.setattr(subprocess, "run", run)
    if isinstance(outcome, Exception):
        with pytest.raises(TranscriptError, match=r"Whisper failed \(exit 10\)") as error:
            transcript.transcribe_audio(wav, tmp_path, language="mr", has_matching_original_captions=True)
        assert not isinstance(error.value, WhisperUnavailable)
    else:
        assert transcript.transcribe_audio(
            wav, tmp_path, language="mr", has_matching_original_captions=True,
        ) == Transcript(
            (), "whisper", None, language_warning="Whisper language detections disagree with metadata (mr): en (p=0.2).",
        )
    assert run.call_count == 3
    assert not wav.exists()


def test_short_wav_uses_available_audio(wav, tmp_path, monkeypatch):
    frames = b"\x05\x00" * 16000
    with wave.open(str(wav), "wb") as audio:
        audio.setparams((1, 2, 16000, 0, "NONE", "not compressed"))
        audio.writeframes(frames)

    def run(args, **kwargs):
        assert args[-1] == "--detect-language"
        with wave.open(args[-2], "rb") as window:
            assert window.getnframes() == 16000
            assert window.readframes(16000) == frames
        return subprocess.CompletedProcess(args, 0, stderr=NO_VAD_SPEECH)

    monkeypatch.setattr(subprocess, "run", run)
    assert transcript.transcribe_audio(wav, tmp_path) == Transcript((), "whisper", None)


def test_non_strict_whisper_json_preserves_other_segments():
    assert transcript._parse_whisper_json(FIXTURES / "whisper-non-strict.json") == (
        TranscriptSegment(0.0, 1.25, "Stir well. 加�"),
        TranscriptSegment(1.25, 2.025, "Add salt."),
    )


def test_missing_gpu_lock_location_raises_transcript_error(wav, tmp_path, monkeypatch):
    monkeypatch.delenv("XDG_RUNTIME_DIR")
    run = Mock()
    monkeypatch.setattr(subprocess, "run", run)
    with pytest.raises(TranscriptError, match="XDG_RUNTIME_DIR"):
        transcript.transcribe_audio(wav, tmp_path)
    run.assert_not_called()
    assert not wav.exists()


def test_transcription_failure_still_removes_wav(wav, tmp_path, monkeypatch):
    run = Mock(side_effect=subprocess.CalledProcessError(10, ["whisper-cli"], stderr="private audio log"))
    monkeypatch.setattr(subprocess, "run", run)
    with pytest.raises(TranscriptError, match=r"Whisper failed \(exit 10\)") as error:
        transcript.transcribe_audio(wav, tmp_path)
    assert not isinstance(error.value, WhisperUnavailable)  # a failing run is not a missing Whisper (ADR 0005)
    assert "private audio log" not in str(error.value)
    assert not wav.exists()
    assert not list(tmp_path.glob(".whisper-*"))


def test_whisper_timeout_fails_and_still_removes_wav(wav, tmp_path, monkeypatch):
    monkeypatch.setattr(subprocess, "run", Mock(side_effect=subprocess.TimeoutExpired(["whisper-cli"], 1800)))
    with pytest.raises(TranscriptError, match="Whisper timed out while processing the WAV") as error:
        transcript.transcribe_audio(wav, tmp_path)
    assert not isinstance(error.value, WhisperUnavailable)  # a hanging run is not a missing Whisper (ADR 0005)
    assert not wav.exists()
    assert not list(tmp_path.glob(".whisper-*"))


def test_missing_whisper_cli_means_whisper_is_unavailable(wav, tmp_path, monkeypatch):
    monkeypatch.setattr(subprocess, "run", Mock(side_effect=FileNotFoundError(errno.ENOENT, "No such file")))
    with pytest.raises(WhisperUnavailable, match="whisper-cli was not found"):
        transcript.transcribe_audio(wav, tmp_path)
    assert not wav.exists()


def whisper_with_speech(args, **kwargs):
    if args[-1] == "--detect-language":
        return subprocess.CompletedProcess(args, 0, stderr=detection_log("en", 0.99))
    Path(args[-1]).with_suffix(".json").write_bytes((FIXTURES / "whisper-speech.json").read_bytes())
    return subprocess.CompletedProcess(args, 0, stderr="")


@pytest.mark.parametrize("left", ["wav", "scratch"])
def test_cleanup_failure_never_replaces_the_transcript(wav, tmp_path, monkeypatch, left):
    # Whatever cannot be removed stays in the work directory, whose own cleanup removes it.
    if left == "wav":
        def unlink(self, missing_ok=False):
            raise PermissionError(errno.EACCES, "Permission denied")
        monkeypatch.setattr(Path, "unlink", unlink)
    else:
        def rmtree(path, onexc=None, **kwargs):
            onexc(shutil.rmtree, path, OSError(errno.EBUSY, "Device or resource busy"))
        monkeypatch.setattr(shutil, "rmtree", rmtree)
    monkeypatch.setattr(subprocess, "run", whisper_with_speech)
    result = transcript.transcribe_audio(wav, tmp_path, language="en")
    assert result == Transcript((TranscriptSegment(1.25, 2.025, "[Chef] Stir well."),), "whisper", "en")
    assert wav.exists() == (left == "wav")


def test_wav_removal_failure_never_replaces_the_error(wav, tmp_path, monkeypatch):
    def unlink(self, missing_ok=False):
        raise PermissionError(errno.EACCES, "Permission denied")

    monkeypatch.setattr(Path, "unlink", unlink)
    monkeypatch.setattr(subprocess, "run", Mock(side_effect=FileNotFoundError(errno.ENOENT, "No such file")))
    with pytest.raises(WhisperUnavailable, match="whisper-cli was not found"):
        transcript.transcribe_audio(wav, tmp_path)


@pytest.mark.parametrize(("first", "second", "same"), [
    ("en", "en", True), ("en", "en-US", True), ("en_GB", "EN-us", True), ("zh-Hant-TW", "zh", True),
    ("ja", "en", False), ("en", None, False), (None, None, False),
])
def test_same_language_compares_primary_subtags(first, second, same):
    assert same_language(first, second) is same
    assert same_language(second, first) is same


@pytest.fixture
def fake_whisper_models(monkeypatch):
    payload = b"fake model"
    for name in ("_WHISPER_MODEL", "_VAD_MODEL"):
        pinned = getattr(transcript, name)
        monkeypatch.setattr(transcript, name, replace(
            pinned, size=len(payload), sha256=hashlib.sha256(payload).hexdigest(),
        ))
    return payload


def test_verified_model_download_replaces_bad_cache_and_reuses_good_cache(
    tmp_path, monkeypatch, fake_whisper_models,
):
    model_dir = tmp_path / "models"
    model_dir.mkdir()
    whisper_path = model_dir / transcript._WHISPER_MODEL.name
    vad_path = model_dir / transcript._VAD_MODEL.name
    whisper_path.write_bytes(b"x" * len(fake_whisper_models))
    note = "downloading the Whisper models (about 0.9 GB, first time only)"
    notes = []

    def open_model(*args, **kwargs):
        assert notes == [note] * urlopen.call_count
        return io.BytesIO(fake_whisper_models)

    urlopen = Mock(side_effect=open_model)
    monkeypatch.setattr(transcript, "urlopen", urlopen)

    transcript.download_whisper_models(model_dir, progress=notes.append)
    assert whisper_path.read_bytes() == fake_whisper_models
    assert vad_path.read_bytes() == fake_whisper_models
    assert set(model_dir.iterdir()) == {whisper_path, vad_path}
    transcript.download_whisper_models(model_dir, progress=notes.append)
    assert notes == [note, note]
    assert urlopen.call_count == 2


@pytest.mark.parametrize("bad_payload", [b"truncated", b"fake model and more", b"fake model".upper()])
def test_invalid_download_is_not_published(tmp_path, monkeypatch, fake_whisper_models, bad_payload):
    urlopen = Mock(return_value=io.BytesIO(bad_payload))
    monkeypatch.setattr(transcript, "urlopen", urlopen)
    model_dir = tmp_path / "models"
    with pytest.raises(WhisperUnavailable, match="failed size or SHA-256 verification"):
        transcript.download_whisper_models(model_dir)
    assert list(model_dir.iterdir()) == []


def test_models_that_cannot_be_obtained_mean_whisper_is_unavailable(tmp_path, monkeypatch, fake_whisper_models):
    monkeypatch.setattr(transcript, "urlopen", Mock(side_effect=URLError("Temporary failure in name resolution")))
    with pytest.raises(WhisperUnavailable, match="Cannot download or store Whisper model"):
        transcript.download_whisper_models(tmp_path / "models")
    (tmp_path / "file").write_bytes(b"")
    with pytest.raises(WhisperUnavailable, match="Cannot create the Whisper model directory"):
        transcript.download_whisper_models(tmp_path / "file" / "models")
