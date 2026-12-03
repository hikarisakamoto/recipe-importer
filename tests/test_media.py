"""Media tests on short videos generated with FFmpeg's lavfi sources (no committed media)."""

import errno
import json
import re
import struct
import subprocess
from unittest.mock import Mock

import pytest

from importer import media
from importer.cli import _tool_version
from importer.media import (
    MediaError,
    extract_audio,
    extract_frames,
    select_step_frames,
    similarity,
    write_cover,
    write_step_images,
)


def ffmpeg(*args):
    subprocess.run(["ffmpeg", "-nostdin", "-loglevel", "error", "-y", *map(str, args)], check=True)


def probe(path, entries):
    result = subprocess.run(
        ["ffprobe", "-v", "error", "-show_entries", entries, "-of", "json", str(path)],
        check=True, capture_output=True, text=True,
    )
    return json.loads(result.stdout)


def size(path):
    (stream,) = probe(path, "stream=width,height")["streams"]
    return stream["width"], stream["height"]


def brightness(path):
    result = subprocess.run(
        ["ffmpeg", "-nostdin", "-i", str(path), "-vf", "signalstats,metadata=print", "-f", "null", "-"],
        check=True, capture_output=True, text=True,
    )
    return float(re.search(r"lavfi\.signalstats\.YAVG=(\S+)", result.stderr)[1])


def h264(source, dest, *extra):
    ffmpeg("-f", "lavfi", "-i", source, *extra, "-c:v", "libx264", "-preset", "ultrafast", "-pix_fmt", "yuv420p", dest)
    return dest


@pytest.fixture(scope="module")
def videos(tmp_path_factory):
    root = tmp_path_factory.mktemp("videos")
    return {
        # Brightness = 6 × time in seconds, so a frame's content tells its real timestamp.
        "ramp": h264("color=c=black:s=96x54:r=25:d=40,format=gray,geq=lum='T*6'", root / "ramp.mp4"),
        "landscape": h264("testsrc=size=854x480:rate=30:duration=2", root / "landscape.mp4"),
        "portrait": h264("testsrc=size=480x854:rate=30:duration=2", root / "portrait.mp4"),
        "small": h264("testsrc=size=320x180:rate=30:duration=2", root / "small.mp4"),
        "with_audio": h264(
            "testsrc=size=320x180:rate=30:duration=3", root / "with_audio.mp4",
            "-f", "lavfi", "-i", "sine=frequency=440:sample_rate=48000:duration=3", "-ac", "2", "-c:a", "aac",
        ),
    }


# --- frame sampling ---------------------------------------------------------------------------------------------


@pytest.mark.parametrize(("duration", "interval"), [
    (None, 10), (0, 10), (-1, 10), (float("nan"), 10), (float("inf"), 10),
    (0.25, 2), (24, 2), (32, 2), (48, 3), (60, 3.75), (60.001, 10), (90, 10), (600, 10),
])
def test_frame_interval_for_video_duration(duration, interval):
    assert media.frame_interval(duration) == interval


@pytest.mark.parametrize(("cap", "expected"), [
    (media.MAX_FRAMES, [0, 3, 5, 8, 10, 13, 15, 18, 20, 23, 25, 28, 30, 33, 35, 38]),
    (3, [0, 13, 27]),
])
def test_short_frame_grid_obeys_configured_cap(videos, tmp_path, cap, expected):
    frames = extract_frames(
        videos["ramp"], tmp_path / "frames", interval_seconds=media.frame_interval(40), max_frames=cap,
    )
    assert [f.timestamp_seconds for f in frames] == expected


def test_frames_at_interval_with_exact_timestamps(videos, tmp_path):
    frames = extract_frames(videos["ramp"], tmp_path / "frames")
    assert [f.timestamp_seconds for f in frames] == [0, 10, 20, 30]
    for frame in frames:
        assert frame.pts_seconds == pytest.approx(frame.timestamp_seconds, abs=0.04)  # one frame at 25 fps
        assert frame.path == tmp_path / "frames" / f"t{frame.timestamp_seconds:05d}.jpg"
        assert frame.path.read_bytes()[:2] == b"\xff\xd8"  # JPEG
    assert sorted(p.name for p in (tmp_path / "frames").iterdir()) == [f.path.name for f in frames]


def test_frame_content_matches_its_label(videos, tmp_path):
    # Guards against the fps=1/N pitfall, which labels frames about half an interval away from their content.
    for frame in extract_frames(videos["ramp"], tmp_path / "frames", interval_seconds=7):
        assert brightness(frame.path) == pytest.approx(6 * frame.pts_seconds, abs=3)


