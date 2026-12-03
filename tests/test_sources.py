import contextlib
import functools
import http.server
import json
import shutil
import subprocess
import threading
from pathlib import Path
from unittest.mock import Mock

import pytest

from importer import sources
from importer.prompt_budget import estimated_tokens

ID = "-TestVid_01"
URL = f"https://www.youtube.com/watch?v={ID}"
BASE = ["yt-dlp", "--ignore-config", "--js-runtimes", "node"]
FORMAT = "bv*[height<=480][vcodec^=avc1][protocol=https]+ba[ext=m4a][protocol=https]/b[height<=480][protocol=https]"
PORTRAIT_FORMAT = (
    "bv*[width<=480][height>480][height<=854][vcodec^=avc1][protocol=https]+ba[ext=m4a][protocol=https]"
    "/b[width<=480][height>480][height<=854][protocol=https]/" + FORMAT
)


@pytest.mark.parametrize("url", [
    f"{scheme}://{host}/{path}"
    for scheme in ("http", "https")
    for host in ("youtube.com", "www.youtube.com", "m.youtube.com")
    for path in (f"watch?v={ID}", f"shorts/{ID}", f"live/{ID}")
] + [f"https://youtu.be/{ID}?t=20", URL + "&list=abc#t=2", URL.replace("www", "WWW")])
def test_canonicalise(url):
    assert sources.canonicalise_url(url) == URL


@pytest.mark.parametrize("url", [
    "https://evil.example/watch?v=" + ID,
    "https://youtube.com.evil.example/watch?v=" + ID,
    "https://youtube.com@evil.example/watch?v=" + ID,
    "https://user@youtube.com/watch?v=" + ID,
    "https://youtube.com:443/watch?v=" + ID,
    "ftp://youtube.com/watch?v=" + ID,
    "//youtube.com/watch?v=" + ID,
    "youtube.com/watch?v=" + ID,
    "https://youtube.com/playlist?list=abc",
    "https://youtube.com/channel/" + ID,
    "https://youtube.com/watch?v=",
    URL + "&v=abcdefghijk",
    URL + "&v=",
    URL + "x",
    URL[:-1],
    URL[:-1] + "!",
    "https://youtu.be/" + ID + "/extra",
    "https://youtube.com/shorts/" + ID + "/",
    "https://[bad/watch?v=" + ID,
    URL + "\n",
])
def test_invalid_url(url):
    with pytest.raises(sources.SourceError, match="11-character"):
        sources.canonicalise_url(url)


@pytest.fixture
def metadata():
    return json.loads((Path(__file__).parent / "fixtures/sources/video.json").read_text())


@pytest.fixture
def cached(tmp_path, metadata):
    path = tmp_path / f"{ID}.info.json"
    path.write_text(json.dumps(metadata))
    return path


@pytest.fixture
def run(monkeypatch):
    mock = Mock()
    monkeypatch.setattr(sources.subprocess, "run", mock)
    return mock


def test_metadata_exact_args_and_reuse(tmp_path, metadata, run):
    work_dir = tmp_path / "~%(id)s-$HOME"
    work_dir.mkdir()

    def write_info(args, *, cwd, **kwargs):
        template = args[args.index("-o") + 1]
        (cwd / (template % {"ext": "info.json"})).write_text(json.dumps(metadata))

    run.side_effect = write_info
    assert sources.fetch_metadata(URL, work_dir) == metadata
    assert sources.fetch_metadata(f"https://youtu.be/{ID}", work_dir) == metadata
    run.assert_called_once_with(
        BASE + ["--no-playlist", "--skip-download", "--write-info-json", "--no-clean-info-json", "-f", PORTRAIT_FORMAT,
                "-o", f"{ID}.%(ext)s", "--", ID],
        cwd=work_dir, check=True, capture_output=True, text=True, timeout=180,
    )


def _comment(text, **changes):
    return {"text": text, "parent": "root", "author_is_uploader": True} | changes


def _comment_response(*comments, video_id=ID, stderr=b""):
    return subprocess.CompletedProcess(
        [], 0, stdout=json.dumps({"id": video_id, "comments": comments}).encode(), stderr=stderr,
    )


