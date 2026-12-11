import copy
import errno
import io
import json
import logging
import os
import re
import signal
import subprocess
import sys
import threading
from dataclasses import replace
from datetime import timedelta
from functools import partial
from pathlib import Path
from unittest.mock import ANY, Mock, call

import httpx
import pytest

from importer import cli, inbox, mealie, media, recipe, sources, synthesis, transcript, workdir
from importer.config import ConfigError, load_config
from importer.synthesis import synthesize

VIDEO_ID = "AbCdEfGhI_0"
INPUT_URL = f"https://youtu.be/{VIDEO_ID}?t=15"
CANONICAL_URL = f"https://www.youtube.com/watch?v={VIDEO_ID}"
RECIPE_URL = "http://mealie.test/g/home/r/rice"
TOKEN = "fixture-token-13b9"
LANGUAGE_WARNING = "Whisper language detections disagree with metadata (en): ja (p=0.99), en (p=0.6)."
UNAVAILABLE = "whisper-cli was not found; install the system whisper-cpp package."
FIXTURES = Path(__file__).parent / "fixtures" / "recipe"
# What synthesis sent: the source wording of every draft.json quantity except spring onion, which has none.
SENT_EVIDENCE = ("Rice", "豚バラ肉 500g、醤油 大さじ3、みりん 大さじ2と1/2、にんにく 2〜3片", "Add the rice.")
WEEK0 = timedelta(0)  # every inactive import directory is expired
REAL_DOWNLOAD_THUMBNAIL = sources.download_thumbnail  # the pipeline fixture replaces it with a stub
REAL_SELECT_CAPTION_TRACK = transcript.select_caption_track  # likewise
REAL_PARSE_JSON3 = transcript.parse_json3  # likewise
SOUND_TAGS_ONLY = Path(__file__).parent / "fixtures" / "transcript" / "music.json3"  # [Music], [Applause]
CAPTION_METADATA = {  # manual English subtitles and the original automatic captions, as yt-dlp lists them
    "subtitles": {"en": [{"ext": "json3", "url": "https://example.test/subtitles?lang=en"}]},
    "automatic_captions": {"en-orig": [{"ext": "json3", "url": "https://example.test/captions?lang=en"}]},
}
SUBTITLE_FAILURES = {  # why listed manual subtitles cannot be used: the error raised (if any), and the cause shown
    "http-403": (sources.SourceError, (
        f"yt-dlp failed (exit 1): ERROR: [youtube] {VIDEO_ID}: Unable to download video subtitles for 'en': "
        "HTTP Error 403: Forbidden"
    )),
    "empty-file": (
        sources.SourceError, "yt-dlp did not produce the requested file; check format availability and retry.",
    ),
    "malformed-file": (
        transcript.TranscriptError, "Cannot read timed json3 captions; retrieve the caption track again.",
    ),
    "no-spoken-lines": (
        None, "The subtitle track has no spoken lines, only sound tags such as [Music] or nothing at all.",
    ),
}
REPORT = "Resources: measured."  # FakeUsage's report; the real one is tested below
REAL_PROGRESS = cli._Progress


class FakeUsage:
    """cli._Usage without sampling, clock or getrusage, so the output of an import is predictable."""

    def watch(self, work_path):
        pass

    def sample(self):
        pass

    def report(self):
        return REPORT


class FakeProgress:
    def __init__(self):
        self.updates = []

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        pass

    def stage(self, number, text, note=None):
        self.updates.append((number, text, note))

    def note(self, text):
        self.updates.append(text)

    def message(self, text):
        print(text, file=sys.stderr)


@pytest.fixture(autouse=True)
def state_home(monkeypatch, tmp_path):
    """Commands write the diagnostics log under XDG_STATE_HOME: keep it out of the real one."""
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    return tmp_path / "state"


@pytest.fixture
def config(tmp_path):
    return load_config({
        "XDG_CONFIG_HOME": str(tmp_path / "config"),
        "XDG_CACHE_HOME": str(tmp_path / "cache"),
        "XDG_DATA_HOME": str(tmp_path / "data"),
        "RECIPE_MEALIE_URL": "http://mealie.test",
        "RECIPE_MEALIE_TOKEN": TOKEN,
        "RECIPE_OLLAMA_URL": "http://ollama.test:11434",
    })


@pytest.fixture
def pipeline(monkeypatch, config):
    stages = Mock()

    def stub(module, name, *, effect=None, result=None):
        stage = getattr(stages, name)
        stage.side_effect = effect
        stage.return_value = result
        monkeypatch.setattr(module, name, stage)

    def artifact(path):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(b"fixture")
        return path

    def frames(_video, path, **_options):
        return [media.Frame(artifact(path / "t152.jpg"), 152, 151.9)]

    def step_images(out_dir, *, video, chosen):
        return {number: artifact(out_dir / f"step-{number}.webp") for number, _frame in chosen}

    def publish(validated, *, cover, config, step_images=None):
        (directory,) = config.work_root.glob("import-*")
        assert recipe.Recipe.model_validate_json((directory / "recipe.json").read_bytes()) == validated
        assert cover is None or cover.is_file()
        assert all(path.is_file() for path in (step_images or {}).values())
        return RECIPE_URL

    draft = recipe.RecipeDraft.model_validate_json((FIXTURES / "draft.json").read_bytes())
    stub(sources, "canonicalise_url", effect=sources.canonicalise_url)
    stub(cli, "load_config", result=config)
    stub(cli, "work_dir", effect=workdir.work_dir)
    stub(sources, "fetch_metadata", result={
        "id": VIDEO_ID, "title": "Rice", "channel": "Kitchen", "description": "Ingredients", "duration": 600,
        "language": "en", "requested_formats": [{"filesize": 20 * 2**20}, {"filesize_approx": 5 * 2**20}],
    })
    stub(sources, "download_video", effect=lambda url, path, **_: artifact(path / "video.mp4"))
    stub(transcript, "select_caption_track", result=transcript.CaptionTrack("en-orig", "asr-captions", "en"))
    stub(sources, "download_caption", effect=lambda url, key, path: artifact(path / f"{key}.json3"))
    stub(transcript, "parse_json3", result=(transcript.TranscriptSegment(152, 155, "Add rice."),))
    stub(media, "extract_audio", effect=lambda video, path: artifact(path))
    stub(transcript, "download_whisper_models")
    stub(transcript, "transcribe_audio", result=transcript.Transcript(
        (transcript.TranscriptSegment(152, 155, "Add the rice."),), "whisper", "en", language_warning=LANGUAGE_WARNING,
    ))
    stub(media, "extract_frames", effect=frames)
    stub(synthesis, "synthesize", result=synthesis.SynthesisResult(draft, (152,), (152,), (), (), SENT_EVIDENCE))
    stub(recipe, "validate_draft", effect=recipe.validate_draft)
    stub(cli, "_write_recipe", effect=cli._write_recipe)
    stub(sources, "download_thumbnail", effect=lambda url, path: artifact(path / "thumbnail.webp"))
    stub(media, "write_cover", effect=lambda path, **options: artifact(path))
    stub(media, "select_step_frames", result=[])
    stub(media, "write_step_images", effect=step_images)
    stub(mealie, "find_existing", result=[])
    stub(mealie, "publish", effect=publish)
    monkeypatch.setattr(cli, "_Usage", FakeUsage)
    monkeypatch.setattr(cli, "_Progress", FakeProgress)
    return stages


@pytest.mark.parametrize("caption_source", ["manual-subtitles", "asr-captions", None])
def test_import_runs_in_order_and_cleans_up(pipeline, config, capsys, caption_source):
    manual = caption_source == "manual-subtitles"
    if manual:
        pipeline.select_caption_track.return_value = transcript.CaptionTrack("en", "manual-subtitles", "en")
    elif caption_source is None:
        pipeline.select_caption_track.return_value = None

    assert cli.main(["import", INPUT_URL]) == 0
    expected = [  # the first load_config only reads the token the log redacts
        "load_config", "canonicalise_url", "load_config", "find_existing", "work_dir", "fetch_metadata",
        "download_video", "select_caption_track",
    ]
    if caption_source is not None:  # manual subtitles are the transcript; original ASR captions cross-check Whisper
        expected += ["download_caption", "parse_json3"]
    if not manual:
        expected += ["extract_audio", "download_whisper_models", "transcribe_audio"]
    # draft.json's cover (610 s) is not a sent frame, so validation drops it and the thumbnail is the fallback.
    expected += [
        "extract_frames", "synthesize", "validate_draft", "_write_recipe", "download_thumbnail", "write_cover",
        "select_step_frames", "write_step_images", "publish",
    ]
    assert [entry[0] for entry in pipeline.mock_calls] == expected

    validated = pipeline.publish.call_args.args[0]
    cover = pipeline.publish.call_args.kwargs["cover"]
    work_path = cover.parent
    assert pipeline.work_dir.call_args == call(config.work_root, VIDEO_ID, keep_artifacts=False)
    assert pipeline.fetch_metadata.call_args == call(CANONICAL_URL, work_path, limits=sources.Limits())
    assert pipeline.download_video.call_args == call(CANONICAL_URL, work_path, limits=sources.Limits())
    if manual:
        assert pipeline.download_caption.call_args == call(CANONICAL_URL, "en", work_path)
        assert pipeline.synthesize.call_args.kwargs["captions"] is None
        assert validated.provenance.transcript == "manual-subtitles"
        assert validated.provenance.transcript_language == "en"
        assert LANGUAGE_WARNING not in validated.warnings
    else:
        captions = pipeline.synthesize.call_args.kwargs["captions"]
        if caption_source is None:
            assert captions is None
        else:
            assert pipeline.download_caption.call_args == call(CANONICAL_URL, "en-orig", work_path)
            assert captions == transcript.Transcript(
                pipeline.parse_json3.return_value, "asr-captions", "en", "en-orig",
            )
        assert pipeline.download_whisper_models.call_args == call(config.whisper_model_dir, progress=ANY)
        assert pipeline.transcribe_audio.call_args == call(
            work_path / "audio.wav", config.whisper_model_dir, language="en",
            has_matching_original_captions=caption_source is not None, keep_audio=False, progress=ANY,
        )
        assert pipeline.synthesize.call_args.kwargs["transcript"] == pipeline.transcribe_audio.return_value
        assert validated.provenance.transcript == "whisper"
        assert validated.provenance.transcript_language == "en"
        assert LANGUAGE_WARNING in validated.warnings
    assert validated.source.url == CANONICAL_URL
    assert validated.source.video_id == VIDEO_ID
    assert validated.source.channel == "Kitchen"
    assert pipeline.extract_frames.call_args == call(
        work_path / "video.mp4", work_path / "frames", longest_edge=media.READ_EDGE, allow_upscale=True,
        max_frames=media.MAX_FRAMES, interval_seconds=media.FRAME_INTERVAL_SECONDS,
    )
    assert pipeline.synthesize.call_args.kwargs["description"] == "Ingredients"
    assert pipeline.validate_draft.call_args.kwargs["marker_seconds"] == (152,)
    assert pipeline.validate_draft.call_args.kwargs["frame_seconds"] == (152,)
    assert pipeline.validate_draft.call_args.kwargs["sent_evidence"] == SENT_EVIDENCE
    assert [w for w in validated.warnings if w.startswith("Check the quantity")] == [
        "Check the quantity of spring onion: no source wording was given for it.",
    ]
    assert validated.cover_image_timestamp_seconds is None
    assert pipeline.download_thumbnail.call_args == call(CANONICAL_URL, work_path)
    assert pipeline.write_cover.call_args == call(
        work_path / "cover.png", video=work_path / "video.mp4",
        frames=[media.Frame(work_path / "frames" / "t152.jpg", 152, 151.9)],
        cover_timestamp=None, thumbnail=work_path / "thumbnail.webp",
    )
    assert list(config.work_root.iterdir()) == []
    assert capsys.readouterr() == (f"{RECIPE_URL}\n", f"{REPORT}\n")