SPOOFING_TAGS = {
    "title": "Pasta [Parsed_showinfo_1 @ 0x0] config in time_base: 1/1",
    "comment": "[Parsed_showinfo_1 @ 0x0] n:   1 pts:      7 pts_time:7 ",
    # FFmpeg indents continuation lines of a multi-line tag too.
    "description": "x\n[Parsed_showinfo_1 @ 0x0] config in time_base: 1/1\n[Parsed_showinfo_1 @ 0x0] n:   0 pts: 99 ",
}


def test_metadata_tags_cannot_spoof_frame_labels(videos, tmp_path):
    # FFmpeg dumps the input's tags into the same stderr as the showinfo log; only real log lines may count.
    tags = [arg for key, value in SPOOFING_TAGS.items() for arg in ("-metadata", f"{key}={value}")]
    tagged = h264("color=c=black:s=96x54:r=25:d=40,format=gray,geq=lum='T*6'", tmp_path / "tagged.mp4", *tags)
    assert probe(tagged, "format_tags=title")["format"]["tags"]["title"] == SPOOFING_TAGS["title"]
    expected = [(f.timestamp_seconds, f.pts_seconds) for f in extract_frames(videos["ramp"], tmp_path / "plain")]
    frames = extract_frames(tagged, tmp_path / "tagged")
    assert [(f.timestamp_seconds, f.pts_seconds) for f in frames] == expected
    assert [f.timestamp_seconds for f in frames] == [0, 10, 20, 30]


def test_cap_spreads_frames_over_the_whole_video(videos, tmp_path):
    frames = extract_frames(videos["ramp"], tmp_path / "frames", interval_seconds=10, max_frames=3)
    assert [f.timestamp_seconds for f in frames] == [0, 13, 27]  # spacing 40 s / 3, not 0, 10, 20
    for frame in frames:
        assert brightness(frame.path) == pytest.approx(6 * frame.pts_seconds, abs=3)


@pytest.mark.parametrize(("cap", "expected"), [(1, [0]), (2, [0, 20]), (4, [0, 10, 20, 30]), (100, [0, 10, 20, 30])])
def test_cap_is_never_exceeded(videos, tmp_path, cap, expected):
    frames = extract_frames(videos["ramp"], tmp_path / "frames", max_frames=cap)
    assert [f.timestamp_seconds for f in frames] == expected


def test_video_shorter_than_interval_gives_first_frame(videos, tmp_path):
    frames = extract_frames(videos["small"], tmp_path / "frames", interval_seconds=media.frame_interval(2))
    assert [(f.timestamp_seconds, f.pts_seconds) for f in frames] == [(0, 0.0)]


@pytest.mark.parametrize(
    ("video", "edge", "expected"),
    [
        ("landscape", media.SCENE_EDGE, (768, 432)),
        ("portrait", media.SCENE_EDGE, (432, 768)),
        ("landscape", media.READ_EDGE, (854, 480)),  # never upscaled by default
        ("small", media.SCENE_EDGE, (320, 180)),
        ("landscape", 640, (640, 360)),
    ],
)
def test_frames_scaled_to_longest_edge(videos, tmp_path, video, edge, expected):
    (frame,) = extract_frames(videos[video], tmp_path / "frames", longest_edge=edge)
    assert size(frame.path) == expected


@pytest.mark.parametrize(("video", "expected"), [("landscape", (1280, 720)), ("portrait", (720, 1280))])
def test_upscale_only_when_asked(videos, tmp_path, video, expected):
    (frame,) = extract_frames(videos[video], tmp_path / "frames", longest_edge=media.READ_EDGE, allow_upscale=True)
    assert size(frame.path) == expected


def test_both_sizes_share_timestamps(videos, tmp_path):
    scene = extract_frames(videos["ramp"], tmp_path / "scene", longest_edge=media.SCENE_EDGE)
    read = extract_frames(videos["ramp"], tmp_path / "read", longest_edge=media.READ_EDGE, allow_upscale=True)
    assert [f.pts_seconds for f in scene] == [f.pts_seconds for f in read]


def test_frame_dir_must_be_empty(videos, tmp_path):
    out = tmp_path / "frames"
    out.mkdir()
    (out / "old.jpg").write_bytes(b"x")
    with pytest.raises(MediaError, match="not empty"):
        extract_frames(videos["small"], out)
    assert [p.name for p in out.iterdir()] == ["old.jpg"]