def test_creator_comments_query_and_privacy(run, metadata, tmp_path, monkeypatch, caplog):
    monkeypatch.chdir(tmp_path)
    metadata.update(channel_id="UC-real", uploader_id="@creator")
    run.return_value = _comment_response(
        _comment("viewer-secret", author_is_uploader=False, author="@creator", is_pinned=True),
        _comment("2 cloves garlic", author_id="UC-real"),
        _comment("reply-secret", parent="some-parent"),
        _comment("other-channel-secret", author_id="@creator", is_pinned=True),
        _comment("1 tsp salt", is_pinned=True),
        stderr=b"normal no-format warning and viewer-secret",
    )
    comments = sources.fetch_creator_comments(metadata)
    assert comments == (
        sources.CreatorComment("1 tsp salt", True, False),
        sources.CreatorComment("2 cloves garlic", False, False),
    )
    run.assert_called_once_with(
        BASE + ["--no-cache-dir", "--no-plugin-dirs", "--no-playlist", "--skip-download", "--socket-timeout", "8",
                "--extractor-retries", "0", "--retries", "0", "--ignore-no-formats-error", "--write-comments",
                "--extractor-args",
                "youtube:max_comments=5,all,0,0,1;comment_sort=top;player_client=web;player_skip=configs,js,webpage",
                "-J", "--", ID],
        capture_output=True, check=True, timeout=15,
    )
    assert list(tmp_path.iterdir()) == []
    assert not caplog.records


def test_creator_comments_preserve_top_order_and_skip_duplicates(run, metadata):
    run.return_value = _comment_response(
        _comment("not proven", author_is_uploader=1),
        _comment("   ", is_pinned=True),
        _comment("olive oil", is_pinned=True),
        _comment("  olive oil \n", is_pinned=True),
        _comment("butter", is_pinned=True),
    )
    assert sources.fetch_creator_comments(metadata) == (
        sources.CreatorComment("olive oil", True, False), sources.CreatorComment("butter", True, False),
    )


@pytest.mark.parametrize(("first", "second", "expected"), [
    ("a" * 2900, "red onion\n" + "butter " * 20, "red onion"),
    ("あ" * 1496, "salt pepper butter", "salt pepper"),
    ("line one\n" + "あ" * 1500, "2 tbsp cream", "2 tbsp cream"),
])
def test_creator_comments_apply_combined_character_and_token_caps(run, metadata, first, second, expected):
    run.return_value = _comment_response(_comment(first), _comment(second))
    comments = sources.fetch_creator_comments(metadata)
    assert comments[1].text == expected
    assert comments[1].excerpted == (second != expected)
    assert comments[0].excerpted == (first.startswith("line"))
    assert sum(len(c.text) for c in comments) <= 3000
    assert sum(estimated_tokens(c.text) for c in comments) <= 1500


@pytest.mark.parametrize("failure", [
    FileNotFoundError("viewer-secret"),
    subprocess.TimeoutExpired("yt-dlp", 15, output=b"viewer-secret"),
    subprocess.CalledProcessError(1, "yt-dlp", stderr=b"429 viewer-secret"),
    subprocess.CompletedProcess([], 0, stdout=b"malformed viewer-secret"),
    subprocess.CompletedProcess([], 0, stdout=b'{"id":"-TestVid_01"}'),
    subprocess.CompletedProcess([], 0, stdout=b'{"id":"-TestVid_01","comments":null}', stderr=b"disabled viewer-secret"),
    _comment_response(_comment("viewer-secret"), video_id="other-video"),
])
def test_creator_comments_fail_open_with_one_sanitized_warning(run, metadata, caplog, failure):
    if isinstance(failure, Exception):
        run.side_effect = failure
    else:
        run.return_value = failure
    assert sources.fetch_creator_comments(metadata) == ()
    assert caplog.messages == ["Creator comments unavailable; continuing without them."]
    assert run.call_count == 1


@pytest.mark.parametrize("rows", [(), ({"parent": "root", "author": "@creator", "text": "No flag"},)])
def test_empty_or_ineligible_creator_comments_are_silent(run, metadata, caplog, rows):
    run.return_value = _comment_response(*rows)
    assert sources.fetch_creator_comments(metadata) == ()
    assert not caplog.records


@pytest.mark.parametrize("key,flag", [("en", "--write-subs"), ("en-orig", "--write-auto-subs")])
def test_caption_exact_args(tmp_path, cached, run, key, flag):
    output = tmp_path / f"{ID}.{key}.json3"
    run.side_effect = lambda *a, **kw: output.write_text("{}")
    assert sources.download_caption(URL, key, tmp_path) == output
    run.assert_called_once_with(
        BASE + ["--load-info-json", cached.name, "--use-extractors", "^$", "--skip-download", flag,
                "--sub-langs", f"^{key}$", "--sub-format", "json3",
                "-o", f"{ID}.%(ext)s", "--", ID],
        cwd=tmp_path, check=True, capture_output=True, text=True, timeout=180,
    )