@pytest.mark.parametrize("entry", ["import", "inbox"])
def test_normal_import_saves_and_publishes_metric_measurements(entry, pipeline, config, monkeypatch, tmp_path):
    baseline = pipeline.synthesize.return_value
    oil = baseline.draft.ingredients[0].model_copy(update={
        "name": "oil", "quantity": 1, "unit": "cup", "original_text": "1 cup oil", "notes": "divided",
    })
    vinegar = oil.model_copy(update={
        "name": "vinegar", "quantity": 2, "unit": "tbsp", "original_text": "2 tablespoons (30 mL) vinegar", "notes": None,
    })
    step = baseline.draft.steps[0].model_copy(update={
        "instruction": "Add 1 cup oil and 2 tablespoons (30 mL) vinegar. Bake at 350 °F for 35 minutes. "
                       "Preheat the grill to 180 degrees. Add 1 lb of butter (250 g).",
        "timestamp_seconds": 152,
        "image_timestamp_seconds": 152,
    })
    draft = baseline.draft.model_copy(update={"ingredients": [oil, vinegar], "steps": [step]})
    pipeline.synthesize.return_value = replace(
        baseline, draft=draft, sent_evidence=("Cup: 240 mL\n1 cup oil", vinegar.original_text),
    )

    if entry == "import":
        assert cli.main(["import", INPUT_URL]) == 0
    else:
        # Exercise the actual inbox job entry and shared import with a local fake queue.
        config = replace(config, inbox_url="http://inbox.test", inbox_token="fixture-token")
        pipeline.load_config.return_value = config
        monkeypatch.setenv("XDG_RUNTIME_DIR", str(tmp_path))
        queue = Mock()
        job = inbox._Job(id=1, url=CANONICAL_URL, claim_id="a" * 32)
        monkeypatch.setattr(inbox, "_poll", lambda _api, _ollama, cfg: inbox._process_job(queue, job, cfg))
        assert cli.main(["inbox"]) == 0
        queue.result.assert_called_once_with(job, "imported", RECIPE_URL)

    (published,) = pipeline.publish.call_args.args
    saved_oil, saved_vinegar = published.ingredients
    assert (saved_oil.quantity, saved_oil.unit, saved_oil.notes, saved_oil.original_text) == (
        240, "mL", "divided; 1 cup", "1 cup oil",
    )
    assert (saved_vinegar.quantity, saved_vinegar.unit, saved_vinegar.notes, saved_vinegar.original_text) == (
        30, "mL", "2 tablespoons", vinegar.original_text,
    )
    (instruction,) = published.steps
    assert instruction.instruction == (
        "Add 240 mL (1 cup) oil and 30 mL (2 tablespoons) vinegar. Bake at 177 °C for 35 minutes. "
        "Preheat the grill to 180 degrees. Add 1 lb of butter (250 g)."
    )
    assert instruction.timestamp_seconds == instruction.image_timestamp_seconds == 152
    assert 'Check metric measurement in step 1: no reliable conversion for "180 degrees".' in published.warnings
    assert 'Check metric measurement in step 1: conflicting equivalents in "1 lb of butter (250 g)".' in published.warnings


def test_step_pictures_are_chosen_written_and_published(pipeline, config, capsys):
    pipeline.load_config.return_value = replace(config, max_step_images=3)  # RECIPE_MAX_STEP_IMAGES
    pipeline.select_step_frames.side_effect = lambda frames, steps, **options: [(1, frames[0])]
    assert cli.main(["import", INPUT_URL]) == 0
    validated = pipeline.publish.call_args.args[0]
    work_path = pipeline.publish.call_args.kwargs["cover"].parent
    frames = [media.Frame(work_path / "frames" / "t152.jpg", 152, 151.9)]
    assert pipeline.select_step_frames.call_args == call(
        frames, [step.image_timestamp_seconds for step in validated.steps],
        cover_timestamp=validated.cover_image_timestamp_seconds, limit=3,
    )
    assert pipeline.write_step_images.call_args == call(
        work_path, video=work_path / "video.mp4", chosen=[(1, frames[0])],
    )
    assert pipeline.publish.call_args.kwargs["step_images"] == {1: work_path / "step-1.webp"}
    assert list(config.work_root.iterdir()) == []
    assert capsys.readouterr() == (f"{RECIPE_URL}\n", f"{REPORT}\n")


@pytest.mark.parametrize(
    "stage, error_type, kept_files",
    [
        ("canonicalise_url", sources.SourceError, set()),
        ("load_config", ConfigError, set()),
        ("work_dir", workdir.WorkDirError, set()),
        ("fetch_metadata", sources.SourceError, set()),
        ("download_video", sources.SourceError, set()),
        ("select_caption_track", transcript.TranscriptError, set()),
        ("extract_audio", media.MediaError, set()),
        ("download_whisper_models", transcript.TranscriptError, set()),
        ("transcribe_audio", transcript.TranscriptError, set()),
        ("extract_frames", media.MediaError, set()),
        ("synthesize", synthesis.SynthesisError, set()),
        ("validate_draft", recipe.RecipeValidationError, set()),
        ("_write_recipe", workdir.WorkDirError, set()),
        ("write_cover", media.MediaError, {"recipe.json"}),
        ("publish", mealie.MealieError, {"recipe.json", "cover.png"}),
    ],
)
def test_failure_stops_pipeline_and_cleans_up(pipeline, config, capsys, stage, error_type, kept_files):
    # A caption or subtitle track that cannot be downloaded or read does not stop the import (tests below).
    # Captions are present for the Whisper stages: only WhisperUnavailable makes them the transcript, so a failing
    # Whisper run (exit N, timeout, unreadable output, GPU lock) fails the import (ADR 0005).
    detail = "Failure.\nCheck the stage."
    if stage == "publish":
        detail += f" ({TOKEN})"
    getattr(pipeline, stage).side_effect = error_type(detail)

    assert cli.main(["import", INPUT_URL]) == 1
    assert pipeline.mock_calls[-1][0] == stage
    out, err = capsys.readouterr()
    assert out == ""
    assert TOKEN not in err
    lines = err.splitlines()
    assert lines[0].startswith("recipe import: Failure. Check the stage.")
    directories = list(config.work_root.glob("import-*"))
    if kept_files:
        (directory,) = directories
        assert {file.name for file in directory.iterdir()} == kept_files | {workdir.MARKER_NAME}
        assert lines[1:] == [
            f"Kept import artifacts at {directory}",
            f"Retry publishing without inference: recipe publish {directory / 'recipe.json'}",
            REPORT,
        ]
    else:
        assert directories == []
        assert lines[1:] == [REPORT]


@pytest.mark.parametrize("publish_fails", [False, True])
def test_keep_artifacts_preserves_all_files(pipeline, config, capsys, publish_fails):
    if publish_fails:
        pipeline.publish.side_effect = mealie.MealieError("Check Mealie.")
    assert cli.main(["import", INPUT_URL, "--keep-artifacts"]) == int(publish_fails)
    (directory,) = config.work_root.glob("import-*")
    assert {file.name for file in directory.iterdir()} == {
        workdir.MARKER_NAME, "video.mp4", "en-orig.json3", "audio.wav", "frames", "thumbnail.webp", "recipe.json",
        "cover.png",
    }
    assert pipeline.transcribe_audio.call_args.kwargs["keep_audio"] is True
    assert f"Kept import artifacts at {directory}" in capsys.readouterr().err


def test_sigterm_raises_through_workdir_and_restores_handler(pipeline, config, capsys):
    previous = signal.getsignal(signal.SIGTERM)

    def interrupt(*args, **kwargs):
        signal.raise_signal(signal.SIGTERM)
        pytest.fail("SIGTERM did not raise")

    pipeline.write_cover.side_effect = interrupt
    assert cli.main(["import", INPUT_URL]) == 128 + signal.SIGTERM
    assert signal.getsignal(signal.SIGTERM) == previous
    pipeline.publish.assert_not_called()
    (directory,) = config.work_root.glob("import-*")
    assert {file.name for file in directory.iterdir()} == {workdir.MARKER_NAME, "recipe.json"}
    assert capsys.readouterr() == ("", (
        f"recipe import: Interrupted by SIGTERM.\nKept import artifacts at {directory}\n"
        f"Retry publishing without inference: recipe publish {directory / 'recipe.json'}\n{REPORT}\n"
    ))


def test_import_requires_mealie_config_before_retrieval(pipeline, config, capsys):
    pipeline.load_config.return_value = replace(config, mealie_url=None, mealie_token=None)
    assert cli.main(["import", INPUT_URL]) == 1
    pipeline.work_dir.assert_not_called()
    assert "Missing configuration: RECIPE_MEALIE_URL, RECIPE_MEALIE_TOKEN" in capsys.readouterr().err


def test_schema_error_is_reported_without_payload(pipeline, config, capsys):
    def invalid(*args, **kwargs):
        return recipe.Provenance.model_validate({"transcript": TOKEN})

    pipeline.validate_draft.side_effect = invalid
    assert cli.main(["import", INPUT_URL]) == 1
    assert list(config.work_root.iterdir()) == []
    assert capsys.readouterr() == (
        "", f"recipe import: Recipe validation failed; flag the import for manual review.\n{REPORT}\n",
    )