@pytest.mark.parametrize(
    "kwargs",
    [{"interval_seconds": 0.5}, {"interval_seconds": float("nan")}, {"max_frames": 0}, {"max_frames": True},
     {"longest_edge": 8}, {"longest_edge": 768.0}],
)
def test_invalid_settings_are_rejected(videos, tmp_path, kwargs):
    with pytest.raises(MediaError):
        extract_frames(videos["small"], tmp_path / "frames", **kwargs)


# --- audio ------------------------------------------------------------------------------------------------------


def test_extract_audio_is_16khz_mono_pcm_wav(videos, tmp_path):
    dest = extract_audio(videos["with_audio"], tmp_path / "audio.wav")
    assert dest == tmp_path / "audio.wav"
    info = probe(dest, "stream=codec_name,sample_rate,channels:format=format_name,duration")
    (stream,) = info["streams"]
    assert (stream["codec_name"], stream["sample_rate"], stream["channels"]) == ("pcm_s16le", "16000", 1)
    assert info["format"]["format_name"] == "wav"
    assert float(info["format"]["duration"]) == pytest.approx(3, abs=0.1)
    assert list(tmp_path.iterdir()) == [dest]  # no partial file left


def test_extract_audio_replaces_existing_file(videos, tmp_path):
    dest = tmp_path / "audio.wav"
    dest.write_bytes(b"stale")
    extract_audio(videos["with_audio"], dest)
    assert dest.read_bytes()[:4] == b"RIFF"


def test_extract_audio_without_audio_track(videos, tmp_path):
    with pytest.raises(MediaError, match="no audio track"):
        extract_audio(videos["small"], tmp_path / "audio.wav")
    assert not any(tmp_path.iterdir())


# --- errors -----------------------------------------------------------------------------------------------------


def test_missing_video(tmp_path):
    with pytest.raises(MediaError, match="not found"):
        extract_frames(tmp_path / "missing.mp4", tmp_path / "frames")


def test_not_a_video_gives_a_short_actionable_error(tmp_path):
    video = tmp_path / "broken.mp4"
    video.write_bytes(b"not a video" * 10_000)
    with pytest.raises(MediaError) as exc:
        extract_frames(video, tmp_path / "frames")
    message = str(exc.value)
    assert "ffprobe" in message and "complete video" in message
    assert len(message) < 400 and "\n" not in message


@pytest.mark.parametrize("operation", ["frames", "audio", "cover", "probe"])
def test_video_input_forces_mp4(videos, tmp_path, monkeypatch, operation):
    video = videos["with_audio"]
    run = Mock(wraps=media._run)
    monkeypatch.setattr(media, "_run", run)

    process_video(operation, video, tmp_path)

    assert run.call_count == (2 if operation in ("frames", "audio") else 1)
    for call in run.call_args_list:
        args = call.args[0]
        index = args.index(f"file:{video}")
        assert args[index - 3:index] == ["-f", "mp4", "-i"]


@pytest.mark.parametrize("operation", ["frames", "audio", "cover", "probe"])
def test_video_input_rejects_another_container_named_mp4(videos, tmp_path, monkeypatch, operation):
    video = tmp_path / "not-mp4.mp4"
    ffmpeg("-i", videos["with_audio"], "-c", "copy", "-f", "matroska", video)
    skip_probe(monkeypatch, operation)

    with pytest.raises(MediaError, match="complete video"):
        process_video(operation, video, tmp_path)
    assert [p for p in tmp_path.rglob("*") if p.is_file()] == [video]


# A DASH manifest saved as the downloaded video, whose BaseURL names a local file outside the work directory. FFmpeg
# detects DASH only with a profiles attribute and a typed adaptation set; without them the regression test below
# would pass on the unfixed code, so test_dash_fixture_is_followed_by_autodetection checks the fixture itself.
DASH_MANIFEST = """<?xml version="1.0"?>
<MPD xmlns="urn:mpeg:dash:schema:mpd:2011" profiles="urn:mpeg:dash:profile:isoff-on-demand:2011" type="static"
     mediaPresentationDuration="PT3S" minBufferTime="PT1S">
  <Period>
    <AdaptationSet mimeType="video/mp4">
      <Representation id="v" bandwidth="1000"><BaseURL>{url}</BaseURL></Representation>
    </AdaptationSet>
    <AdaptationSet mimeType="audio/mp4">
      <Representation id="a" bandwidth="1000"><BaseURL>{url}</BaseURL></Representation>
    </AdaptationSet>
  </Period>
</MPD>
"""