@pytest.mark.parametrize(("dimensions", "selector"), [
    ({}, FORMAT),
    ({"width": 854, "height": 480}, FORMAT),
    ({"width": 480, "height": 480}, FORMAT),
    ({"width": 240, "height": 426}, FORMAT),  # pre-change portrait cache
    ({"width": 480, "height": 854}, PORTRAIT_FORMAT),
])
def test_video_exact_args(tmp_path, cached, run, dimensions, selector):
    info = json.loads(cached.read_text())
    cached.write_text(json.dumps(info | dimensions))
    output = tmp_path / f"{ID}.mp4"
    run.side_effect = lambda *a, **kw: output.write_bytes(b"fake output")
    assert sources.download_video(URL, tmp_path) == output
    run.assert_called_once_with(
        BASE + ["--load-info-json", cached.name, "--use-extractors", "^$", "-f", selector,
                "--merge-output-format", "mp4", "--ppa", "Merger+ffmpeg_i:-f mp4", "--fixup", "never",
                "--max-filesize", str(sources.MAX_DOWNLOAD_BYTES), "-o", f"{ID}.%(ext)s", "--", ID],
        cwd=tmp_path, check=True, capture_output=True, text=True, timeout=900,
    )


@pytest.mark.parametrize("retry_succeeds", [True, False])
def test_video_http_403_requires_a_fresh_import(tmp_path, cached, run, retry_succeeds):
    fresh = tmp_path / "fresh"
    fresh.mkdir()
    output = fresh / f"{ID}.mp4"
    forbidden = subprocess.CalledProcessError(
        1, "yt-dlp",
        stderr="ERROR: unable to download video data: HTTP Error 403: Forbidden (https://media.example/?sig=secret)",
    )

    def simulate(args, *, cwd, **kwargs):
        info_path = cwd / cached.name
        if "--write-info-json" in args:
            info = json.loads(cached.read_text())
            info["url"] = "https://media.example/?sig=fresh"
            info_path.write_text(json.dumps(info))
        elif retry_succeeds and json.loads(info_path.read_text()).get("url") == "https://media.example/?sig=fresh":
            output.write_bytes(b"fake output")
        else:
            raise forbidden

    run.side_effect = simulate
    with pytest.raises(sources.SourceError, match=r"HTTP Error 403.*Retry the import once") as first:
        sources.download_video(URL, tmp_path)
    assert "secret" not in str(first.value)
    assert run.call_count == 1

    sources.fetch_metadata(URL, fresh)
    if retry_succeeds:
        assert sources.download_video(URL, fresh) == output
    else:
        with pytest.raises(sources.SourceError, match=r"HTTP Error 403.*check that the video is playable"):
            sources.download_video(URL, fresh)
    assert run.call_count == 3  # One original download, one fresh metadata fetch, one fresh download.


@pytest.mark.parametrize(("download", "stderr"), [
    (True, "ERROR: unable to download video data: HTTP Error 404: Not Found"),
    (False, "ERROR: HTTP Error 403: Forbidden"),
])
def test_unrelated_errors_do_not_get_media_403_advice(tmp_path, cached, run, download, stderr):
    run.side_effect = subprocess.CalledProcessError(1, "yt-dlp", stderr=stderr)
    with pytest.raises(sources.SourceError) as error:
        if download:
            sources.download_video(URL, tmp_path)
        else:
            sources.download_caption(URL, "en-orig", tmp_path)
    assert str(error.value) == f"yt-dlp failed (exit 1): {stderr}"
    assert run.call_count == 1