@pytest.mark.parametrize(("stage", "error_type"), [
    ("download_caption", sources.SourceError), ("parse_json3", transcript.TranscriptError),
])
def test_failed_cross_check_captions_do_not_stop_the_import(pipeline, capsys, stage, error_type):
    getattr(pipeline, stage).side_effect = error_type("yt-dlp failed (exit 1): ERROR: HTTP 429 from <url>")
    assert cli.main(["import", INPUT_URL]) == 0
    assert pipeline.synthesize.call_args.kwargs["transcript"] == pipeline.transcribe_audio.return_value
    assert pipeline.synthesize.call_args.kwargs["captions"] is None
    assert not pipeline.transcribe_audio.call_args.kwargs["has_matching_original_captions"]
    assert capsys.readouterr() == (f"{RECIPE_URL}\n", f"{REPORT}\n")


@pytest.mark.parametrize("stage", ["download_whisper_models", "transcribe_audio"])
def test_captions_are_the_transcript_when_whisper_is_unavailable(pipeline, capsys, stage):
    getattr(pipeline, stage).side_effect = transcript.WhisperUnavailable(UNAVAILABLE)
    assert cli.main(["import", INPUT_URL]) == 0
    captions = transcript.Transcript(pipeline.parse_json3.return_value, "asr-captions", "en", "en-orig")
    assert pipeline.synthesize.call_args.kwargs["transcript"] == captions
    assert pipeline.synthesize.call_args.kwargs["captions"] is None  # never cross-checked against itself
    validated = pipeline.publish.call_args.args[0]
    assert (validated.provenance.transcript, validated.provenance.transcript_language) == ("asr-captions", "en")
    notice = f"Whisper was unavailable, so YouTube's automatic captions are the transcript: {UNAVAILABLE}"
    assert notice in validated.warnings
    assert LANGUAGE_WARNING not in validated.warnings
    assert capsys.readouterr() == (f"{RECIPE_URL}\n", f"recipe import: warning: {notice}\n{REPORT}\n")


@pytest.mark.parametrize("captions", ["none-listed", "download-failed"])
def test_unavailable_whisper_without_captions_fails(pipeline, config, capsys, captions):
    if captions == "none-listed":
        pipeline.select_caption_track.return_value = None
    else:
        pipeline.download_caption.side_effect = sources.SourceError("yt-dlp failed (exit 1): ERROR: HTTP 429")
    pipeline.transcribe_audio.side_effect = transcript.WhisperUnavailable(UNAVAILABLE)
    assert cli.main(["import", INPUT_URL]) == 1
    pipeline.synthesize.assert_not_called()
    assert list(config.work_root.iterdir()) == []
    assert capsys.readouterr() == ("", f"recipe import: {UNAVAILABLE}\n{REPORT}\n")


@pytest.fixture
def listed_subtitles(pipeline):
    """The video lists manual English subtitles and the original automatic captions; the real selection chooses."""
    pipeline.fetch_metadata.return_value = {**pipeline.fetch_metadata.return_value, **CAPTION_METADATA}
    pipeline.select_caption_track.side_effect = REAL_SELECT_CAPTION_TRACK
    return pipeline


def fail_subtitles(pipeline, failure, *, captions=None):
    """Make the manual subtitles fail as ``failure`` says; then the captions download, or raise ``captions``."""
    error_type, cause = SUBTITLE_FAILURES[failure]
    download, segments = pipeline.download_caption.side_effect, pipeline.parse_json3.return_value
    subtitles = download
    if error_type is sources.SourceError:
        subtitles = error_type(cause)
    else:  # downloaded, but unreadable, or only sound tags that the real parser drops
        parsed = error_type(cause) if error_type else lambda _path: REAL_PARSE_JSON3(SOUND_TAGS_ONLY)
        pipeline.parse_json3.side_effect = in_turn(parsed, lambda _path: segments)
    pipeline.download_caption.side_effect = in_turn(subtitles, captions or download)
    return cause


def test_usable_manual_subtitles_are_the_transcript(listed_subtitles, capsys):
    pipeline = listed_subtitles
    assert cli.main(["import", INPUT_URL]) == 0
    assert pipeline.select_caption_track.call_args_list == [call(pipeline.fetch_metadata.return_value)]
    assert [entry.args[1] for entry in pipeline.download_caption.call_args_list] == ["en"]
    pipeline.extract_audio.assert_not_called()
    pipeline.transcribe_audio.assert_not_called()
    assert pipeline.synthesize.call_args.kwargs["transcript"] == transcript.Transcript(
        pipeline.parse_json3.return_value, "manual-subtitles", "en", "en",
    )
    assert pipeline.synthesize.call_args.kwargs["captions"] is None
    assert capsys.readouterr() == (f"{RECIPE_URL}\n", f"{REPORT}\n")


@pytest.mark.parametrize("failure", SUBTITLE_FAILURES)
def test_unusable_manual_subtitles_fall_back_to_whisper(listed_subtitles, capsys, failure):
    pipeline = listed_subtitles
    cause = fail_subtitles(pipeline, failure)
    assert cli.main(["import", INPUT_URL]) == 0
    metadata = pipeline.fetch_metadata.return_value
    assert pipeline.select_caption_track.call_args_list == [call(metadata), call(metadata, include_manual=False)]
    assert [entry.args[1] for entry in pipeline.download_caption.call_args_list] == ["en", "en-orig"]
    # As without manual subtitles: Whisper is the transcript, and the original automatic captions cross-check it.
    assert pipeline.synthesize.call_args.kwargs["transcript"] == pipeline.transcribe_audio.return_value
    assert pipeline.synthesize.call_args.kwargs["captions"] == transcript.Transcript(
        pipeline.parse_json3.return_value, "asr-captions", "en", "en-orig",
    )
    validated = pipeline.publish.call_args.args[0]
    assert (validated.provenance.transcript, validated.provenance.transcript_language) == ("whisper", "en")
    notice = f"YouTube's manual subtitles could not be used, so Whisper transcribed the audio: {cause}"
    assert validated.warnings.count(notice) == 1
    assert capsys.readouterr() == (f"{RECIPE_URL}\n", f"recipe import: warning: {notice}\n{REPORT}\n")


@pytest.mark.parametrize("failure", ["http-403", "no-spoken-lines"])
def test_captions_are_the_transcript_when_subtitles_fail_and_whisper_is_unavailable(listed_subtitles, capsys, failure):
    pipeline = listed_subtitles
    cause = fail_subtitles(pipeline, failure)
    pipeline.transcribe_audio.side_effect = transcript.WhisperUnavailable(UNAVAILABLE)
    assert cli.main(["import", INPUT_URL]) == 0
    captions = transcript.Transcript(pipeline.parse_json3.return_value, "asr-captions", "en", "en-orig")
    assert pipeline.synthesize.call_args.kwargs["transcript"] == captions
    assert pipeline.synthesize.call_args.kwargs["captions"] is None
    validated = pipeline.publish.call_args.args[0]
    assert (validated.provenance.transcript, validated.provenance.transcript_language) == ("asr-captions", "en")
    notices = [
        f"YouTube's manual subtitles could not be used: {cause}",
        f"Whisper was unavailable, so YouTube's automatic captions are the transcript: {UNAVAILABLE}",
    ]
    assert [warning for warning in validated.warnings if warning in notices] == notices
    stderr = "".join(f"recipe import: warning: {notice}\n" for notice in notices)
    assert capsys.readouterr() == (f"{RECIPE_URL}\n", f"{stderr}{REPORT}\n")


@pytest.mark.parametrize("failure", ["http-403", "no-spoken-lines"])
@pytest.mark.parametrize("captions", ["none-listed", "download-failed"])
def test_subtitle_failure_and_unavailable_whisper_without_captions_fails(
    listed_subtitles, config, capsys, failure, captions,
):
    pipeline = listed_subtitles
    if captions == "none-listed":
        pipeline.fetch_metadata.return_value["automatic_captions"] = {}
        cause = fail_subtitles(pipeline, failure)
    else:
        cause = fail_subtitles(
            pipeline, failure, captions=sources.SourceError("yt-dlp failed (exit 1): ERROR: HTTP Error 429"),
        )
    pipeline.transcribe_audio.side_effect = transcript.WhisperUnavailable(UNAVAILABLE)
    assert cli.main(["import", INPUT_URL]) == 1
    assert pipeline.download_caption.call_count == (1 if captions == "none-listed" else 2)
    pipeline.synthesize.assert_not_called()
    assert list(config.work_root.iterdir()) == []
    assert capsys.readouterr() == (
        "", f"recipe import: {UNAVAILABLE} YouTube's manual subtitles could not be used either: {cause}\n{REPORT}\n",
    )


@pytest.mark.parametrize("track_language", ["ja", "ja-JP"])
def test_captions_in_another_language_than_whisper_are_left_out(pipeline, capsys, track_language):
    pipeline.select_caption_track.return_value = None
    assert cli.main(["import", INPUT_URL]) == 0
    without_captions = pipeline.publish.call_args.args[0]
    capsys.readouterr()

    # Whisper confidently chose another language than the metadata, whose caption track was selected.
    pipeline.select_caption_track.return_value = transcript.CaptionTrack(
        f"{track_language}-orig", "asr-captions", track_language,
    )
    assert cli.main(["import", INPUT_URL]) == 0
    assert pipeline.download_caption.called
    assert not pipeline.transcribe_audio.call_args.kwargs["has_matching_original_captions"]
    assert pipeline.synthesize.call_args.kwargs["transcript"] == pipeline.transcribe_audio.return_value
    assert pipeline.synthesize.call_args.kwargs["captions"] is None
    assert pipeline.publish.call_args.args[0] == without_captions  # no check, and no warning about it
    assert capsys.readouterr() == (f"{RECIPE_URL}\n", f"{REPORT}\n")


def test_captions_in_a_regional_variant_of_whisper_language_cross_check(pipeline):
    pipeline.select_caption_track.return_value = transcript.CaptionTrack("en-US-orig", "asr-captions", "en-US")
    pipeline.fetch_metadata.return_value["language"] = " en_GB "
    assert cli.main(["import", INPUT_URL]) == 0
    assert pipeline.transcribe_audio.call_args.kwargs["has_matching_original_captions"]
    assert pipeline.synthesize.call_args.kwargs["captions"] == transcript.Transcript(
        pipeline.parse_json3.return_value, "asr-captions", "en-US", "en-US-orig",
    )


@pytest.mark.parametrize(("caption_lines", "counted", "language"), [
    (1, "1 line", None),
    (3, "3 lines", None),
    (0, None, "en"),
])
def test_whisper_without_speech_records_no_transcript(pipeline, capsys, caption_lines, counted, language):
    pipeline.transcribe_audio.return_value = transcript.Transcript((), "whisper", language)
    pipeline.parse_json3.return_value = tuple(  # none: e.g. only [Music] cues, which the parser drops
        transcript.TranscriptSegment(152 + i, 155 + i, "Add rice.") for i in range(caption_lines)
    )
    caption_speech = counted is not None
    assert cli.main(["import", INPUT_URL]) == 0
    assert pipeline.transcribe_audio.call_args.kwargs["has_matching_original_captions"] is caption_speech
    assert pipeline.synthesize.call_args.kwargs["transcript"] == pipeline.transcribe_audio.return_value
    assert pipeline.synthesize.call_args.kwargs["captions"] is None
    validated = pipeline.publish.call_args.args[0]
    assert (validated.provenance.transcript, validated.provenance.transcript_language) == ("none", None)
    notice = (
        f"Whisper heard no speech, but YouTube's automatic captions have {counted} of text; "
        "the recipe was written without a transcript."
    )
    assert (notice in validated.warnings) is caption_speech
    warning = f"recipe import: warning: {notice}\n" if caption_speech else ""
    assert capsys.readouterr() == (f"{RECIPE_URL}\n", f"{warning}{REPORT}\n")