@pytest.fixture
def dash_named_mp4(videos, tmp_path):
    outside = tmp_path / "outside.mp4"
    outside.write_bytes(videos["with_audio"].read_bytes())
    work = tmp_path / "work"
    work.mkdir()
    video = work / "-TestVid_01.mp4"
    video.write_text(DASH_MANIFEST.format(url=f"file://{outside}"))
    return video


def test_dash_fixture_is_followed_by_autodetection(dash_named_mp4):
    streams = probe(dash_named_mp4, "stream=codec_type,width")["streams"]
    assert {(s["codec_type"], s.get("width")) for s in streams} == {("video", 320), ("audio", None)}  # outside.mp4


@pytest.mark.parametrize("operation", ["frames", "audio", "cover", "probe"])
def test_dash_manifest_named_mp4_is_not_followed(dash_named_mp4, monkeypatch, operation):
    # recipe-cs7.40: with autodetection, every one of these read the outside file and wrote its frames, audio or cover.
    work = dash_named_mp4.parent
    skip_probe(monkeypatch, operation)

    with pytest.raises(MediaError, match="complete video"):
        process_video(operation, dash_named_mp4, work)
    assert [p for p in work.rglob("*") if p.is_file()] == [dash_named_mp4]


def skip_probe(monkeypatch, operation):
    # Frames and audio probe the video first; skipping that makes their own FFmpeg call meet the file.
    if operation in ("frames", "audio"):
        monkeypatch.setattr(media, "_video_duration", lambda video: 3.0)
        monkeypatch.setattr(media, "_probe", lambda video: {"streams": [{"codec_type": "audio"}]})


def process_video(operation, video, out_dir):
    if operation == "frames":
        return extract_frames(video, out_dir / "frames")
    if operation == "audio":
        return extract_audio(video, out_dir / "audio.wav")
    if operation == "cover":
        return write_cover(
            out_dir / "cover.png", video=video, frames=[media.Frame(video, 0, 0.0)], cover_timestamp=0,
            thumbnail=None,
        )
    return media._probe(video)


def test_failure_after_ffmpeg_ran_leaves_no_frames(videos, tmp_path, monkeypatch):
    monkeypatch.setattr(media, "_SHOWINFO_FRAME", re.compile("never matches"))
    with pytest.raises(MediaError, match="did not match"):
        extract_frames(videos["ramp"], tmp_path / "frames")
    assert list((tmp_path / "frames").iterdir()) == []


def test_ffmpeg_not_installed(videos, tmp_path, monkeypatch):
    monkeypatch.setenv("PATH", str(tmp_path))
    with pytest.raises(MediaError, match="ffprobe was not found"):
        extract_frames(videos["small"], tmp_path / "frames")


@pytest.mark.parametrize("failure, message", [
    (subprocess.TimeoutExpired(["ffmpeg"], media.TIMEOUT_SECONDS),
     rf"ffmpeg timed out after {media.TIMEOUT_SECONDS} s\."),
    (PermissionError(errno.EACCES, "Permission denied"), r"ffmpeg could not run \(Permission denied\)\."),
])
def test_ffmpeg_that_hangs_or_cannot_run_leaves_no_frames(videos, tmp_path, monkeypatch, failure, message):
    real_run = subprocess.run

    def run(args, **kwargs):
        if args[0] == "ffmpeg":
            raise failure
        return real_run(args, **kwargs)  # ffprobe still answers

    monkeypatch.setattr(media.subprocess, "run", run)
    with pytest.raises(MediaError, match=rf"^Cannot extract frames from .*: {message}$"):
        extract_frames(videos["small"], tmp_path / "frames")
    assert list((tmp_path / "frames").iterdir()) == []



# --- cover --------------------------------------------------------------------------------------------------------

# Little-endian TIFF with Orientation 6 (rotate 90° clockwise) and an ImageDescription at offset 38.
EXIF_COMMENT = b"private cover comment\0"
EXIF_ORIENTATION_6 = (
    b"II*\x00" + struct.pack("<IH", 8, 2) + struct.pack("<HHII", 0x0112, 3, 1, 6)
    + struct.pack("<HHII", 0x010E, 2, len(EXIF_COMMENT), 38) + struct.pack("<I", 0) + EXIF_COMMENT
)


def jpeg_segment(marker, payload):
    return b"\xff" + marker + struct.pack(">H", len(payload) + 2) + payload


def webp_chunk(kind, payload):
    return kind + struct.pack("<I", len(payload)) + payload + bytes(len(payload) % 2)