@pytest.mark.parametrize(("outcome", "message"), [
    (
        subprocess.CalledProcessError(1, "yt-dlp", stderr=(
            f"[info] {ID}: Downloading subtitles: en\n"
            f"ERROR: [youtube] {ID}: Unable to download video subtitles for 'en': HTTP Error 403: Forbidden\n"
        )),
        f"yt-dlp failed (exit 1): ERROR: [youtube] {ID}: Unable to download video subtitles for 'en': "
        "HTTP Error 403: Forbidden",
    ),
    (b"", "yt-dlp did not produce the requested file; check format availability and retry."),
    (None, "yt-dlp did not produce the requested file; check format availability and retry."),
], ids=["http-403", "empty-file", "no-file"])
def test_failed_manual_subtitles_raise_a_source_error_naming_the_cause(tmp_path, cached, run, outcome, message):
    # The import falls back to Whisper on this error and shows the message as the cause (ADR 0005).
    output = tmp_path / f"{ID}.en.json3"

    def subtitles(*args, **kwargs):
        if isinstance(outcome, Exception):
            raise outcome
        if outcome is not None:
            output.write_bytes(outcome)

    run.side_effect = subtitles
    with pytest.raises(sources.SourceError) as error:
        sources.download_caption(URL, "en", tmp_path)
    assert str(error.value) == message
    assert "--write-subs" in run.call_args.args[0]


@pytest.mark.parametrize("field", ["top-level", "requested_formats", "formats"])
def test_non_http_format_url_is_refused_before_download(tmp_path, cached, metadata, run, field):
    rejected = {"url": "data:text/plain,private-value", "filesize": 1}
    if field == "top-level":
        metadata.pop("requested_formats")
        metadata.update(rejected)
    else:
        metadata[field] = [{"url": "https://media.example/video?sig=private-value", "filesize": 1}, rejected]
    cached.write_text(json.dumps(metadata))

    with pytest.raises(sources.SourceError, match=r"format URL must use HTTP or HTTPS") as exc:
        sources.download_video(URL, tmp_path)
    assert "private-value" not in str(exc.value)
    run.assert_not_called()


# --- the real yt-dlp must not let its own FFmpeg steps follow a manifest (recipe-cs7.40) ---------------------------
# Offline: cached metadata, parts already in place or a loopback server. A DASH manifest needs the profiles attribute
# and typed adaptation sets, or FFmpeg does not detect it and these tests pass on the unfixed code.