def test_caption_check_warnings_reach_the_recipe(pipeline):
    warning = 'Check rice: the transcript says "two cups", YouTube\'s automatic captions say "three cups".'
    result = pipeline.synthesize.return_value
    pipeline.synthesize.return_value = synthesis.SynthesisResult(
        result.draft, (152,), (152,), (), (), SENT_EVIDENCE, caption_warnings=(warning,),
    )
    assert cli.main(["import", INPUT_URL]) == 0
    warnings = pipeline.publish.call_args.args[0].warnings
    assert warnings.index(LANGUAGE_WARNING) < warnings.index(warning)


def test_chosen_frame_is_the_cover_without_downloading_the_thumbnail(pipeline, capsys):
    result = pipeline.synthesize.return_value
    draft = result.draft.model_copy(update={"cover_image_timestamp_seconds": 152})
    pipeline.synthesize.return_value = synthesis.SynthesisResult(draft, (152,), (152,), (), (), SENT_EVIDENCE)
    assert cli.main(["import", INPUT_URL]) == 0
    pipeline.download_thumbnail.assert_not_called()
    assert pipeline.write_cover.call_args.kwargs["cover_timestamp"] == 152
    assert pipeline.write_cover.call_args.kwargs["thumbnail"] is None
    assert capsys.readouterr() == (f"{RECIPE_URL}\n", f"{REPORT}\n")


@pytest.mark.parametrize(("video_size", "thumbnail", "non_recipe", "expected"), [
    ((480, 854), "landscape", False, 152),
    ((480, 854), "portrait", False, None),
    ((480, 854), "square", False, None),
    ((480, 854), None, False, 152),
    ((480, 854), "landscape", True, None),
    ((854, 480), "landscape", False, None),
    ((480, 480), "landscape", False, None),
    ((None, 854), "landscape", False, None),
])
def test_cover_fallback_respects_portrait_framing(pipeline, monkeypatch, video_size, thumbnail, non_recipe, expected):
    pipeline.fetch_metadata.return_value.update(width=video_size[0], height=video_size[1])
    observation = synthesis.FrameObservation(
        timestamp_seconds=152, scene="Rice in a bowl", visible_ingredients=[], on_screen_text=[],
        quantities_shown=[], shows_finished_dish=True, non_recipe=non_recipe, cover_suitability=8, notes=None,
    )
    pipeline.synthesize.return_value = replace(pipeline.synthesize.return_value, observations=(observation,))
    if thumbnail is None:
        pipeline.download_thumbnail.side_effect = None
    inspect_thumbnail = Mock(return_value=thumbnail == "landscape")
    monkeypatch.setattr(media, "is_landscape_thumbnail", inspect_thumbnail)

    assert cli.main(["import", INPUT_URL]) == 0
    cover = pipeline.write_cover.call_args.kwargs
    assert cover["cover_timestamp"] == expected
    assert (cover["thumbnail"] is not None) == (expected is None and thumbnail is not None)
    assert pipeline.select_step_frames.call_args.kwargs["cover_timestamp"] == expected
    assert inspect_thumbnail.called == (video_size == (480, 854) and thumbnail is not None and not non_recipe)


@pytest.mark.parametrize("missing", [sources.SourceError("yt-dlp failed (exit 1): ERROR: HTTP 404 from <url>"), None],
                         ids=["download-failed", "none-listed"])
def test_missing_thumbnail_never_fails_the_import(pipeline, capsys, missing):
    pipeline.download_thumbnail.side_effect = missing
    pipeline.write_cover.side_effect = None  # no chosen frame and no thumbnail: write_cover returns None
    assert cli.main(["import", INPUT_URL]) == 0
    assert pipeline.write_cover.call_args.kwargs["thumbnail"] is None
    assert pipeline.publish.call_args.kwargs["cover"] is None
    assert capsys.readouterr() == (f"{RECIPE_URL}\n", f"{REPORT}\n")


@pytest.mark.parametrize("ext", ["m3u8", "mpd"])
def test_playlist_thumbnail_is_refused_and_the_import_continues(pipeline, monkeypatch, capsys, ext):
    # The real download_thumbnail, with yt-dlp leaving the playlist a hostile info.json can name as the thumbnail.
    def download_thumbnail(url, path):
        (path / f"{VIDEO_ID}.info.json").write_text(json.dumps({
            "id": VIDEO_ID, "duration": 600, "filesize": 1, "thumbnails": [{"url": "data:,", "ext": ext}],
        }))
        return REAL_DOWNLOAD_THUMBNAIL(url, path)

    def yt_dlp(args, *, cwd, timeout):
        (cwd / f"{VIDEO_ID}.thumbnail.{ext}").write_text("#EXTM3U\n")

    monkeypatch.setattr(sources, "_run", yt_dlp)
    pipeline.download_thumbnail.side_effect = download_thumbnail
    pipeline.write_cover.side_effect = None
    assert cli.main(["import", INPUT_URL]) == 0
    assert pipeline.write_cover.call_args.kwargs["thumbnail"] is None
    assert pipeline.publish.call_args.kwargs["cover"] is None
    assert capsys.readouterr() == (f"{RECIPE_URL}\n", f"{REPORT}\n")


def test_import_can_publish_without_a_cover(pipeline, capsys):
    pipeline.write_cover.side_effect = None
    assert cli.main(["import", INPUT_URL]) == 0
    assert pipeline.publish.call_args.kwargs["cover"] is None
    assert capsys.readouterr() == (f"{RECIPE_URL}\n", f"{REPORT}\n")


@pytest.mark.parametrize("error_type", [httpx.ConnectError, httpx.ReadTimeout])
def test_ollama_transport_error_reaches_cli(pipeline, config, capsys, monkeypatch, tmp_path, error_type):
    monkeypatch.setenv("XDG_RUNTIME_DIR", str(tmp_path))

    def fail(request):
        assert request.url.path == "/api/chat"
        raise error_type("transport failure", request=request)

    pipeline.synthesize.side_effect = partial(synthesize, transport=httpx.MockTransport(fail))
    assert cli.main(["import", INPUT_URL]) == 1
    out, err = capsys.readouterr()
    assert out == ""
    assert error_type.__name__ in err
    if error_type is httpx.ConnectError:
        assert err.startswith(f"recipe import: Cannot connect to Ollama at {config.ollama_url}")
    else:
        assert err.startswith("recipe import: Timed out after 300 s waiting for Ollama")
    pipeline.publish.assert_not_called()
    assert list(config.work_root.iterdir()) == []


def test_partial_recipe_write_is_not_retained(pipeline, config, monkeypatch, capsys):
    def fail_replace(self, target):
        raise OSError(errno.ENOSPC, "No space left on device")

    monkeypatch.setattr(Path, "replace", fail_replace)
    assert cli.main(["import", INPUT_URL]) == 1
    assert list(config.work_root.iterdir()) == []
    pipeline.write_cover.assert_not_called()
    assert "Cannot save recipe.json; check free space" in capsys.readouterr().err


def test_cleanup_failure_reports_that_recipe_was_published(pipeline, config, monkeypatch, capsys):
    def fail_cleanup(*args, **kwargs):
        raise OSError(errno.EACCES, "Permission denied")

    monkeypatch.setattr(workdir, "_clean", fail_cleanup)
    assert cli.main(["import", INPUT_URL]) == 1
    (directory,) = config.work_root.glob("import-*")
    out, err = capsys.readouterr()
    assert out == ""
    assert f"Recipe published at {RECIPE_URL}, but cleanup failed" in err
    assert f"Kept import artifacts at {directory}" in err



REAL_USAGE = cli._Usage
REAL_DISK_USAGE = workdir.disk_usage


@pytest.mark.parametrize("fails", [False, True])
def test_each_import_reports_its_resource_use(pipeline, config, capsys, monkeypatch, fails):
    monkeypatch.setattr(cli, "_Usage", REAL_USAGE)
    monkeypatch.setattr(cli.gpu, "vram_used", lambda: 3 * 2**30)
    seen = []

    def disk_usage(path):
        seen.append(sorted(entry.name for entry in path.iterdir()) if path.exists() else None)
        return REAL_DISK_USAGE(path)

    monkeypatch.setattr(cli.workdir, "disk_usage", disk_usage)
    if fails:
        pipeline.synthesize.side_effect = synthesis.SynthesisError("Cannot connect to Ollama.")
    assert cli.main(["import", INPUT_URL]) == int(fails)
    out, err = capsys.readouterr()
    *_, report = err.splitlines()
    assert re.fullmatch(
        r"Resources: \d+\.\d s; VRAM peak 3\.00 GiB \(\+0\.00 GiB since the start\); RAM peak \d+\.\d MiB importer, "
        r"\d+\.\d MiB largest subprocess; temp disk peak \d+\.\d MiB\.",
        report,
    )
    # The last sample sees the import's files, just before cleanup removes them.
    final = [workdir.MARKER_NAME, "audio.wav", "en-orig.json3", "frames", "video.mp4"]
    if not fails:
        final += ["cover.png", "recipe.json", "thumbnail.webp"]
    assert seen[-1] == sorted(final)
    assert list(config.work_root.iterdir()) == []
    assert out == ("" if fails else f"{RECIPE_URL}\n")


# Diagnostics log (importer/logs.py)


def log_lines(state_home):
    """The log's messages without their timestamps."""
    return [line.split(" ", 2)[2] for line in (state_home / "recipe" / "importer.log").read_text().splitlines()]


def test_an_import_writes_the_log(pipeline, capsys, state_home):
    assert cli.main(["import", INPUT_URL]) == 0
    lines = log_lines(state_home)
    assert lines[0] == "INFO importer.cli: Command started command=import urls=1"
    assert lines[1:4] == [
        f"INFO importer.cli: Import started video_id={VIDEO_ID}",
        f"INFO importer.cli: Import {REPORT}",
        "INFO importer.cli: Import succeeded",
    ]
    assert re.fullmatch(r"INFO importer\.cli: Command finished command=import status=0 elapsed_s=\d+\.\d{3}", lines[4])
    assert len(lines) == 5