def png_chunks(path):
    data = path.read_bytes()
    assert data[:8] == b"\x89PNG\r\n\x1a\n"
    chunks, offset = [], 8
    while offset < len(data):
        length, kind = struct.unpack(">I4s", data[offset:offset + 8])
        chunks.append(kind.decode())
        offset += 12 + length
    return chunks


def gray_mean(path):
    raw = subprocess.run(
        ["ffmpeg", "-nostdin", "-loglevel", "error", "-i", str(path), "-vf", "format=gray", "-f", "rawvideo", "-"],
        check=True, capture_output=True,
    ).stdout
    return sum(raw) / len(raw)


@pytest.fixture(scope="module")
def cover_media(tmp_path_factory, videos):
    root = tmp_path_factory.mktemp("cover")
    plain = root / "plain.jpg"
    ffmpeg("-f", "lavfi", "-i", "testsrc=size=480x360", "-frames:v", "1", plain)
    data = plain.read_bytes()
    exif = root / "exif.jpg"  # EXIF (orientation 6) and a comment, as a camera or editor would leave them
    exif.write_bytes(
        data[:2] + jpeg_segment(b"\xe1", b"Exif\0\0" + EXIF_ORIENTATION_6)
        + jpeg_segment(b"\xfe", EXIF_COMMENT) + data[2:]
    )
    exif_webp = root / "exif.webp"
    ffmpeg("-f", "lavfi", "-i", "testsrc=size=480x360", "-frames:v", "1", "-c:v", "libwebp", exif_webp)
    # The extended WebP header declares EXIF and stores the canvas dimensions minus one.
    vp8x = b"\x08\0\0\0" + (479).to_bytes(3, "little") + (359).to_bytes(3, "little")
    body = b"WEBP" + webp_chunk(b"VP8X", vp8x) + exif_webp.read_bytes()[12:] + webp_chunk(b"EXIF", EXIF_ORIENTATION_6)
    exif_webp.write_bytes(b"RIFF" + struct.pack("<I", len(body)) + body)
    thumbnail = root / "thumbnail.webp"
    ffmpeg("-f", "lavfi", "-i", "testsrc=size=1920x1080", "-frames:v", "1", "-c:v", "libwebp", thumbnail)
    png = root / "thumbnail.png"
    ffmpeg("-f", "lavfi", "-i", "testsrc=size=640x360", "-frames:v", "1", png)
    return {
        **videos,
        "hd": h264("testsrc=size=1920x1080:rate=30:duration=1", root / "hd.mp4"),
        "portrait_hd": h264("testsrc=size=1080x1920:rate=30:duration=1", root / "portrait_hd.mp4"),
        # Lossless, 29.97 fps, every frame 37 grey levels from the previous one: an off-by-one frame is obvious.
        "flicker": h264(
            "color=c=black:s=64x36:r=30000/1001:d=12,format=gray,geq=lum='mod(N*37,256)'", root / "flicker.mp4",
            "-qp", "0",
        ),
        "exif.jpg": exif,
        "exif.webp": exif_webp,
        "thumbnail.webp": thumbnail,
        "thumbnail.png": png,
    }


def cover(media_files, tmp_path, video, *, timestamp=0, thumbnail=None, frames=None):
    if frames is None:
        frames = extract_frames(media_files[video], tmp_path / "frames")
    return write_cover(
        tmp_path / "cover.png", video=media_files[video], frames=frames, cover_timestamp=timestamp,
        thumbnail=thumbnail,
    )


@pytest.mark.parametrize(("picture_size", "landscape"), [
    ("480x360", True), ("360x480", False), ("360x360", False),
])
def test_thumbnail_orientation(tmp_path, picture_size, landscape):
    thumbnail = tmp_path / "thumb.png"
    ffmpeg("-f", "lavfi", "-i", f"testsrc=size={picture_size}", "-frames:v", "1", thumbnail)
    assert media.is_landscape_thumbnail(thumbnail) is landscape


def test_thumbnail_orientation_applies_exif(cover_media):
    assert not media.is_landscape_thumbnail(cover_media["exif.jpg"])