DASH_MANIFEST = """<?xml version="1.0"?>
<MPD xmlns="urn:mpeg:dash:schema:mpd:2011" profiles="urn:mpeg:dash:profile:isoff-on-demand:2011" type="static"
     mediaPresentationDuration="PT2S" minBufferTime="PT1S">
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
VIDEO_PART = {"format_id": "135", "ext": "mp4", "vcodec": "avc1.4d401e", "acodec": "none", "height": 480}
AUDIO_PART = {"format_id": "140", "ext": "m4a", "vcodec": "none", "acodec": "mp4a.40.2"}
needs_tools = pytest.mark.skipif(
    not (shutil.which("yt-dlp") and shutil.which("ffmpeg")), reason="needs the system yt-dlp and ffmpeg",
)


@pytest.fixture
def hostile(tmp_path, monkeypatch):
    """Work directory and a manifest pointing at a local video outside it."""
    monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path / "cache"))
    outside = tmp_path / "outside.mp4"
    subprocess.run([
        "ffmpeg", "-nostdin", "-loglevel", "error", "-f", "lavfi", "-i", "testsrc=size=160x120:rate=10:duration=2",
        "-f", "lavfi", "-i", "sine=duration=2", "-c:v", "libx264", "-pix_fmt", "yuv420p", "-c:a", "aac", str(outside),
    ], check=True)
    work = tmp_path / "work"
    work.mkdir()
    return work, DASH_MANIFEST.format(url=f"file://{outside}")


def write_info(work, formats, **extra):
    """Cached metadata as yt-dlp writes it: merged formats are listed, a single format fills the top level."""
    formats = [{"url": f"https://media.invalid/{fmt['format_id']}", "protocol": "https", "filesize": 1000} | fmt
               for fmt in formats]
    info = {"id": ID, "title": "t", "duration": 2, "extractor": "youtube", "extractor_key": "Youtube",
            "webpage_url": URL, "formats": formats} | extra
    info |= {"requested_formats": formats} if len(formats) > 1 else formats[0]
    (work / f"{ID}.info.json").write_text(json.dumps(info))


@needs_tools
@pytest.mark.parametrize(("sizes", "expected"), [
    ([(240, 426), (360, 640), (480, 854), (480, 960), (720, 1280)], "v2+140"),
    ([(426, 240), (640, 360), (854, 480), (1280, 720)], "v2+140"),
    ([(360, 360), (480, 480), (720, 720)], "v1+140"),
    ([(None, 426), (None, 854), (480, None)], "v0+140"),
])
def test_format_selection_offline(tmp_path, sizes, expected):
    parts = [
        VIDEO_PART | {"format_id": f"v{index}", "width": width, "height": height}
        for index, (width, height) in enumerate(sizes)
    ]
    write_info(tmp_path, [*parts, AUDIO_PART])
    result = subprocess.run(
        BASE + ["--no-cache-dir", "--load-info-json", f"{ID}.info.json", "--use-extractors", "^$",
                "--simulate", "--print", "format_id", "-f", sources.VIDEO_FORMAT],
        cwd=tmp_path, check=True, capture_output=True, text=True,
    )
    assert result.stdout.strip() == expected


@needs_tools
def test_merger_does_not_follow_a_manifest_part(hostile):
    # Parts already present count as downloaded; the merger used to autodetect them, follow the manifest and write a
    # valid <id>.mp4 from the outside file, which the forced MP4 demuxer in media.py would then accept.
    work, manifest = hostile
    write_info(work, [VIDEO_PART, AUDIO_PART])
    (work / f"{ID}.f135.mp4").write_text(manifest)
    (work / f"{ID}.f140.m4a").write_text(manifest)

    with pytest.raises(sources.SourceError, match="yt-dlp failed"):
        sources.download_video(URL, work)
    assert not (work / f"{ID}.mp4").exists()


class _QuietHandler(http.server.SimpleHTTPRequestHandler):
    def log_message(self, *args):
        pass


@contextlib.contextmanager
def serve(directory):
    server = http.server.ThreadingHTTPServer(
        ("127.0.0.1", 0), functools.partial(_QuietHandler, directory=str(directory)),
    )
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        yield f"http://127.0.0.1:{server.server_port}"
    finally:
        server.shutdown()
        server.server_close()


@needs_tools
def test_fixup_does_not_follow_a_downloaded_manifest(hostile, tmp_path, monkeypatch):
    # A real download of one format whose server returns a manifest. stretched_ratio triggers yt-dlp's
    # FixupStretched remux, which used to autodetect the file and replace it with a valid MP4 of the outside file.
    work, manifest = hostile
    for name in ("http_proxy", "https_proxy", "all_proxy", "HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY"):
        monkeypatch.delenv(name, raising=False)
    served = tmp_path / "served"
    served.mkdir()
    (served / "video").write_text(manifest)
    single = VIDEO_PART | {"format_id": "18", "acodec": "mp4a.40.2", "height": 360}

    with serve(served) as base:
        # http passes the scheme preflight, and the protocol field still says https.
        write_info(work, [single | {"url": f"{base}/video"}], stretched_ratio=2)
        path = sources.download_video(URL, work)

    assert path.read_text() == manifest  # left as downloaded, so media.py's forced MP4 demuxer refuses it


THUMBNAILS = {"thumbnails": [
    {"id": "0", "url": "https://i.ytimg.com/vi/x/default.jpg"},
    {"id": "41", "url": "https://i.ytimg.com/vi_webp/x/maxresdefault.webp"},
]}


def test_thumbnail_exact_args(tmp_path, cached, metadata, run):
    cached.write_text(json.dumps(metadata | THUMBNAILS))
    output = tmp_path / f"{ID}.thumbnail.webp"
    run.side_effect = lambda *a, **kw: output.write_bytes(b"fake thumbnail")
    assert sources.download_thumbnail(URL, tmp_path) == output
    run.assert_called_once_with(
        BASE + ["--load-info-json", cached.name, "--use-extractors", "^$", "--skip-download", "--write-thumbnail",
                "-o", f"{ID}.%(ext)s", "-o", f"thumbnail:{ID}.thumbnail.%(ext)s", "--", ID],
        cwd=tmp_path, check=True, capture_output=True, text=True, timeout=180,
    )


@pytest.mark.parametrize("url", ["file:///private-value.jpg", "https://[private-value/?sig=private-value"])
def test_non_http_thumbnail_url_is_refused_before_download(tmp_path, cached, metadata, run, url):
    thumbnails = [{"url": url}, *THUMBNAILS["thumbnails"]]
    cached.write_text(json.dumps(metadata | {"thumbnails": thumbnails}))

    with pytest.raises(sources.SourceError, match=r"thumbnail URL must use HTTP or HTTPS") as exc:
        sources.download_thumbnail(URL, tmp_path)
    assert "private-value" not in str(exc.value)
    run.assert_not_called()


@pytest.mark.parametrize("ext", ["jpg", "jpeg", "png", "webp", "JPG"])
def test_image_thumbnail_is_used(tmp_path, cached, metadata, run, ext):
    cached.write_text(json.dumps(metadata | THUMBNAILS))
    output = tmp_path / f"{ID}.thumbnail.{ext}"
    run.side_effect = lambda *a, **kw: output.write_bytes(b"fake thumbnail")
    assert sources.download_thumbnail(URL, tmp_path) == output


@pytest.mark.parametrize("ext", ["m3u8", "m3u", "mpd", "mp4"])
def test_non_image_thumbnail_is_refused(tmp_path, cached, metadata, run, ext):
    # yt-dlp takes the extension from the metadata; its safe list includes playlists that FFmpeg would follow.
    cached.write_text(json.dumps(metadata | THUMBNAILS))
    run.side_effect = lambda *a, **kw: (tmp_path / f"{ID}.thumbnail.{ext}").write_text("#EXTM3U\n")
    with pytest.raises(sources.SourceError, match="not a JPEG, PNG or WebP"):
        sources.download_thumbnail(URL, tmp_path)


@pytest.mark.parametrize("change", [{}, {"thumbnails": None}, {"thumbnails": []}, {"thumbnails": {"41": {}}}])
def test_no_listed_thumbnail_is_none_without_download(tmp_path, cached, metadata, run, change):
    cached.write_text(json.dumps(metadata | change))
    assert sources.download_thumbnail(URL, tmp_path) is None
    run.assert_not_called()


@pytest.mark.parametrize(("outputs", "message"), [
    ({}, "did not produce one thumbnail"),  # yt-dlp only warns when every listed thumbnail fails
    ({"webp": b"a", "jpg": b"b"}, "did not produce one thumbnail"),
    ({"webp": b""}, "did not produce the requested file"),
])
def test_thumbnail_without_one_usable_file_is_error(tmp_path, cached, metadata, run, outputs, message):
    cached.write_text(json.dumps(metadata | THUMBNAILS))

    def download(*args, **kwargs):
        for ext, data in outputs.items():
            (tmp_path / f"{ID}.thumbnail.{ext}").write_bytes(data)

    run.side_effect = download
    with pytest.raises(sources.SourceError, match=message):
        sources.download_thumbnail(URL, tmp_path)


def test_thumbnail_error_redacts_url(tmp_path, cached, metadata, run):
    cached.write_text(json.dumps(metadata | THUMBNAILS))
    run.side_effect = subprocess.CalledProcessError(
        1, "yt-dlp", stderr="ERROR: Unable to download https://i.ytimg.com/vi/x/maxresdefault.webp?sig=secret",
    )
    with pytest.raises(sources.SourceError) as exc:
        sources.download_thumbnail(URL, tmp_path)
    assert str(exc.value) == "yt-dlp failed (exit 1): ERROR: Unable to download <url>"

@pytest.mark.parametrize("change,message", [
    ({"duration": 3601}, "maximum duration"),
    ({"duration": None}, "duration is missing"),
    ({"duration": float("nan")}, "duration is missing"),
    ({"duration": True}, "duration is missing"),
    ({"is_live": True}, "live video"),
    ({"live_status": "is_upcoming"}, "live video"),
    ({"requested_formats": [{"filesize": 400_000_000}, {"filesize": 200_000_000}]}, "maximum download"),
    ({"requested_formats": [{"filesize_approx": 600_000_000}]}, "maximum download"),
    ({"requested_formats": [{"tbr": 10000}]}, "maximum download"),
    ({"requested_formats": [{}]}, "Cannot estimate"),
    ({"requested_formats": [{"filesize": -1, "tbr": float("inf")}]}, "Cannot estimate"),
    ({"id": "abcdefghijk"}, "requested video"),
    ({"_type": "playlist"}, "requested video"),
])
def test_limits_before_any_download(tmp_path, cached, metadata, run, change, message):
    cached.write_text(json.dumps(metadata | change))
    for operation in (
        lambda: sources.fetch_metadata(URL, tmp_path),
        lambda: sources.download_video(URL, tmp_path),
        lambda: sources.download_caption(URL, "en", tmp_path),
        lambda: sources.download_thumbnail(URL, tmp_path),
    ):
        with pytest.raises(sources.SourceError, match=message):
            operation()
    run.assert_not_called()


def test_bitrate_estimate_and_exact_limits(tmp_path, cached, metadata, run):
    metadata.update(duration=3600, requested_formats=[{"tbr": 100}])
    cached.write_text(json.dumps(metadata))
    assert sources.fetch_metadata(URL, tmp_path) == metadata
    metadata["requested_formats"] = [{"filesize": sources.MAX_DOWNLOAD_BYTES}]
    cached.write_text(json.dumps(metadata))
    assert sources.fetch_metadata(URL, tmp_path) == metadata
    run.assert_not_called()


LOWER = sources.Limits(max_duration_seconds=30 * 60, max_download_bytes=100 * 2**20)


@pytest.mark.parametrize("change, message", [
    ({"duration": 30 * 60 + 1}, r"maximum duration of 30 minutes \(RECIPE_MAX_VIDEO_MINUTES\)"),
    ({"requested_formats": [{"filesize": 100 * 2**20 + 1}]},
     r"maximum download size of 100 MiB \(RECIPE_MAX_DOWNLOAD_MB\)"),
])
def test_configured_limits_are_checked_before_the_download(tmp_path, cached, metadata, run, change, message):
    metadata.update(duration=600, requested_formats=[{"filesize": 2**20}])
    cached.write_text(json.dumps(metadata | change))
    for operation in (
        lambda: sources.fetch_metadata(URL, tmp_path, limits=LOWER),
        lambda: sources.download_video(URL, tmp_path, limits=LOWER),
    ):
        with pytest.raises(sources.SourceError, match=message):
            operation()
    run.assert_not_called()
    # Within the defaults, the highest allowed limits: later reads of the cached metadata accept it.
    assert sources.fetch_metadata(URL, tmp_path)["id"] == ID


def test_default_limit_errors_name_the_settings(tmp_path, cached, metadata, run):
    cached.write_text(json.dumps(metadata | {"duration": 3601}))
    with pytest.raises(sources.SourceError, match=r"of 60 minutes \(RECIPE_MAX_VIDEO_MINUTES\); use a shorter"):
        sources.fetch_metadata(URL, tmp_path)
    cached.write_text(json.dumps(metadata | {"requested_formats": [{"filesize": sources.MAX_DOWNLOAD_BYTES + 1}]}))
    with pytest.raises(sources.SourceError, match=r"of 512 MiB \(RECIPE_MAX_DOWNLOAD_MB\); use a smaller"):
        sources.fetch_metadata(URL, tmp_path)


def test_video_download_caps_the_file_at_the_configured_size(tmp_path, cached, metadata, run):
    cached.write_text(json.dumps(metadata | {"requested_formats": [{"filesize": 2**20}]}))
    output = tmp_path / f"{ID}.mp4"
    run.side_effect = lambda *a, **kw: output.write_bytes(b"fake output")
    assert sources.download_video(URL, tmp_path, limits=LOWER) == output
    args = run.call_args.args[0]
    assert args[args.index("--max-filesize") + 1] == str(100 * 2**20)


@pytest.mark.parametrize("formats, expected", [
    ([{"filesize": 400}, {"filesize_approx": 100.2}], 501),
    ([{"tbr": 8}], 600_000),  # 8 kbit/s for 600 s
])
def test_download_estimate(metadata, formats, expected):
    assert sources.download_estimate(metadata | {"duration": 600, "requested_formats": formats}) == expected


@pytest.mark.parametrize("key", ["ja", "all", "en.*", "../en", "en,en-orig", "-en", "missing"])
def test_reject_caption_selection(tmp_path, cached, run, key):
    with pytest.raises(sources.SourceError):
        sources.download_caption(URL, key, tmp_path)
    run.assert_not_called()


@pytest.mark.parametrize("group,key", [("subtitles", "en"), ("automatic_captions", "en-orig")])
def test_tlang_rejected_even_for_original_key(tmp_path, cached, metadata, run, group, key):
    metadata[group][key][0]["url"] += "&tlang=ja"
    cached.write_text(json.dumps(metadata))
    with pytest.raises(sources.SourceError, match="Machine-translated"):
        sources.download_caption(URL, key, tmp_path)
    run.assert_not_called()


@pytest.mark.parametrize("error,message", [
    (FileNotFoundError(), "not found"),
    (PermissionError(), "permissions"),
    (subprocess.TimeoutExpired("yt-dlp", 180), "timed out"),
    (subprocess.CalledProcessError(1, "yt-dlp", stderr="secret signed URL"), "check video availability"),
])
def test_subprocess_errors(tmp_path, run, error, message):
    run.side_effect = error
    with pytest.raises(sources.SourceError, match=message) as exc:
        sources.fetch_metadata(URL, tmp_path)
    assert "secret" not in str(exc.value)


def test_subprocess_error_keeps_last_cause_and_redacts_url(tmp_path, run):
    run.side_effect = subprocess.CalledProcessError(
        1, "yt-dlp",
        stderr="ERROR: earlier failure\nERROR: HTTP 429 from https://media.example/?sig=secret\nWARNING: ignored",
    )
    with pytest.raises(sources.SourceError) as exc:
        sources.fetch_metadata(URL, tmp_path)
    assert str(exc.value) == "yt-dlp failed (exit 1): ERROR: HTTP 429 from <url>"


@pytest.mark.parametrize(("stderr", "cause"), [
    (
        "ERROR: HTTP Error 403: Forbidden (https://media.example/?sig=secret)",
        "ERROR: HTTP Error 403: Forbidden (<url>)",
    ),
    ("ERROR: refused (see https://media.example/a)b?sig=secret))", "ERROR: refused (see <url>))"),
    ("ERROR: refused (https://media.example/(a)?sig=secret) at 10:00", "ERROR: refused (<url>) at 10:00"),
], ids=["closing-bracket", "bracket-inside-url", "text-after-bracket"])
def test_redacted_url_keeps_the_closing_bracket(tmp_path, run, stderr, cause):
    run.side_effect = subprocess.CalledProcessError(1, "yt-dlp", stderr=stderr)
    with pytest.raises(sources.SourceError) as exc:
        sources.fetch_metadata(URL, tmp_path)
    assert str(exc.value) == f"yt-dlp failed (exit 1): {cause}"


def test_subprocess_error_caps_cause(tmp_path, run):
    run.side_effect = subprocess.CalledProcessError(1, "yt-dlp", stderr="ERROR: " + "x" * 300)
    with pytest.raises(sources.SourceError) as exc:
        sources.fetch_metadata(URL, tmp_path)
    assert len(str(exc.value).split(": ", 1)[1]) == 200
    assert str(exc.value).endswith("...")


def test_missing_metadata_does_not_extract_again(tmp_path, run):
    with pytest.raises(sources.SourceError, match="fetch metadata"):
        sources.download_video(URL, tmp_path)
    with pytest.raises(sources.SourceError, match="fetch metadata"):
        sources.download_thumbnail(URL, tmp_path)
    run.assert_not_called()


def test_corrupt_cache_does_not_extract_again(tmp_path, cached, run):
    cached.write_text("{")
    with pytest.raises(sources.SourceError, match="Cannot read"):
        sources.fetch_metadata(URL, tmp_path)
    run.assert_not_called()


def test_missing_work_directory(tmp_path, run):
    with pytest.raises(sources.SourceError, match="Create"):
        sources.fetch_metadata(URL, tmp_path / "missing")
    run.assert_not_called()


def test_success_exit_without_output_is_error(tmp_path, cached, run):
    with pytest.raises(sources.SourceError, match="did not produce"):
        sources.download_video(URL, tmp_path)


def test_fresh_metadata_is_checked_before_download(tmp_path, metadata, run):
    metadata["duration"] = sources.MAX_DURATION_SECONDS + 1
    run.side_effect = lambda *a, **kw: (tmp_path / f"{ID}.info.json").write_text(json.dumps(metadata))
    with pytest.raises(sources.SourceError, match="maximum duration"):
        sources.fetch_metadata(URL, tmp_path)
    assert run.call_count == 1
    assert "--skip-download" in run.call_args.args[0]


@pytest.mark.parametrize(("change", "message"), [
    ({"subtitles": []}, "subtitles must be an object"),
    ({"automatic_captions": ""}, "automatic_captions must be an object"),
    ({"subtitles": {"en": "bad"}}, "lists of format objects"),
    ({"subtitles": {"en": [None]}}, "lists of format objects"),
    ({"subtitles": {"en": [{"ext": "json3", "url": 123}]}}, "without a URL"),
])
def test_malformed_caption_metadata(tmp_path, cached, metadata, run, change, message):
    cached.write_text(json.dumps(metadata | change))
    with pytest.raises(sources.SourceError, match=message):
        sources.download_caption(URL, "en", tmp_path)
    run.assert_not_called()