def test_the_mealie_token_never_reaches_the_log(pipeline, config, capsys, state_home):
    def publish(validated, *, cover, config, step_images=None):
        leaky = logging.getLogger("importer.mealie")
        leaky.info("token %s and Authorization: Bearer %s", config.mealie_token, config.mealie_token)
        raise mealie.MealieError(f"Mealie rejected {config.mealie_token} at {config.mealie_url}/api/recipes")

    pipeline.publish.side_effect = publish
    assert cli.main(["import", INPUT_URL]) == 1
    (directory,) = config.work_root.glob("import-*")
    assert cli.main(["publish", str(directory / "recipe.json")]) == 1
    text = (state_home / "recipe" / "importer.log").read_text()
    assert TOKEN not in text and "mealie.test" not in text
    assert text.count("importer.mealie: token [redacted] and Authorization: [redacted]") == 2
    assert "INFO importer.cli: Import failed cause=MealieError" in text  # the type, never the message
    assert "INFO importer.cli: Publish failed cause=MealieError" in text
    assert "Mealie rejected" not in text
    assert TOKEN not in capsys.readouterr().err


@pytest.mark.parametrize("problem", ["state home is a file", "log directory is read-only"])
def test_an_unwritable_log_does_not_fail_the_import(pipeline, capsys, state_home, problem):
    if problem == "state home is a file":
        state_home.write_text("not a directory")
        log = state_home / "recipe" / "importer.log"
        reason = "Not a directory"
    else:
        if os.geteuid() == 0:
            pytest.skip("root ignores directory permissions")
        (state_home / "recipe").mkdir(parents=True)
        (state_home / "recipe").chmod(0o500)
        log = state_home / "recipe" / "importer.log"
        reason = "Permission denied"
    try:
        assert cli.main(["import", INPUT_URL]) == 0
    finally:
        if problem != "state home is a file":
            (state_home / "recipe").chmod(0o700)
    assert capsys.readouterr() == (f"{RECIPE_URL}\n", (
        f"recipe: warning: cannot write the log {log} ({reason}); continuing without it.\n{REPORT}\n"
    ))
    assert not log.exists()



# Resource limits (recipe-2ns.5)


def test_configured_limits_reach_the_expensive_steps(pipeline, config, capsys):
    pipeline.load_config.return_value = replace(config, max_video_minutes=30, max_download_mb=100, max_frames=20)
    assert cli.main(["import", INPUT_URL]) == 0
    limits = sources.Limits(max_duration_seconds=1800, max_download_bytes=100 * 2**20)
    assert pipeline.fetch_metadata.call_args.kwargs == {"limits": limits}
    assert pipeline.download_video.call_args.kwargs == {"limits": limits}
    assert pipeline.extract_frames.call_args.kwargs["max_frames"] == 20


def test_short_video_duration_selects_dense_frames_for_watch_url(pipeline):
    pipeline.fetch_metadata.return_value["duration"] = 48
    assert cli.main(["import", INPUT_URL]) == 0
    assert pipeline.extract_frames.call_args.kwargs["interval_seconds"] == 3


@pytest.mark.parametrize("cap_mb, free_mib, message", [
    # 2 x the 25 MiB download (streams and merged MP4), 600 s of WAV (18.3 MiB) and 64 MiB for the other files.
    (64, None, "The import would need about 132.3 MiB of temporary disk space, more than the 64.0 MiB "
               "RECIPE_MAX_TEMP_DISK_MB allows; use a shorter or smaller video."),
    (2048, 100, "Not enough free disk space for the import: it needs about 132.3 MiB, and 100.0 MiB is free in {root}. "
                "Free some space, or set RECIPE_WORK_ROOT to a larger disk."),
])
def test_temp_disk_is_checked_before_the_download(pipeline, config, capsys, monkeypatch, cap_mb, free_mib, message):
    pipeline.load_config.return_value = replace(config, max_temp_disk_mb=cap_mb)
    if free_mib is not None:
        monkeypatch.setattr(workdir, "free_space", lambda path: free_mib * 2**20)
    assert cli.main(["import", INPUT_URL]) == 1
    assert capsys.readouterr().err.splitlines()[0] == f"recipe import: {message.format(root=config.work_root)}"
    pipeline.download_video.assert_not_called()
    assert list(config.work_root.iterdir()) == []


def test_exactly_enough_temp_disk_goes_ahead(pipeline, config, capsys, monkeypatch):
    need = 2 * 25 * 2**20 + 600 * 32_000 + 64 * 2**20
    monkeypatch.setattr(workdir, "free_space", lambda path: need)
    pipeline.load_config.return_value = replace(config, max_temp_disk_mb=133)  # 139,460,608 bytes
    assert cli.main(["import", INPUT_URL]) == 0

# Duplicate check before an import (recipe-2ns.1)


REAL_FIND_EXISTING = mealie.find_existing
REAL_PUBLISH = mealie.publish


@pytest.fixture
def fake_mealie(pipeline, config):
    """The real duplicate check and publisher, talking to test_mealie's FakeMealie; the cover is a real PNG."""
    from test_mealie import PNG, TOKEN as MEALIE_TOKEN, FakeMealie

    fake = FakeMealie()
    transport = httpx.MockTransport(fake)
    pipeline.load_config.return_value = replace(config, mealie_token=MEALIE_TOKEN)
    pipeline.find_existing.side_effect = partial(REAL_FIND_EXISTING, transport=transport)
    pipeline.publish.side_effect = partial(REAL_PUBLISH, transport=transport)

    def cover(path, **options):
        path.write_bytes(PNG)
        return path

    pipeline.write_cover.side_effect = cover
    return fake


def test_a_second_import_of_the_same_video_is_skipped_with_the_link(pipeline, fake_mealie, capsys, state_home):
    result = pipeline.synthesize.return_value
    pipeline.synthesize.return_value = replace(result, draft=result.draft.model_copy(update={"title": "Tomato Soup"}))
    assert cli.main(["import", INPUT_URL]) == 0
    link = capsys.readouterr().out.strip()
    assert link.startswith("http://mealie.test/g/home/r/")
    (category,) = fake_mealie.find(link.rsplit("/", 1)[1])["recipeCategory"]
    assert category["name"] == "Soups & Stews"
    pipeline.reset_mock()
    fake_mealie.requests.clear()

    assert cli.main(["import", f"https://www.youtube.com/watch?v={VIDEO_ID}"]) == 0
    assert capsys.readouterr() == (f"{link}\n", (
        f"recipe import: already in Mealie: {link} (--force imports it again).\n{REPORT}\n"
    ))
    assert [entry[0] for entry in pipeline.mock_calls] == ["load_config", "canonicalise_url", "load_config",
                                                           "find_existing"]  # nothing downloaded
    assert pipeline.find_existing.call_args.args == (CANONICAL_URL,)
    assert {method for method, _ in fake_mealie.requests} == {"GET"}
    assert "INFO importer.cli: Import skipped existing=1" in log_lines(state_home)


def test_force_imports_again_and_never_replaces_the_existing_recipe(pipeline, fake_mealie, capsys):
    assert cli.main(["import", INPUT_URL]) == 0
    first = capsys.readouterr().out.strip()

    # The same recipe and cover again: the publisher returns the completed publication instead of a copy.
    assert cli.main(["import", INPUT_URL, "--force"]) == 0
    assert capsys.readouterr().out.strip() == first
    assert pipeline.find_existing.call_count == 1  # only the first, unforced import looked
    assert len(fake_mealie.recipes) == 1

    # A different draft: a second recipe next to the first one, which is left as it was.
    stored = copy.deepcopy(next(iter(fake_mealie.recipes.values())))
    result = pipeline.synthesize.return_value
    changed = result.draft.model_copy(update={"description": "A second, corrected extraction."})
    pipeline.synthesize.return_value = replace(result, draft=changed)
    assert cli.main(["import", INPUT_URL, "--force"]) == 0
    second = capsys.readouterr().out.strip()
    assert second != first
    assert len(fake_mealie.recipes) == 2
    assert fake_mealie.find(first.rsplit("/", 1)[1]) == stored
    assert pipeline.find_existing.call_count == 1  # --force skips the check

    assert cli.main(["import", INPUT_URL]) == 0
    out, err = capsys.readouterr()
    assert out.strip() in (first, second)
    assert "and 1 more (--force imports it again)." in err


def test_a_failed_duplicate_check_fails_the_import_before_any_download(pipeline, config, capsys):
    def unreachable(request):
        raise httpx.ConnectError("refused", request=request)

    pipeline.find_existing.side_effect = partial(REAL_FIND_EXISTING, transport=httpx.MockTransport(unreachable))
    assert cli.main(["import", INPUT_URL]) == 1
    out, err = capsys.readouterr()
    assert out == ""
    assert err.splitlines() == [
        "recipe import: Cannot reach Mealie to read the importer's Mealie user (ConnectError); check "
        "RECIPE_MEALIE_URL and that Mealie runs. The duplicate check needs Mealie; --force imports without it.",
        REPORT,
    ]
    pipeline.work_dir.assert_not_called()
    pipeline.fetch_metadata.assert_not_called()
    assert not config.work_root.exists() or not any(config.work_root.iterdir())

    assert cli.main(["import", INPUT_URL, "--force"]) == 0  # no check: the import goes ahead
    assert pipeline.find_existing.call_count == 1
    assert capsys.readouterr().out == f"{RECIPE_URL}\n"


def test_batch_summary_lists_skipped_videos(batch, capsys):
    existing = recipe_link("existing")
    batch.find_existing.side_effect = lambda url, **_: [existing] if url.endswith(BATCH_IDS[1]) else []
    assert cli.main(["import", *BATCH]) == 0
    out, err = capsys.readouterr()
    assert out.splitlines() == [
        f"1/3 imported: {BATCH[0]} -> {recipe_link(BATCH_IDS[0])}",
        f"2/3 skipped: {BATCH[1]} -> {existing} (already in Mealie)",
        f"3/3 imported: {BATCH[2]} -> {recipe_link(BATCH_IDS[2])}",
        "2 imported, 1 skipped.",
    ]
    assert f"Skipped 2/3: already in Mealie at {existing}" in err.splitlines()
    assert batch.publish.call_count == 2

# recipe publish: retry a failed publication from the retained recipe.json and cover


@pytest.fixture
def retained(pipeline, config, capsys, monkeypatch):
    """A failed publication's import directory, with every retrieval and inference stage failing from now on.

    Returns the directory and the recipe the failed attempt sent.
    """
    publish = pipeline.publish.side_effect
    pipeline.publish.side_effect = mealie.MealieError("Mealie is unavailable.")
    assert cli.main(["import", INPUT_URL]) == 1
    (directory,) = config.work_root.glob("import-*")
    sent = pipeline.publish.call_args.args[0]
    capsys.readouterr()

    def no_request(self, request):
        raise AssertionError(f"unexpected request to {request.url}")

    monkeypatch.setattr(httpx.HTTPTransport, "handle_request", no_request)  # no Ollama, no YouTube
    pipeline.reset_mock()
    for name, stage in pipeline._mock_children.items():
        if name not in ("load_config", "publish"):
            stage.side_effect = AssertionError(f"{name} must not run when publishing a saved recipe")
    pipeline.publish.side_effect = publish
    return directory, sent