def test_cover_is_exactly_the_chosen_frame(cover_media, tmp_path):
    frames = extract_frames(cover_media["flicker"], tmp_path / "frames", interval_seconds=3)
    assert [f.timestamp_seconds for f in frames] == [0, 3, 6, 9]
    assert frames[2].pts_seconds == pytest.approx(6.006, abs=0.001)  # not a whole second at 29.97 fps
    for frame in frames[1:]:
        path = write_cover(
            tmp_path / f"cover-{frame.timestamp_seconds}.png", video=cover_media["flicker"], frames=frames,
            cover_timestamp=frame.timestamp_seconds, thumbnail=None,
        )
        assert gray_mean(path) == pytest.approx(gray_mean(frame.path), abs=2)  # neighbours differ by about 30


@pytest.mark.parametrize(
    ("video", "expected"),
    [
        ("hd", (1280, 720)),
        ("portrait_hd", (720, 1280)),
        ("landscape", (854, 480)),  # the 480p download keeps its size: never upscaled
        ("portrait", (480, 854)),
        ("small", (320, 180)),
    ],
)
def test_cover_size_and_aspect_ratio(cover_media, tmp_path, video, expected):
    path = cover(cover_media, tmp_path, video)
    assert path == tmp_path / "cover.png"
    assert size(path) == expected
    source_w, source_h = size_of_video(cover_media[video])
    assert expected[0] / expected[1] == pytest.approx(source_w / source_h, rel=0.01)


def size_of_video(path):
    stream = next(s for s in probe(path, "stream=width,height,codec_type")["streams"] if s["codec_type"] == "video")
    return stream["width"], stream["height"]


def test_cover_metadata_is_stripped(cover_media, tmp_path):
    allowed = {"IHDR", "IDAT", "IEND", "cHRM", "cICP", "gAMA", "sRGB", "pHYs"}
    frame_cover = cover(cover_media, tmp_path, "landscape")
    assert set(png_chunks(frame_cover)) <= allowed
    for source in ("exif.jpg", "exif.webp"):
        thumb_cover = write_cover(
            tmp_path / f"{source}.png", video=cover_media["small"], frames=[], cover_timestamp=None,
            thumbnail=cover_media[source],
        )
        assert set(png_chunks(thumb_cover)) <= allowed  # no eXIf, tEXt, zTXt, iTXt or tIME
        assert EXIF_COMMENT not in thumb_cover.read_bytes()


@pytest.mark.parametrize("source", ["exif.jpg", "exif.webp"])
def test_cover_applies_exif_orientation(cover_media, tmp_path, source):
    if source == "exif.webp":
        version = _tool_version("ffmpeg", "-version")
        # Release builds include both forms, e.g. 8.0.1-3ubuntu2 and n9.0.2.
        major = re.match(r"ffmpeg version n?(\d+)(?=[.\s-]|$)", version or "")
        if major and int(major[1]) < 9:
            pytest.skip("FFmpeg < 9 does not apply EXIF orientation to WebP")

    thumb_cover = write_cover(
        tmp_path / "cover.png", video=cover_media["small"], frames=[], cover_timestamp=None,
        thumbnail=cover_media[source],
    )
    assert size(thumb_cover) == (360, 480)  # orientation applied once, to the pixels


def test_thumbnail_when_the_model_chose_no_cover(cover_media, tmp_path):
    path = cover(cover_media, tmp_path, "small", timestamp=None, thumbnail=cover_media["thumbnail.webp"])
    assert size(path) == (1280, 720)  # the 1920x1080 thumbnail scaled down, not the 320x180 video


def test_thumbnail_when_the_cover_was_not_a_sent_frame(cover_media, tmp_path):
    path = cover(cover_media, tmp_path, "small", timestamp=99, thumbnail=cover_media["thumbnail.webp"])
    assert size(path) == (1280, 720)


def test_no_cover_without_choice_or_thumbnail(cover_media, tmp_path):
    assert cover(cover_media, tmp_path, "small", timestamp=None) is None
    assert not (tmp_path / "cover.png").exists()


def test_cover_replaces_an_existing_file(cover_media, tmp_path):
    (tmp_path / "cover.png").write_bytes(b"old")
    path = cover(cover_media, tmp_path, "small")
    assert path.read_bytes()[:8] == b"\x89PNG\r\n\x1a\n"


def test_cover_must_be_png(cover_media, tmp_path):
    with pytest.raises(MediaError, match="PNG"):
        write_cover(
            tmp_path / "cover.jpg", video=cover_media["small"], frames=[], cover_timestamp=None,
            thumbnail=cover_media["thumbnail.webp"],
        )


@pytest.mark.parametrize(("source", "demuxer", "expected"), [
    ("exif.jpg", "jpeg_pipe", (360, 480)),  # EXIF orientation still applied
    ("thumbnail.png", "png_pipe", (640, 360)),
    ("thumbnail.webp", "webp_pipe", (1280, 720)),
])
def test_thumbnail_demuxer_is_forced_from_the_content(cover_media, tmp_path, monkeypatch, source, demuxer, expected):
    thumbnail = tmp_path / "thumbnail.m3u8"  # the name never selects the demuxer
    thumbnail.write_bytes(cover_media[source].read_bytes())
    run = Mock(wraps=media._run)
    monkeypatch.setattr(media, "_run", run)
    path = write_cover(
        tmp_path / "cover.png", video=cover_media["small"], frames=[], cover_timestamp=None, thumbnail=thumbnail,
    )
    args = run.call_args.args[0]
    assert args[args.index("-i") - 2:args.index("-i") + 2] == ["-f", demuxer, "-i", f"file:{thumbnail.resolve()}"]
    assert size(path) == expected


@pytest.mark.parametrize(("name", "content"), [
    ("thumbnail.m3u8", "#EXTM3U\n#EXT-X-TARGETDURATION:1\n#EXTINF:1,\n/nonexistent/outside.mp4\n#EXT-X-ENDLIST\n"),
    ("thumbnail.jpg", "#EXTM3U\n#EXT-X-TARGETDURATION:1\n#EXTINF:1,\n/nonexistent/outside.mp4\n#EXT-X-ENDLIST\n"),
    ("thumbnail.mpd", '<?xml version="1.0"?>\n<MPD xmlns="urn:mpeg:dash:schema:mpd:2011"></MPD>\n'),
    ("thumbnail.webp", "ffconcat version 1.0\nfile outside.mp4\n"),
], ids=["hls", "hls-named-jpg", "dash", "ffconcat-named-webp"])
def test_playlist_thumbnail_is_not_followed(tmp_path, monkeypatch, name, content):
    thumbnail = tmp_path / name
    thumbnail.write_text(content)
    run = Mock(side_effect=AssertionError("FFmpeg must not see the playlist"))
    monkeypatch.setattr(media, "_run", run)
    with pytest.raises(MediaError, match="not a JPEG, PNG or WebP image"):
        write_cover(
            tmp_path / "cover.png", video=tmp_path / "v.mp4", frames=[], cover_timestamp=None, thumbnail=thumbnail,
        )
    run.assert_not_called()
    assert sorted(p.name for p in tmp_path.iterdir()) == [name]


def test_broken_thumbnail_leaves_no_file(tmp_path):
    thumbnail = tmp_path / "thumbnail.webp"
    thumbnail.write_bytes(b"RIFF\x00\x00\x00\x00WEBP" + b"not an image" * 100)  # a WebP signature, so FFmpeg runs
    with pytest.raises(MediaError, match="thumbnail"):
        write_cover(
            tmp_path / "cover.png", video=tmp_path / "v.mp4", frames=[], cover_timestamp=None, thumbnail=thumbnail,
        )
    assert sorted(p.name for p in tmp_path.iterdir()) == ["thumbnail.webp"]


# Step pictures (PROJECT.md §10)


def test_similarity_tells_the_same_shot_from_another(tmp_path):
    shot = tmp_path / "shot.jpg"
    ffmpeg("-f", "lavfi", "-i", "testsrc=size=640x360", "-frames:v", "1", shot)
    moved = tmp_path / "moved.jpg"  # the same shot with a hand in it
    ffmpeg("-i", shot, "-vf", "drawbox=x=40:y=40:w=60:h=40:color=white:t=fill", moved)
    other = tmp_path / "other.png"
    ffmpeg("-f", "lavfi", "-i", "mandelbrot=size=640x360", "-frames:v", "1", other)
    assert similarity(shot, shot) == pytest.approx(1.0)
    assert similarity(shot, moved) >= media.NEAR_DUPLICATE_SSIM
    assert similarity(shot, other) < media.NEAR_DUPLICATE_SSIM


def picture_frames(tmp_path, times):
    return [media.Frame(tmp_path / f"t{t}.jpg", t, float(t)) for t in times]