def test_failed_publication_is_retried_without_inference(pipeline, config, capsys, retained):
    directory, sent = retained
    assert cli.main(["publish", str(directory / "recipe.json")]) == 0
    assert [entry[0] for entry in pipeline.mock_calls] == ["load_config", "load_config", "publish"]
    assert pipeline.publish.call_args == call(sent, cover=directory / "cover.png", step_images={}, config=config)
    assert capsys.readouterr() == (f"{RECIPE_URL}\n", "")
    assert list(config.work_root.iterdir()) == []  # published: nothing left to retry


def test_a_retry_publishes_the_step_pictures_the_failed_import_kept(pipeline, config, capsys):
    pipeline.select_step_frames.side_effect = lambda frames, steps, **options: [(1, frames[0])]
    publish = pipeline.publish.side_effect
    pipeline.publish.side_effect = mealie.MealieError("Mealie is unavailable.")
    assert cli.main(["import", INPUT_URL]) == 1
    (directory,) = config.work_root.glob("import-*")
    first = pipeline.publish.call_args
    assert first.kwargs["step_images"] == {1: directory / "step-1.webp"}
    assert sorted(path.name for path in directory.iterdir()) == sorted(
        [workdir.MARKER_NAME, "recipe.json", "cover.png", "step-1.webp"],
    )
    capsys.readouterr()

    pipeline.publish.side_effect = publish
    assert cli.main(["publish", str(directory / "recipe.json")]) == 0
    # The same recipe, cover and pictures as the failed attempt: the same publication, so a leftover stage resumes.
    assert pipeline.publish.call_args == call(
        first.args[0], cover=directory / "cover.png", step_images={1: directory / "step-1.webp"}, config=config,
    )
    assert capsys.readouterr() == (f"{RECIPE_URL}\n", "")
    assert list(config.work_root.iterdir()) == []


def test_failed_retry_keeps_the_directory_for_another_retry(pipeline, config, capsys, retained):
    directory, sent = retained
    publish = pipeline.publish.side_effect
    pipeline.publish.side_effect = mealie.MealieError(f"Mealie is still unavailable ({TOKEN}).")
    assert cli.main(["publish", str(directory / "recipe.json")]) == 1
    assert capsys.readouterr() == ("", "recipe publish: Mealie is still unavailable ([redacted]).\n")
    assert {file.name for file in directory.iterdir()} == {workdir.MARKER_NAME, "recipe.json", "cover.png"}
    assert not workdir.is_active(directory, config.work_root)
    pipeline.publish.side_effect = publish
    assert cli.main(["publish", str(directory / "recipe.json")]) == 0
    assert pipeline.publish.call_args.args[0] == sent
    assert list(config.work_root.iterdir()) == []


def test_retry_holds_the_directory_against_cleanup_and_other_retries(pipeline, config, capsys, retained):
    directory, _ = retained
    seen = []

    def publish(validated, *, cover, config, step_images):
        seen.append({result.path: result.outcome for result in workdir.clean_up(config.work_root, retention=WEEK0)})
        assert cli.main(["publish", str(directory / "recipe.json")]) == 1
        return RECIPE_URL

    pipeline.publish.side_effect = publish
    assert cli.main(["publish", str(directory / "recipe.json")]) == 0
    assert seen == [{directory: workdir.Outcome.ACTIVE}]
    out, err = capsys.readouterr()
    assert out == f"{RECIPE_URL}\n"
    assert err == f"recipe publish: Refusing {directory}: an import or publish is still running in it.\n"
    assert list(config.work_root.iterdir()) == []


def test_a_running_import_cannot_be_published(pipeline, config, capsys, retained):
    with workdir.work_dir(config.work_root, "running") as work:
        work.recipe_file.write_text("{}")
        assert cli.main(["publish", str(work.recipe_file)]) == 1
        assert "an import or publish is still running in it" in capsys.readouterr().err
        assert sorted(file.name for file in work.path.iterdir()) == [workdir.MARKER_NAME, "recipe.json"]
    pipeline.publish.assert_not_called()


def test_keep_artifacts_is_offered_and_honoured_by_the_retry(pipeline, config, capsys, monkeypatch):
    publish = pipeline.publish.side_effect
    pipeline.publish.side_effect = mealie.MealieError("Mealie is unavailable.")
    assert cli.main(["import", INPUT_URL, "--keep-artifacts"]) == 1
    (directory,) = config.work_root.glob("import-*")
    files = sorted(file.name for file in directory.iterdir())
    assert capsys.readouterr().err.splitlines()[-2:] == [
        f"Retry publishing without inference: recipe publish {directory / 'recipe.json'} --keep-artifacts", REPORT,
    ]
    pipeline.publish.side_effect = publish
    assert cli.main(["publish", str(directory / "recipe.json"), "--keep-artifacts"]) == 0
    assert sorted(file.name for file in directory.iterdir()) == files
    assert not workdir.is_active(directory, config.work_root)


def test_retry_hint_quotes_the_path(pipeline, config, capsys, tmp_path):
    root = tmp_path / "work root"
    pipeline.load_config.return_value = replace(config, work_root=root)
    pipeline.publish.side_effect = mealie.MealieError("Mealie is unavailable.")
    assert cli.main(["import", INPUT_URL]) == 1
    (directory,) = root.glob("import-*")
    assert capsys.readouterr().err.splitlines()[-2:] == [
        f"Retry publishing without inference: recipe publish '{directory / 'recipe.json'}'", REPORT,
    ]


@pytest.mark.parametrize("with_cover", [True, False])
def test_a_recipe_outside_the_work_root_is_published_as_it_is(pipeline, config, capsys, retained, tmp_path, with_cover):
    directory, sent = retained
    elsewhere = tmp_path / "edited"
    elsewhere.mkdir()
    (elsewhere / "recipe.json").write_bytes((directory / "recipe.json").read_bytes())
    if with_cover:
        (elsewhere / "cover.png").write_bytes(b"png")
    pipeline.publish.side_effect = None
    pipeline.publish.return_value = RECIPE_URL
    assert cli.main(["publish", str(elsewhere / "recipe.json")]) == 0
    cover = elsewhere / "cover.png" if with_cover else None
    assert pipeline.publish.call_args == call(sent, cover=cover, step_images={}, config=config)
    out, err = capsys.readouterr()
    assert out == f"{RECIPE_URL}\n"
    assert err == ("" if with_cover else (
        f"recipe publish: warning: no cover.png next to {elsewhere / 'recipe.json'}; publishing without a cover.\n"
    ))
    assert sorted(file.name for file in elsewhere.iterdir()) == ["cover.png", "recipe.json"][not with_cover:]
    assert {file.name for file in directory.iterdir()} == {workdir.MARKER_NAME, "recipe.json", "cover.png"}


@pytest.mark.parametrize("content, message", [
    (None, "Cannot read {path}: No such file or directory."),
    ("not json", "{path} is not a valid recipe: top level: Invalid JSON: "),
    ('{"schemaVersion": 1}', "{path} is not a valid recipe: title: Field required; "),
])
def test_an_unreadable_or_invalid_recipe_is_not_published(pipeline, config, capsys, retained, content, message):
    directory, _ = retained
    path = directory / "recipe.json"
    if content is None:
        path.unlink()
    else:
        path.write_text(content)
    assert cli.main(["publish", str(path)]) == 1
    pipeline.publish.assert_not_called()
    assert capsys.readouterr().err.startswith(f"recipe publish: {message.format(path=path)}")
    assert directory.is_dir()


def test_only_the_recipe_json_of_an_import_directory_is_published_from_the_work_root(pipeline, config, capsys,
                                                                                    retained):
    directory, _ = retained
    other = directory / "other.json"
    other.write_bytes((directory / "recipe.json").read_bytes())
    unmarked = config.work_root / "import-unmarked"
    unmarked.mkdir()
    (unmarked / "recipe.json").write_bytes(other.read_bytes())
    assert cli.main(["publish", str(other)]) == 1
    assert cli.main(["publish", str(unmarked / "recipe.json")]) == 1
    pipeline.publish.assert_not_called()
    assert capsys.readouterr().err.splitlines() == [
        f"recipe publish: Refusing {other}: only the recipe.json of an import directory can be published from the "
        "work root.",
        f"recipe publish: Refusing {unmarked}: it has no valid importer marker, so the importer did not create it.",
    ]
    assert directory.is_dir() and unmarked.is_dir()


def test_publish_requires_mealie_config_before_reading(pipeline, config, capsys, retained):
    directory, _ = retained
    pipeline.load_config.return_value = replace(config, mealie_token=None)
    assert cli.main(["publish", str(directory / "recipe.json")]) == 1
    assert capsys.readouterr().err.startswith("recipe publish: Missing configuration: RECIPE_MEALIE_TOKEN.")
    pipeline.publish.assert_not_called()
    assert directory.is_dir()


def test_retry_reports_a_failed_removal_after_publishing(pipeline, config, capsys, retained, monkeypatch):
    directory, _ = retained

    def fail_cleanup(*args, **kwargs):
        raise OSError(errno.EACCES, "Permission denied")

    monkeypatch.setattr(workdir, "_clean", fail_cleanup)
    assert cli.main(["publish", str(directory / "recipe.json")]) == 1
    assert capsys.readouterr() == ("", (
        f"recipe publish: Recipe published at {RECIPE_URL}, but cleanup failed: Cannot remove the import directory "
        f"{directory}: Permission denied.\n"
    ))
    assert directory.is_dir()


def test_ctrl_c_during_a_retry_keeps_the_directory(pipeline, config, capsys, retained):
    directory, _ = retained
    pipeline.publish.side_effect = KeyboardInterrupt
    assert cli.main(["publish", str(directory / "recipe.json")]) == 130
    assert capsys.readouterr() == ("", "recipe publish: interrupted.\n")
    assert {file.name for file in directory.iterdir()} == {workdir.MARKER_NAME, "recipe.json", "cover.png"}
    assert not workdir.is_active(directory, config.work_root)  # the next retry or cleanup can take it