@pytest.mark.parametrize(("stderr", "expected"), [
    ("[ssim] SSIM Y:-0.016503 All:-0.016503 (-0.071087)", -0.016503),
    ("[ssim] SSIM Y:0.000000 All:0.000000 (0.000000)", 0.0),
    ("[ssim] SSIM Y:0.750000 All:0.750000 (6.020600)", 0.75),
    ("[ssim] SSIM Y:0.750000", None),
])
def test_similarity_parses_ffmpeg_score(tmp_path, monkeypatch, stderr, expected):
    cover, step = picture_frames(tmp_path, (48, 38))
    for frame in (cover, step):
        frame.path.write_bytes(b"\xff\xd8\xff")  # JPEG signature; FFmpeg is mocked.
    monkeypatch.setattr(media, "_run", Mock(return_value=Mock(stderr=stderr)))
    if expected is None:
        with pytest.raises(MediaError, match="FFmpeg reported no SSIM"):
            similarity(step.path, cover.path)
    else:
        assert similarity(step.path, cover.path) == expected
        chosen = select_step_frames([cover, step], [38], cover_timestamp=48, limit=1)
        assert chosen == ([(1, step)] if expected <= 0 else [])


@pytest.mark.parametrize(("steps", "cover", "same_shots", "limit", "expected"), [
    # Every step's own frame; times that were not sent, or no frame at all, give no picture.
    ([10, None, 30, 99], None, [], 10, [(1, 10), (3, 30)]),
    # A frame already used by the cover or an earlier step is not shown again.
    ([10, 20, 10, 40], 40, [], 10, [(1, 10), (2, 20)]),
    # Nearly the same as the previous picture or the cover: left out (a cover from the thumbnail compares nothing).
    ([10, 20, 30, 40, 50], 60, [{20, 10}, {40, 60}], 10, [(1, 10), (3, 30), (5, 50)]),
    ([10, 20], None, [{20, 10}], 10, [(1, 10)]),
    # Compared with the previous chosen picture, not with a left-out one.
    ([10, 20, 30], None, [{20, 10}, {30, 20}], 10, [(1, 10), (3, 30)]),
    # Over the limit: one from each of `limit` equal runs.
    ([10, 20, 30, 40, 50, 60, 70], None, [], 3, [(2, 20), (4, 40), (6, 60)]),
    ([10, 20, 30, 40], None, [], 1, [(3, 30)]),
    ([10, 20, 30], None, [], 0, []),
])
def test_step_pictures_skip_repeats_and_spread_over_the_limit(tmp_path, monkeypatch, steps, cover, same_shots,
                                                                 limit, expected):
    frames = picture_frames(tmp_path, range(0, 80, 10))
    compared = []

    def fake_similarity(first, second):
        pair = {int(first.stem[1:]), int(second.stem[1:])}
        compared.append(pair)
        return 0.9 if pair in same_shots else 0.1

    monkeypatch.setattr(media, "similarity", fake_similarity)
    chosen = select_step_frames(frames, steps, cover_timestamp=cover, limit=limit)
    assert [(number, frame.timestamp_seconds) for number, frame in chosen] == expected
    assert all(frame in frames for _, frame in chosen)
    if limit == 0:
        assert compared == []


@pytest.mark.parametrize(("video", "expected"), [
    ("landscape", (854, 480)),  # the 480p download keeps its size: never upscaled
    ("portrait", (480, 854)),
    ("hd", (960, 540)),
    ("portrait_hd", (540, 960)),
])
def test_step_pictures_are_small_webp_without_metadata(cover_media, tmp_path, video, expected):
    frames = extract_frames(cover_media[video], tmp_path / "frames")
    written = write_step_images(tmp_path / "steps", video=cover_media[video], chosen=[(2, frames[0])])
    assert written == {2: tmp_path / "steps" / "step-2.webp"}
    data = written[2].read_bytes()
    assert data[:4] == b"RIFF" and data[8:16] == b"WEBPVP8 "  # a plain lossy WebP: no EXIF or XMP chunks
    assert size(written[2]) == expected
    assert len(data) < 100_000
    assert sorted(path.name for path in (tmp_path / "steps").iterdir()) == ["step-2.webp"]


def test_step_picture_is_exactly_the_chosen_frame(cover_media, tmp_path):
    frames = extract_frames(cover_media["flicker"], tmp_path / "frames", interval_seconds=3)
    written = write_step_images(
        tmp_path / "steps", video=cover_media["flicker"], chosen=[(1, frames[1]), (4, frames[3])],
    )
    assert sorted(written) == [1, 4]
    for number, frame in ((1, frames[1]), (4, frames[3])):
        assert gray_mean(written[number]) == pytest.approx(gray_mean(frame.path), abs=2)


def test_no_step_pictures_writes_nothing(tmp_path):
    assert write_step_images(tmp_path / "steps", video=tmp_path / "missing.mp4", chosen=[]) == {}
    assert not (tmp_path / "steps").exists()