def test_sigterm_during_a_retry_keeps_the_directory(pipeline, config, capsys, retained):
    directory, _ = retained
    previous = signal.getsignal(signal.SIGTERM)

    def interrupt(*args, **kwargs):
        signal.raise_signal(signal.SIGTERM)
        pytest.fail("SIGTERM did not raise")

    pipeline.publish.side_effect = interrupt
    assert cli.main(["publish", str(directory / "recipe.json")]) == 128 + signal.SIGTERM
    assert signal.getsignal(signal.SIGTERM) == previous
    assert capsys.readouterr() == ("", "recipe publish: Interrupted by SIGTERM.\n")
    assert {file.name for file in directory.iterdir()} == {workdir.MARKER_NAME, "recipe.json", "cover.png"}


# Batch imports: one URL after another


BATCH_IDS = ["AbCdEfGhI_0", "BbCdEfGhI_1", "CbCdEfGhI_2"]
BATCH = [f"https://youtu.be/{video_id}" for video_id in BATCH_IDS]


def recipe_link(video_id):
    return f"http://mealie.test/g/home/r/{video_id}"


@pytest.fixture
def batch(pipeline):
    """The pipeline publishing each video at its own link."""
    pipeline.publish.side_effect = lambda validated, **_: recipe_link(validated.source.video_id)
    return pipeline


def in_turn(*effects):
    """A side effect that calls (or raises) the next of ``effects`` on each call."""
    remaining = iter(effects)

    def effect(*args, **kwargs):
        current = next(remaining)
        if isinstance(current, BaseException):
            raise current
        return current(*args, **kwargs)

    return effect


def test_batch_continues_after_a_failed_import_and_summarises(batch, config, capsys, tmp_path):
    result = batch.synthesize.return_value
    batch.synthesize.side_effect = [result, synthesis.SynthesisError("Cannot connect to Ollama."), result]
    urls = tmp_path / "urls.txt"
    urls.write_text("\n".join(BATCH[1:]) + "\n")
    assert cli.main(["import", BATCH[0], "--file", str(urls)]) == 1
    out, err = capsys.readouterr()
    assert out.splitlines() == [
        f"1/3 imported: {BATCH[0]} -> {recipe_link(BATCH_IDS[0])}",
        f"2/3 failed: {BATCH[1]} (Cannot connect to Ollama.)",
        f"3/3 imported: {BATCH[2]} -> {recipe_link(BATCH_IDS[2])}",
        "2 imported, 1 failed.",
    ]
    assert err.splitlines() == [
        f"Importing 1/3: {BATCH[0]}",
        REPORT,
        f"Imported 1/3: {recipe_link(BATCH_IDS[0])}",
        f"Importing 2/3: {BATCH[1]}",
        "recipe import: Cannot connect to Ollama.",
        REPORT,  # failed imports report too
        f"Importing 3/3: {BATCH[2]}",
        REPORT,
        f"Imported 3/3: {recipe_link(BATCH_IDS[2])}",
    ]
    # One import at a time: each runs from its work directory to its cleanup before the next starts.
    assert [entry.args[1] for entry in batch.work_dir.call_args_list] == BATCH_IDS
    assert [entry[0] for entry in batch.mock_calls if entry[0] in ("work_dir", "synthesize", "publish")] == [
        "work_dir", "synthesize", "publish", "work_dir", "synthesize", "work_dir", "synthesize", "publish",
    ]
    assert list(config.work_root.iterdir()) == []


def test_batch_keeps_a_failed_publication_for_retry_and_goes_on(batch, config, capsys):
    batch.publish.side_effect = in_turn(
        mealie.MealieError(f"Mealie is unavailable ({TOKEN})."), batch.publish.side_effect,
    )
    assert cli.main(["import", *BATCH[:2], "--keep-artifacts"]) == 1
    out, err = capsys.readouterr()
    assert out.splitlines() == [
        f"1/2 failed: {BATCH[0]} (Mealie is unavailable ([redacted]).)",
        f"2/2 imported: {BATCH[1]} -> {recipe_link(BATCH_IDS[1])}",
        "1 imported, 1 failed.",
    ]
    assert TOKEN not in err
    first, second = sorted(config.work_root.glob("import-*"), key=lambda path: BATCH_IDS[1] in path.name)
    assert BATCH_IDS[0] in first.name and BATCH_IDS[1] in second.name
    assert f"Retry publishing without inference: recipe publish {first / 'recipe.json'} --keep-artifacts" in err
    assert f"Kept import artifacts at {second}" in err  # --keep-artifacts applies to every import


def test_batch_without_failures_exits_zero(batch, config, capsys):
    assert cli.main(["import", *BATCH]) == 0
    out, _ = capsys.readouterr()
    assert out.splitlines() == [
        *(f"{number}/3 imported: {url} -> {recipe_link(video_id)}"
          for number, (url, video_id) in enumerate(zip(BATCH, BATCH_IDS, strict=True), start=1)),
        "3 imported.",
    ]
    assert batch.publish.call_count == 3
    assert list(config.work_root.iterdir()) == []


def test_single_url_prints_only_the_recipe_link(batch, capsys):
    assert cli.main(["import", BATCH[0]]) == 0
    assert capsys.readouterr() == (f"{recipe_link(BATCH_IDS[0])}\n", f"{REPORT}\n")


class Tty(io.StringIO):
    def isatty(self):
        return True


@pytest.mark.parametrize(("stream_type", "term"), [(io.StringIO, "xterm"), (Tty, "dumb")])
def test_plain_progress_lines(monkeypatch, stream_type, term):
    stream = stream_type()
    monkeypatch.setattr(sys, "stderr", stream)
    monkeypatch.setenv("TERM", term)
    monkeypatch.setattr(cli, "monotonic", lambda: 60)
    with REAL_PROGRESS() as progress:
        progress.stage(None, "Checking")
        progress.stage(1, "Reading")
        progress.note("waiting")
        progress.note("waiting")
        progress.message("Warning.")
        assert progress._thread is None
    progress.note("after close")
    assert stream.getvalue() == "Checking\n[1/5] Reading\n[1/5] Reading: waiting\nWarning.\n"


def test_live_progress_redraws_with_stage_time_and_ends_the_line(monkeypatch):
    stream = Tty()
    now = 100
    columns = 40
    monkeypatch.setattr(sys, "stderr", stream)
    monkeypatch.setenv("TERM", "xterm")
    monkeypatch.setattr(cli, "monotonic", lambda: now)
    monkeypatch.setattr(cli.shutil, "get_terminal_size", lambda: os.terminal_size((columns, 24)))
    with REAL_PROGRESS() as progress:
        progress.stage(None, "Checking")
        now += 63
        progress.note("waiting")
        assert "\rChecking  0:00\x1b[K" in stream.getvalue()
        assert stream.getvalue().endswith("\rChecking: waiting  1:03\x1b[K")
        assert "\n" not in stream.getvalue()
        progress.stage(1, "Reading")
        assert "\rChecking: waiting  1:03\x1b[K\n\r[1/5] Reading  0:00\x1b[K" in stream.getvalue()
        columns = 10
        progress.note("long note")
        assert stream.getvalue().endswith("\r[1/5] Rea\x1b[K")
        progress.message("Warning.")
        assert stream.getvalue().endswith("\r[1/5] Rea\x1b[K\nWarning.\n")
    before = stream.getvalue()
    progress.close()
    progress.stage(2, "after close")
    progress.note("after close")
    progress.message("after close")
    assert not progress._thread.is_alive()
    assert stream.getvalue() == before


def test_live_progress_refreshes_without_a_note_change(monkeypatch):
    refreshed = threading.Event()
    now = 100

    class RefreshableTty(Tty):
        def write(self, text):
            written = super().write(text)
            if text == "\r[2/5] Downloading  0:05\x1b[K":
                refreshed.set()
            return written

    monkeypatch.setattr(sys, "stderr", RefreshableTty())
    monkeypatch.setenv("TERM", "xterm")
    monkeypatch.setattr(cli, "monotonic", lambda: now)
    monkeypatch.setattr(cli.shutil, "get_terminal_size", lambda: os.terminal_size((80, 24)))
    with REAL_PROGRESS() as progress:
        progress.stage(2, "Downloading")
        now += 5
        assert refreshed.wait(5)


CHECK = "Checking Mealie for a recipe from this video"
RETRIEVE = [CHECK, "[1/5] Reading the video details from YouTube", "[2/5] Downloading the video (about 25 MiB)"]
TRANSCRIPT = "[3/5] Getting the transcript"
WHISPER = [
    TRANSCRIPT,
    f"{TRANSCRIPT}: reading YouTube's automatic captions",
    f"{TRANSCRIPT}: preparing the audio for Whisper",
    f"{TRANSCRIPT}: transcribing the audio with Whisper",
]
DRAFTING = "[4/5] Writing the recipe with Ollama: drafting the recipe"
ANALYSIS = [
    "[4/5] Writing the recipe with Ollama: extracting the frames",
    DRAFTING,
    "[4/5] Writing the recipe with Ollama: analysing the frames, batch 1 of 1",
]
PUBLISH = [
    "[5/5] Publishing to Mealie: preparing the cover and step pictures",
    "[5/5] Publishing to Mealie: uploading the recipe and the cover",
]


@pytest.fixture
def with_progress(pipeline, monkeypatch):
    monkeypatch.setattr(cli, "_Progress", REAL_PROGRESS)

    def transcribe(*args, progress, **kwargs):
        progress("transcribing the audio with Whisper")
        return pipeline.transcribe_audio.return_value

    def analyse(*args, progress, **kwargs):
        progress("drafting the recipe")
        progress("analysing the frames, batch 1 of 1")
        progress("drafting the recipe")
        return pipeline.synthesize.return_value

    pipeline.transcribe_audio.side_effect = transcribe
    pipeline.synthesize.side_effect = analyse
    return pipeline


@pytest.mark.parametrize("mode", ["whisper", "manual", "force", "duplicate", "failure"])
def test_plain_import_progress(with_progress, capsys, state_home, mode):
    stages = with_progress
    stages.fetch_metadata.return_value["title"] = "\x1b[31m private title"
    expected = [*RETRIEVE, *WHISPER, *ANALYSIS, DRAFTING, *PUBLISH]
    flags = []
    stdout = f"{RECIPE_URL}\n"
    if mode == "manual":
        stages.select_caption_track.return_value = transcript.CaptionTrack("en", "manual-subtitles", "en")
        expected = [*RETRIEVE, TRANSCRIPT, f"{TRANSCRIPT}: reading the manual subtitles", *ANALYSIS, DRAFTING, *PUBLISH]
    elif mode == "force":
        flags = ["--force"]
        expected = expected[1:]
    elif mode == "duplicate":
        stages.find_existing.return_value = [RECIPE_URL]
        expected = [CHECK, f"recipe import: already in Mealie: {RECIPE_URL} (--force imports it again)."]
    elif mode == "failure":
        def fail(*args, progress, **kwargs):
            progress("drafting the recipe")
            progress("analysing the frames, batch 1 of 1")
            raise synthesis.SynthesisError("Cannot connect to Ollama.")

        stages.synthesize.side_effect = fail
        expected = [*RETRIEVE, *WHISPER, *ANALYSIS, "recipe import: Cannot connect to Ollama."]
        stdout = ""
    assert cli.main(["import", INPUT_URL, *flags]) == (1 if mode == "failure" else 0)
    assert capsys.readouterr() == (stdout, "\n".join([*expected, REPORT, ""]))
    log = (state_home / "recipe" / "importer.log").read_text()
    assert all(line not in log for line in expected if line == CHECK or line.startswith("["))
    if mode == "force":
        stages.find_existing.assert_not_called()


@pytest.mark.parametrize(("path", "description", "lookup"), [
    (f"https://m.youtube.com/shorts/{VIDEO_ID}?feature=share", "Ingredients", True),
    (f"https://youtube.com/watch?v={VIDEO_ID}", " \n", True),
    (f"https://youtube.com/live/{VIDEO_ID}", None, True),
    (INPUT_URL, "Ingredients", False),
    (f"https://youtube.com/watch?v={VIDEO_ID}#/shorts/{VIDEO_ID}", "Ingredients", False),
])
def test_creator_comment_lookup_gating_and_progress(with_progress, monkeypatch, capsys, path, description, lookup):
    with_progress.fetch_metadata.return_value["description"] = description
    fetch = Mock(return_value=())
    monkeypatch.setattr(sources, "fetch_creator_comments", fetch)
    assert cli.main(["import", path]) == 0
    assert fetch.call_count == int(lookup)
    assert (f"{TRANSCRIPT}: reading the creator's comments" in capsys.readouterr().err) == lookup
    assert with_progress.download_video.call_args.args[0] == CANONICAL_URL


@pytest.mark.parametrize("stage", ["fetch_metadata", "download_video"])
def test_creator_comment_lookup_waits_for_required_retrieval(pipeline, monkeypatch, stage):
    fetch = Mock()
    monkeypatch.setattr(sources, "fetch_creator_comments", fetch)
    getattr(pipeline, stage).side_effect = sources.SourceError("Required video retrieval failed.")
    assert cli.main(["import", f"https://youtube.com/shorts/{VIDEO_ID}"]) == 1
    fetch.assert_not_called()
    pipeline.synthesize.assert_not_called()


@pytest.mark.parametrize("lookup_succeeds", [True, False])
def test_creator_comment_privacy_and_provenance_on_publish_retry(
    with_progress, config, monkeypatch, capsys, state_home, lookup_succeeds,
):
    viewer_text = "viewer-private-text"
    viewer_handle = "@viewer-private-handle"
    comment = "creator-private-excerpt"
    payload = json.dumps({"id": VIDEO_ID, "comments": [
        {"parent": "root", "author_is_uploader": False, "is_pinned": True, "text": viewer_text, "author": viewer_handle},
        {"parent": "root", "author_is_uploader": True, "is_pinned": True, "text": comment + "\n" + "あ" * 2000},
    ]}).encode()
    run = Mock()
    monkeypatch.setattr(sources.subprocess, "run", run)
    if lookup_succeeds:
        run.return_value = subprocess.CompletedProcess([], 0, stdout=payload, stderr=viewer_handle.encode())
        provenance = recipe.CreatorCommentProvenance(count=1, pinned=1, excerpted=True)
        with_progress.synthesize.return_value = replace(
            with_progress.synthesize.return_value,
            creator_comments=provenance, sent_evidence=(*SENT_EVIDENCE, comment),
        )
    else:
        run.side_effect = subprocess.CalledProcessError(1, "yt-dlp", output=payload, stderr=viewer_handle.encode())
        provenance = None

    publish = with_progress.publish.side_effect
    with_progress.publish.side_effect = mealie.MealieError("Mealie is unavailable.")
    assert cli.main(["import", f"https://youtube.com/shorts/{VIDEO_ID}", "--keep-artifacts"]) == 1
    (directory,) = config.work_root.glob("import-*")
    saved = directory / "recipe.json"
    assert with_progress.synthesize.call_args.kwargs["creator_comments"] == (
        (sources.CreatorComment(comment, True, True),) if lookup_succeeds else ()
    )
    assert recipe.Recipe.model_validate_json(saved.read_bytes()).provenance.creator_comments == provenance

    with_progress.publish.side_effect = publish
    assert cli.main(["publish", str(saved), "--keep-artifacts"]) == 0
    notes = str(mealie._notes(with_progress.publish.call_args.args[0]))
    assert ("Creator comments supplied: 1 (1 pinned; excerpted)" in notes) == lookup_succeeds
    run.assert_called_once()
    with_progress.synthesize.assert_called_once()
    output = capsys.readouterr()
    log = (state_home / "recipe" / "importer.log").read_text()
    artifacts = b"".join(path.read_bytes() for path in directory.rglob("*") if path.is_file()).decode(errors="replace")
    assert ("Creator comments unavailable" in log) != lookup_succeeds
    for private in (viewer_text, viewer_handle, comment):
        assert private not in output.out + output.err + notes + log + artifacts


@pytest.mark.parametrize(("cover", "steps", "uploads"), [
    (False, 0, "the recipe"),
    (False, 1, "the recipe and 1 step picture"),
    (True, 2, "the recipe, the cover and 2 step pictures"),
])
def test_publication_progress_counts_pictures(with_progress, capsys, cover, steps, uploads):
    stages = with_progress
    stages.select_step_frames.side_effect = lambda frames, *args, **kwargs: [
        (number, frames[0]) for number in range(1, steps + 1)
    ]
    if not cover:
        stages.write_cover.side_effect = None
    assert cli.main(["import", INPUT_URL]) == 0
    assert capsys.readouterr().err.splitlines()[-2] == f"[5/5] Publishing to Mealie: uploading {uploads}"


def test_plain_batch_has_existing_headers_and_unchanged_summary(with_progress, capsys):
    stages = with_progress
    stages.synthesize.side_effect = in_turn(
        stages.synthesize.side_effect, synthesis.SynthesisError("Cannot connect to Ollama."),
    )
    assert cli.main(["import", *BATCH[:2]]) == 1
    out, err = capsys.readouterr()
    assert out.splitlines() == [
        f"1/2 imported: {BATCH[0]} -> {RECIPE_URL}",
        f"2/2 failed: {BATCH[1]} (Cannot connect to Ollama.)",
        "1 imported, 1 failed.",
    ]
    assert err.splitlines() == [
        f"Importing 1/2: {BATCH[0]}",
        *RETRIEVE, *WHISPER, *ANALYSIS, DRAFTING, *PUBLISH, REPORT,
        f"Imported 1/2: {RECIPE_URL}",
        f"Importing 2/2: {BATCH[1]}",
        *RETRIEVE, *WHISPER, ANALYSIS[0], "recipe import: Cannot connect to Ollama.", REPORT,
    ]


@pytest.mark.parametrize(("status", "error"), [
    (0, None), (130, "interrupted."), (128 + signal.SIGTERM, "Interrupted by SIGTERM."),
])
def test_live_import_closes_progress_before_diagnostics(with_progress, monkeypatch, capsys, status, error):
    stream = Tty()
    monkeypatch.setattr(sys, "stderr", stream)
    monkeypatch.setenv("TERM", "xterm")
    monkeypatch.setattr(cli.shutil, "get_terminal_size", lambda: os.terminal_size((120, 24)))
    if status == 130:
        with_progress.synthesize.side_effect = KeyboardInterrupt
    elif status:
        with_progress.synthesize.side_effect = lambda *args, **kwargs: signal.raise_signal(signal.SIGTERM)
    assert cli.main(["import", INPUT_URL]) == status
    assert capsys.readouterr().out == ("" if status else f"{RECIPE_URL}\n")
    if status:
        assert re.search(
            rf"extracting the frames  0:\d\d\x1b\[K\nrecipe import: {re.escape(error)}\n", stream.getvalue(),
        )
        assert "[5/5]" not in stream.getvalue()
    else:
        assert re.search(r"uploading the recipe and the cover  0:\d\d\x1b\[K\nResources:", stream.getvalue())
    assert stream.getvalue().endswith(f"{REPORT}\n")
    assert not any(thread.name == "recipe-progress" for thread in threading.enumerate())


def test_sigterm_stops_the_batch_and_lists_what_was_not_started(batch, config, capsys):
    previous = signal.getsignal(signal.SIGTERM)

    def interrupt(*args, **kwargs):
        signal.raise_signal(signal.SIGTERM)
        pytest.fail("SIGTERM did not raise")

    batch.write_cover.side_effect = in_turn(batch.write_cover.side_effect, interrupt)
    assert cli.main(["import", *BATCH]) == 128 + signal.SIGTERM
    assert signal.getsignal(signal.SIGTERM) == previous
    out, err = capsys.readouterr()
    assert out.splitlines() == [
        f"1/3 imported: {BATCH[0]} -> {recipe_link(BATCH_IDS[0])}",
        f"2/3 failed: {BATCH[1]} (Interrupted by SIGTERM.)",
        f"3/3 not started: {BATCH[2]}",
        "1 imported, 1 failed, 1 not started.",
    ]
    assert "Importing 3/3" not in err
    assert batch.publish.call_count == 1
    (kept,) = config.work_root.glob("import-*")  # the interrupted import keeps its recipe.json for a retry
    assert BATCH_IDS[1] in kept.name


def test_ctrl_c_stops_the_batch(batch, config, capsys):
    batch.fetch_metadata.side_effect = KeyboardInterrupt
    assert cli.main(["import", *BATCH[:2]]) == 130
    out, err = capsys.readouterr()
    assert out.splitlines() == [
        f"1/2 failed: {BATCH[0]} (interrupted.)",
        f"2/2 not started: {BATCH[1]}",
        "1 failed, 1 not started.",
    ]
    assert "recipe import: interrupted." in err
    assert batch.fetch_metadata.call_count == 1
    assert list(config.work_root.iterdir()) == []


def test_sigterm_between_imports_stops_the_batch(batch, monkeypatch, capsys):
    imports = []

    def run(url, *, keep_artifacts, force):
        imports.append(url)
        if len(imports) == 2:
            signal.raise_signal(signal.SIGTERM)  # outside an import: the batch's own handler
        return cli._ImportResult(0, recipe_link(url[-11:]))

    monkeypatch.setattr(cli, "_import", run)
    assert cli.main(["import", *BATCH]) == 128 + signal.SIGTERM
    assert imports == BATCH[:2]
    assert capsys.readouterr().out.splitlines() == [
        f"1/3 imported: {BATCH[0]} -> {recipe_link(BATCH_IDS[0])}",
        f"2/3 not started: {BATCH[1]}",
        f"3/3 not started: {BATCH[2]}",
        "1 imported, 2 not started.",
    ]
