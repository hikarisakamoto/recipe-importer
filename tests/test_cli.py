import fcntl
import hashlib
import os
import subprocess
import sys
import threading
from dataclasses import replace
from functools import partial
from importlib.metadata import entry_points, version
from types import SimpleNamespace

import httpx
import pytest

from importer import cli
from importer.cli import main
from importer.config import load_config
from importer.workdir import MARKER_NAME, work_dir


@pytest.fixture(autouse=True)
def state_home(monkeypatch, tmp_path):
    """Commands write the diagnostics log under XDG_STATE_HOME: keep it out of the real one."""
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    return tmp_path / "state"


@pytest.fixture(autouse=True)
def stable_help_output(monkeypatch):
    # The subprocess test inherits the same terminal settings.
    monkeypatch.delenv("FORCE_COLOR", raising=False)
    monkeypatch.delenv("NO_COLOR", raising=False)
    monkeypatch.setenv("PYTHON_COLORS", "0")
    monkeypatch.setenv("COLUMNS", "80")


def test_help_exits_zero(capsys):
    with pytest.raises(SystemExit) as exc:
        main(["--help"])
    assert exc.value.code == 0
    out = capsys.readouterr().out
    assert out.startswith("usage: recipe")
    assert "RECIPE_MEALIE_TOKEN" in out
    assert "{import,inbox,publish,cleanup,doctor,storage}" in out


def test_version(capsys):
    with pytest.raises(SystemExit) as exc:
        main(["--version"])
    assert exc.value.code == 0
    assert capsys.readouterr().out == f"recipe {version('recipe-importer')}\n"


def test_without_command_prints_help_and_fails(capsys):
    assert main([]) == 2
    assert capsys.readouterr().err.startswith("usage: recipe")


def test_unknown_option_is_a_usage_error():
    with pytest.raises(SystemExit) as exc:
        main(["--no-such-option"])
    assert exc.value.code == 2


@pytest.fixture
def run_imports(monkeypatch):
    """Replace the import runner; returns the list of (urls, keep_artifacts) it was called with."""
    calls = []

    def record(urls, *, keep_artifacts, force):
        calls.append((urls, keep_artifacts) if not force else (urls, keep_artifacts, "force"))
        return 17

    monkeypatch.setattr(cli, "_run_imports", record)
    return calls


@pytest.mark.parametrize("flags, expected", [([], False), (["--keep-artifacts"], True)])
def test_import_parses_urls_and_keep_artifacts(run_imports, flags, expected):
    assert main(["import", "https://youtu.be/AbCdEfGhI_0", *flags]) == 17
    assert main(["import", *flags, "u1", "u2", "u3"]) == 17
    assert main(["import", "u1", "--force", *flags]) == 17
    assert run_imports == [
        (["https://youtu.be/AbCdEfGhI_0"], expected), (["u1", "u2", "u3"], expected), (["u1"], expected, "force"),
    ]


def test_import_reads_urls_from_a_file_after_the_arguments(run_imports, tmp_path):
    urls = tmp_path / "urls.txt"
    urls.write_text("\ufeff# weekend\nu2\n\n  u3  \n# u4\r\nu5", encoding="utf-8")
    assert main(["import", "u1", "--file", str(urls), "--keep-artifacts"]) == 17
    assert main(["import", "--file", str(urls)]) == 17
    assert run_imports == [(["u1", "u2", "u3", "u5"], True), (["u2", "u3", "u5"], False)]


@pytest.mark.parametrize("content", [None, "", "# only a comment\n\n", b"\xff\xfe"])
def test_import_file_without_urls_is_a_usage_error(run_imports, tmp_path, capsys, content):
    urls = tmp_path / "urls.txt"
    if isinstance(content, bytes):
        urls.write_bytes(content)
    elif content is not None:
        urls.write_text(content)
    with pytest.raises(SystemExit) as exc:
        main(["import", "--file", str(urls)])
    assert exc.value.code == 2
    err = capsys.readouterr().err
    assert err.startswith("usage: recipe import")
    if content is None:
        assert f"cannot read --file {urls}: No such file or directory" in err
    elif isinstance(content, bytes):
        assert f"cannot read --file {urls}: not UTF-8 text" in err
    else:
        assert "give at least one URL, or a --file that lists one" in err
    assert run_imports == []


@pytest.mark.parametrize("args", [[], ["--unknown", "URL"], ["u1", "--keep-artifacts", "u2"], ["--file"]])
def test_import_rejects_bad_arguments(run_imports, args):
    with pytest.raises(SystemExit) as exc:
        main(["import", *args])
    assert exc.value.code == 2
    assert run_imports == []


@pytest.mark.parametrize("flags, expected", [([], False), (["--keep-artifacts"], True)])
def test_publish_parses_the_recipe_file_and_keep_artifacts(monkeypatch, flags, expected):
    def run_publish(recipe_file, *, keep_artifacts):
        assert recipe_file == "some dir/recipe.json"
        assert keep_artifacts == expected
        return 17

    monkeypatch.setattr(cli, "_run_publish", run_publish)
    assert main(["publish", "some dir/recipe.json", *flags]) == 17


@pytest.mark.parametrize("args", [[], ["a.json", "b.json"], ["--force", "a.json"]])
def test_publish_rejects_bad_arguments(args):
    with pytest.raises(SystemExit) as exc:
        main(["publish", *args])
    assert exc.value.code == 2


def test_console_script_points_at_main():
    (script,) = entry_points(group="console_scripts", name="recipe")
    assert script.value == "importer.cli:main"


def test_python_dash_m_runs():
    result = subprocess.run(
        [sys.executable, "-m", "importer", "--help"], capture_output=True, text=True, check=False
    )
    assert result.returncode == 0
    assert result.stdout.startswith("usage: recipe")


@pytest.fixture
def cleanup_env(monkeypatch, tmp_path):
    """``recipe cleanup`` with the configuration from an isolated environment; returns that environment."""
    env = {
        "XDG_CONFIG_HOME": str(tmp_path / "config"),
        "XDG_CACHE_HOME": str(tmp_path / "cache"),
        "XDG_DATA_HOME": str(tmp_path / "data"),
    }
    monkeypatch.setattr(cli, "load_config", lambda: load_config(env))
    return env


def import_dir(root, created):
    """A finished import directory (kept with --keep-artifacts), renamed as if created at ``created`` (UTC)."""
    with work_dir(root, keep_artifacts=True) as work:
        (work.path / "video.mp4").write_bytes(b"video")
    return work.path.rename(work.path.with_name(f"import-{created}-x-0123abcd"))


@pytest.mark.parametrize("dry_run", [False, True])
def test_cleanup_reports_each_import_directory(cleanup_env, tmp_path, capsys, dry_run):
    root = tmp_path / "cache" / "recipe"
    old = import_dir(root, "20200101T000000Z")
    fresh = import_dir(root, "29990101T000000Z")
    root = root.resolve()  # as reported
    (root / "import-unmarked").mkdir()
    with work_dir(root, "running") as running:
        cleanup_env["RECIPE_RETENTION_DAYS"] = "0"
        assert main(["cleanup", *(["--dry-run"] if dry_run else [])]) == 0
    out, err = capsys.readouterr()
    assert out.splitlines() == [
        f"{'Would remove' if dry_run else 'Removed'}: {old}",
        f"In use by a running import or publish: {running.path}",
        f"Kept until 2999-01-01 00:00 UTC: {fresh}",
    ]
    assert err == (
        f"recipe cleanup: Refusing {root / 'import-unmarked'}: it has no valid importer marker, "
        "so the importer did not create it.\n"
    )
    assert old.exists() is dry_run
    assert sorted(path.name for path in root.iterdir()) == sorted(
        [*([old.name] if dry_run else []), fresh.name, "import-unmarked"]
    )


def test_cleanup_keeps_directories_younger_than_the_retention_period(cleanup_env, tmp_path, capsys):
    root = tmp_path / "cache" / "recipe"
    with work_dir(root, keep_artifacts=True) as work:
        pass
    assert main(["cleanup"]) == 0  # default retention: 7 days
    assert capsys.readouterr().out.startswith("Kept until ")
    assert work.path.exists()


def test_cleanup_without_import_directories(cleanup_env, tmp_path, capsys):
    assert main(["cleanup"]) == 0
    assert capsys.readouterr() == (f"No import directories in {tmp_path / 'cache' / 'recipe'}.\n", "")


@pytest.mark.skipif(os.geteuid() == 0, reason="root ignores directory permissions")
def test_cleanup_fails_when_an_expired_directory_cannot_be_removed(cleanup_env, tmp_path, capsys):
    root = tmp_path / "cache" / "recipe"
    old = import_dir(root, "20200101T000000Z")
    (old / "frames").mkdir()
    (old / "frames" / "t=0s.jpg").write_bytes(b"jpeg")
    (old / "frames").chmod(0o500)
    try:
        assert main(["cleanup"]) == 1
    finally:
        (old / "frames").chmod(0o700)
    out, err = capsys.readouterr()
    assert out == ""
    assert err == (
        f"recipe cleanup: Cannot remove the import directory {old}: Permission denied.\n"
        "recipe cleanup: 1 expired import directory could not be removed.\n"
    )
    assert (old / MARKER_NAME).exists()  # the next cleanup can still remove it
    assert main(["cleanup"]) == 0
    assert not old.exists()


def test_cleanup_reports_configuration_errors(cleanup_env, capsys):
    cleanup_env["RECIPE_RETENTION_DAYS"] = "-1"
    assert main(["cleanup"]) == 1
    assert capsys.readouterr().err == (
        "recipe cleanup: RECIPE_RETENTION_DAYS must be a whole number of days from 0 to 3650\n"
    )


def test_cleanup_reports_an_unusable_work_root(cleanup_env, tmp_path, capsys):
    (tmp_path / "file").write_text("not a directory")
    cleanup_env["RECIPE_WORK_ROOT"] = str(tmp_path / "file")
    assert main(["cleanup"]) == 1
    assert capsys.readouterr().err.startswith(f"recipe cleanup: Cannot use the work root {tmp_path / 'file'}:")


def test_cleanup_rejects_arguments():
    with pytest.raises(SystemExit) as exc:
        main(["cleanup", "URL"])
    assert exc.value.code == 2


# Resource report of an import

GIB = 2**30


@pytest.fixture
def rusage(monkeypatch):
    """getrusage with fixed peak RSS values in KiB (as Linux reports them): the importer and its subprocesses."""
    peaks = {cli.resource.RUSAGE_SELF: 160_284, cli.resource.RUSAGE_CHILDREN: 295_216}
    monkeypatch.setattr(cli.resource, "getrusage", lambda who: SimpleNamespace(ru_maxrss=peaks[who]))
    return peaks


def test_usage_report_gives_time_and_peaks(monkeypatch, tmp_path, rusage):
    vram = [3 * GIB]
    sizes = {}
    clock = iter([100.0, 203.39])
    monkeypatch.setattr(cli.gpu, "vram_used", lambda: vram[0])
    monkeypatch.setattr(cli.workdir, "disk_usage", lambda path: sizes.get(path, 0))
    monkeypatch.setattr(cli, "monotonic", lambda: next(clock))
    monkeypatch.setattr(cli, "_SAMPLE_SECONDS", 3600)  # only the explicit samples below
    usage = cli._Usage()
    usage.watch(tmp_path)
    vram[0], sizes[tmp_path] = int(12.25 * GIB), int(62.7 * 2**20)
    usage.sample()
    vram[0], sizes[tmp_path] = int(3.2 * GIB), 2**20  # peaks are kept
    usage.sample()
    assert usage.report() == (
        "Resources: 103.4 s; VRAM peak 12.25 GiB (+9.25 GiB since the start); RAM peak 156.5 MiB importer, "
        "288.3 MiB largest subprocess; temp disk peak 62.7 MiB."
    )


def test_usage_report_without_an_amdgpu_card(monkeypatch, rusage):
    monkeypatch.setattr(cli.gpu, "vram_used", lambda: None)
    report = cli._Usage().report()
    assert "; VRAM not measured (no amdgpu card); " in report
    assert report.endswith("temp disk peak 0.0 MiB.")  # no import directory was created


def test_usage_samples_in_the_background(monkeypatch, rusage):
    calls = []
    sampled = threading.Event()

    def vram_used():
        calls.append(threading.current_thread().name)
        if len(calls) == 3:
            sampled.set()
        return (5 if len(calls) > 1 else 3) * GIB  # only the sampler thread sees 5 GiB

    monkeypatch.setattr(cli.gpu, "vram_used", vram_used)
    monkeypatch.setattr(cli, "_SAMPLE_SECONDS", 0.01)
    usage = cli._Usage()
    assert sampled.wait(5)
    assert "VRAM peak 5.00 GiB (+2.00 GiB since the start)" in usage.report()
    assert set(calls[1:]) == {"recipe-usage"}
    assert not any(thread.name == "recipe-usage" for thread in threading.enumerate())  # stopped


def test_storage_reports_the_work_root_and_whisper_models(cleanup_env, tmp_path, capsys):
    root = tmp_path / "cache" / "recipe"
    old = import_dir(root, "20200101T000000Z")
    (old / "frames").mkdir()
    (old / "frames" / "t=0s.jpg").write_bytes(os.urandom(2**20))
    import_dir(root, "20200102T000000Z")
    (root / "import-file").write_text("not a directory")
    models = tmp_path / "data" / "recipe" / "models"
    models.mkdir(parents=True)
    (models / "ggml-large-v3-turbo.bin").write_bytes(os.urandom(3 * 2**20))
    assert main(["storage"]) == 0
    out, err = capsys.readouterr()
    work_line, models_line, mealie_line = out.splitlines()
    work_mib = float(work_line.split(": ")[1].split(" MiB")[0])
    assert work_line == (
        f"Work root {root}: {work_mib:.1f} MiB in 2 import directories (recipe cleanup removes expired ones)"
    )
    assert 1 <= work_mib < 1.5
    assert models_line.startswith(f"Whisper models {models}: 3.")
    assert mealie_line == "Mealie: not checked; set RECIPE_MEALIE_URL and RECIPE_MEALIE_TOKEN to include it."
    assert err == ""


def test_storage_before_any_import(cleanup_env, tmp_path, capsys):
    assert main(["storage"]) == 0
    assert capsys.readouterr().out.splitlines() == [
        f"Work root {tmp_path / 'cache' / 'recipe'}: 0.0 MiB in 0 import directories (recipe cleanup removes expired "
        "ones)",
        f"Whisper models {tmp_path / 'data' / 'recipe' / 'models'}: 0.0 MiB",
        "Mealie: not checked; set RECIPE_MEALIE_URL and RECIPE_MEALIE_TOKEN to include it.",
    ]


def test_storage_reports_configuration_errors(cleanup_env, capsys):
    cleanup_env["RECIPE_WORK_ROOT"] = "relative"
    assert main(["storage"]) == 1
    assert capsys.readouterr().err.startswith("recipe storage: RECIPE_WORK_ROOT must be an absolute path")



# Diagnostics log


def test_cleanup_and_storage_write_the_log(cleanup_env, tmp_path, capsys, state_home):
    import_dir(tmp_path / "cache" / "recipe", "20200101T000000Z")
    assert main(["cleanup", "--dry-run"]) == 0
    assert main(["storage"]) == 0
    text = (state_home / "recipe" / "importer.log").read_text()
    assert "Command started command=cleanup urls=0" in text
    assert ("Cleanup finished dry_run=True removed=0 expired=1 active=0 kept=0 skipped=0 failed=0") in text
    assert "Command finished command=storage status=0" in text
    assert str(tmp_path) not in text  # paths are not logged


def test_usage_errors_and_help_write_no_log(state_home):
    for argv in (["import"], ["--help"], ["cleanup", "extra"]):
        with pytest.raises(SystemExit):
            main(argv)
    assert main([]) == 2
    assert not state_home.exists()



# recipe storage: Mealie


@pytest.fixture
def storage_env(cleanup_env):
    cleanup_env |= {"RECIPE_MEALIE_URL": "http://mealie.test", "RECIPE_MEALIE_TOKEN": "storage-token-77"}
    return cleanup_env


def test_storage_reports_mealie_images_per_imported_recipe(storage_env, monkeypatch, capsys, state_home):
    recipes = [
        cli.mealie.StoredRecipe("Rice", "http://mealie.test/g/home/r/rice", 79_770),
        cli.mealie.StoredRecipe("Kakuni\nbraised pork", "http://mealie.test/g/home/r/kakuni", 225_280),
        cli.mealie.StoredRecipe("Soup", "http://mealie.test/g/home/r/soup", 0),
    ]
    calls = []
    monkeypatch.setattr(cli.mealie, "stored_images", lambda config: calls.append(config) or recipes)
    assert main(["storage"]) == 0
    out, err = capsys.readouterr()
    assert out.splitlines()[2:] == [
        "Mealie http://mealie.test: 0.3 MiB of images in 3 imported recipes, 99.3 KiB per recipe on average (recipe "
        "text in Mealie's database not included)",
        "   220.0 KiB  Kakuni braised pork  http://mealie.test/g/home/r/kakuni",  # largest first
        "    77.9 KiB  Rice  http://mealie.test/g/home/r/rice",
        "     0.0 KiB  Soup  http://mealie.test/g/home/r/soup",
    ]
    assert err == ""
    assert calls[0].mealie_token == "storage-token-77"
    assert "Storage mealie_recipes=3 image_bytes=305050" in (state_home / "recipe" / "importer.log").read_text()


def test_storage_without_imported_recipes(storage_env, monkeypatch, capsys):
    monkeypatch.setattr(cli.mealie, "stored_images", lambda config: [])
    assert main(["storage"]) == 0
    assert capsys.readouterr().out.splitlines()[2] == (
        "Mealie http://mealie.test: 0.0 MiB of images in 0 imported recipes (recipe text in Mealie's database not "
        "included)"
    )


def test_a_mealie_error_does_not_hide_the_local_storage(storage_env, monkeypatch, capsys):
    def unavailable(config):
        raise cli.mealie.MealieError(f"Cannot reach Mealie ({config.mealie_token}).")

    monkeypatch.setattr(cli.mealie, "stored_images", unavailable)
    assert main(["storage"]) == 1
    out, err = capsys.readouterr()
    assert [line.split(" ", 2)[:2] for line in out.splitlines()] == [["Work", "root"], ["Whisper", "models"]]
    assert err == "recipe storage: Cannot reach Mealie ([redacted]).\n"


def test_mealie_error_comes_after_the_local_lines_in_a_shared_output(tmp_path):
    env = {key: value for key, value in os.environ.items() if not key.startswith(("RECIPE_", "XDG_"))}
    env |= {f"XDG_{kind}_HOME": str(tmp_path / kind.lower()) for kind in ("CONFIG", "CACHE", "DATA", "STATE")}
    env |= {"RECIPE_MEALIE_URL": "http://127.0.0.1:9", "RECIPE_MEALIE_TOKEN": "closed-port-token"}  # nothing listens
    result = subprocess.run(
        [sys.executable, "-m", "importer", "storage"], env=env, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
        text=True, check=False,
    )
    lines = result.stdout.splitlines()
    assert result.returncode == 1
    assert [line.split(" ", 1)[0] for line in lines] == ["Work", "Whisper", "recipe"]
    assert lines[2].startswith("recipe storage: Cannot reach Mealie")


def test_ctrl_c_stops_cleanup_and_a_later_run_finishes(cleanup_env, tmp_path, capsys, monkeypatch):
    root = tmp_path / "cache" / "recipe"
    first = import_dir(root, "20200101T000000Z")
    second = import_dir(root, "20200102T000000Z")
    real_clean_up = cli.clean_up

    def interrupted(*args, **kwargs):
        results = real_clean_up(*args, **kwargs)
        yield next(results)
        raise KeyboardInterrupt

    monkeypatch.setattr(cli, "clean_up", interrupted)
    assert main(["cleanup"]) == 130
    assert capsys.readouterr() == (f"Removed: {first}\n", "recipe cleanup: interrupted.\n")
    assert not first.exists() and second.exists()
    monkeypatch.setattr(cli, "clean_up", real_clean_up)
    assert main(["cleanup"]) == 0
    assert capsys.readouterr().out == f"Removed: {second}\n"


# recipe doctor

TOOL_OUTPUT = {  # what each tool prints for its version
    "yt-dlp": "2025.11.12\n",
    "node": "v24.11.1\n",
    "ffmpeg": "ffmpeg version n8.0 Copyright (c) 2000-2025 the FFmpeg developers\nbuilt with gcc 15.2.1\n",
    "ffprobe": "ffprobe version n8.0 Copyright (c) 2007-2025 the FFmpeg developers\n",
}
MODEL_FILES = {"ggml-large-v3-turbo-q8_0.bin": b"whisper weights", "ggml-silero-v6.2.0.bin": b"vad weights"}
REAL_DOCTOR_OLLAMA = cli._doctor_ollama


@pytest.fixture
def doctor(monkeypatch, tmp_path, state_home):
    """``recipe doctor`` where every check passes: an isolated configuration, fake tools, small stand-ins for the
    Whisper models, and Ollama and Mealie behind mock transports. Tests change ``doctor`` to break one check."""
    from test_mealie import TOKEN, FakeMealie

    env_file = tmp_path / "config" / "recipe" / "importer.env"
    env_file.parent.mkdir(parents=True)
    env_file.write_text(f"RECIPE_MEALIE_URL=http://mealie.test\nRECIPE_MEALIE_TOKEN={TOKEN}\n")
    env_file.chmod(0o600)
    env = {
        "XDG_CONFIG_HOME": str(tmp_path / "config"),
        "XDG_CACHE_HOME": str(tmp_path / "cache"),
        "XDG_DATA_HOME": str(tmp_path / "data"),
        "RECIPE_OLLAMA_URL": "http://ollama.test:11434",
    }
    monkeypatch.setattr(cli, "load_config", lambda: load_config(env))
    (tmp_path / "cache" / "recipe").mkdir(parents=True)
    (tmp_path / "run").mkdir()
    monkeypatch.setenv("XDG_RUNTIME_DIR", str(tmp_path / "run"))

    state = SimpleNamespace(
        tmp=tmp_path, env=env, env_file=env_file, token=TOKEN, tools=dict(TOOL_OUTPUT), free=100 * 2**30,
        model_dir=tmp_path / "data" / "recipe" / "models", ollama_requests=[], mealie=FakeMealie(),
        ollama_version={"version": "0.40.18"}, ollama_tags={"models": [{"name": "gemma4:12b", "model": "gemma4:12b"}]},
        ollama_error=None,
    )

    def run(command, **options):
        assert options == {"capture_output": True, "text": True, "timeout": cli._DOCTOR_TIMEOUT, "check": True}
        if command[0] not in state.tools:
            raise FileNotFoundError(command[0])
        return subprocess.CompletedProcess(command, 0, state.tools[command[0]], "")

    monkeypatch.setattr(cli.subprocess, "run", run)
    monkeypatch.setattr(cli.shutil, "which", lambda name: f"/usr/bin/{name}" if name in state.tools else None)
    state.tools["whisper-cli"] = ""
    state.model_dir.mkdir(parents=True)
    for name, content in MODEL_FILES.items():
        (state.model_dir / name).write_bytes(content)
    for attribute in ("_WHISPER_MODEL", "_VAD_MODEL"):
        model = getattr(cli.transcript, attribute)
        content = MODEL_FILES[model.name]
        monkeypatch.setattr(cli.transcript, attribute, replace(
            model, size=len(content), sha256=hashlib.sha256(content).hexdigest(),
        ))
    monkeypatch.setattr(cli.workdir, "free_space", lambda path: state.free)

    def ollama(request):
        state.ollama_requests.append((request.method, request.url.path))
        if state.ollama_error is not None:
            raise state.ollama_error("refused", request=request)
        reply = {"/api/version": state.ollama_version, "/api/tags": state.ollama_tags}[request.url.path]
        return reply if isinstance(reply, httpx.Response) else httpx.Response(200, json=reply)

    monkeypatch.setattr(cli, "_doctor_ollama", partial(REAL_DOCTOR_OLLAMA, transport=httpx.MockTransport(ollama)))
    mealie = httpx.MockTransport(lambda request: state.mealie(request))
    for name in ("server_version", "importer_user"):
        monkeypatch.setattr(cli.mealie, name, partial(getattr(cli.mealie, name), transport=mealie))
    return state


def doctor_lines(state):
    """The lines of ``recipe doctor`` when every check passes."""
    tmp = state.tmp
    return {
        "Configuration": (
            f"OK    Configuration: {state.env_file}; limits 60 min of video, 512 MiB download, 60 frames, 2048 MiB "
            "temp disk, 10 step pictures; retention 7 days"
        ),
        "yt-dlp": "OK    yt-dlp: yt-dlp 2025.11.12, Node.js v24.11.1",
        "FFmpeg": "OK    FFmpeg: ffmpeg and ffprobe n8.0",
        "Whisper": f"OK    Whisper: whisper-cli at /usr/bin/whisper-cli; models verified in {state.model_dir}",
        "Ollama": "OK    Ollama: Ollama 0.40.18 at http://ollama.test:11434 has gemma4:12b",
        "GPU lock": f"OK    GPU lock: {tmp / 'run' / 'recipe-gpu.lock'}, free",
        "Work root": f"OK    Work root: {tmp / 'cache' / 'recipe'}: 100.00 GiB free",
        "Log": f"OK    Log: {tmp / 'state' / 'recipe' / 'importer.log'} (the first command creates it)",
        "Mealie": "OK    Mealie: http://mealie.test runs Mealie v3.31.0",
        "Mealie user": "OK    Mealie user: the token works; non-admin user in group home who may organize group data",
        "Inbox": "OK    Inbox: not configured (no RECIPE_INBOX_URL; token not set).",
    }


def test_doctor_passes_reading_only(doctor, capsys, state_home):
    assert main(["doctor"]) == 0
    out, err = capsys.readouterr()
    assert out.splitlines() == list(doctor_lines(doctor).values())
    assert err == ""
    assert doctor.ollama_requests == [("GET", "/api/version"), ("GET", "/api/tags")]
    assert doctor.mealie.requests == [("GET", "/api/app/about"), ("GET", "/api/users/self")]
    assert not state_home.exists()  # not even the log is written
    assert not (doctor.tmp / "run" / "recipe-gpu.lock").exists()
    assert doctor.token not in out


def unwritable(path):
    path.chmod(0o500)
    return path


DOCTOR_PROBLEMS = {  # id: (change to the passing setup, check, its line); {tmp}, {env_file}, {models} are filled in
    "invalid-setting": (
        lambda d: d.env.update(RECIPE_MAX_FRAMES="61"), "Configuration",
        "FAIL  Configuration: RECIPE_MAX_FRAMES must be a whole number of frames from 1 to 60. "
        "Dependent checks were skipped.",
    ),
    "env-file-readable-by-others": (
        lambda d: d.env_file.chmod(0o644), "Configuration",
        "WARN  Configuration: {env_file} can be read by other users and may hold tokens; run: chmod 600 "
        "{env_file}; limits 60 min of video, 512 MiB download, 60 frames, 2048 MiB temp disk, 10 step pictures; "
        "retention 7 days",
    ),
    "no-yt-dlp": (
        lambda d: d.tools.pop("yt-dlp"), "yt-dlp",
        "FAIL  yt-dlp: yt-dlp was not found or does not run; install the system yt-dlp package.",
    ),
    "no-node": (
        lambda d: d.tools.pop("node"), "yt-dlp",
        "FAIL  yt-dlp: yt-dlp 2025.11.12 needs Node.js for YouTube, which was not found or does not run; install the "
        "system Node.js package.",
    ),
    "no-ffprobe": (
        lambda d: d.tools.pop("ffprobe"), "FFmpeg",
        "FAIL  FFmpeg: ffprobe not found or not working; install the system ffmpeg package.",
    ),
    "no-whisper-cli": (
        lambda d: d.tools.pop("whisper-cli"), "Whisper",
        "FAIL  Whisper: whisper-cli was not found; install the system whisper-cpp and ggml-vulkan packages.",
    ),
    "model-not-verified": (
        lambda d: (d.model_dir / "ggml-silero-v6.2.0.bin").write_bytes(b"vad weightz"), "Whisper",
        "WARN  Whisper: whisper-cli at /usr/bin/whisper-cli, but ggml-silero-v6.2.0.bin not downloaded or not "
        "verified in {models}; the first import that needs Whisper downloads them (~0.9 GB).",
    ),
    "models-missing": (
        lambda d: [path.unlink() for path in d.model_dir.iterdir()], "Whisper",
        "WARN  Whisper: whisper-cli at /usr/bin/whisper-cli, but ggml-large-v3-turbo-q8_0.bin and "
        "ggml-silero-v6.2.0.bin not downloaded or not verified in {models}; the first import that needs Whisper "
        "downloads them (~0.9 GB).",
    ),
    "ollama-down": (
        lambda d: setattr(d, "ollama_error", httpx.ConnectError), "Ollama",
        "FAIL  Ollama: Cannot reach Ollama at http://ollama.test:11434 (ConnectError); start Ollama or check "
        "RECIPE_OLLAMA_URL.",
    ),
    "ollama-error": (
        lambda d: setattr(d, "ollama_tags", httpx.Response(500, json={"error": "boom"})), "Ollama",
        "FAIL  Ollama: Ollama at http://ollama.test:11434 returned HTTP 500 for /api/tags; check RECIPE_OLLAMA_URL.",
    ),
    "not-ollama": (
        lambda d: setattr(d, "ollama_tags", httpx.Response(200, text="<html>")), "Ollama",
        "FAIL  Ollama: http://ollama.test:11434 did not answer like Ollama; check RECIPE_OLLAMA_URL.",
    ),
    "model-not-pulled": (
        lambda d: d.ollama_tags.update(models=[{"name": "gemma4:e4b", "model": "gemma4:e4b"}]), "Ollama",
        "FAIL  Ollama: Ollama 0.40.18 at http://ollama.test:11434 does not have gemma4:12b (RECIPE_OLLAMA_MODEL); "
        "run: ollama pull gemma4:12b",
    ),
    "no-runtime-dir": (
        lambda d: os.environ.pop("XDG_RUNTIME_DIR"), "GPU lock",
        "FAIL  GPU lock: Set XDG_RUNTIME_DIR to locate the shared recipe GPU lock.",
    ),
    "runtime-dir-read-only": (
        lambda d: unwritable(d.tmp / "run"), "GPU lock",
        "FAIL  GPU lock: Cannot open {tmp}/run/recipe-gpu.lock; check the permissions of {tmp}/run (XDG_RUNTIME_DIR).",
    ),
    "work-root-read-only": (
        lambda d: unwritable(d.tmp / "cache" / "recipe"), "Work root",
        "FAIL  Work root: Cannot write to {tmp}/cache/recipe; fix its permissions or set RECIPE_WORK_ROOT.",
    ),
    "work-root-is-a-file": (
        lambda d: [(d.tmp / "cache" / "recipe").rmdir(), (d.tmp / "cache" / "recipe").write_text("")], "Work root",
        "FAIL  Work root: {tmp}/cache/recipe is not a directory; set RECIPE_WORK_ROOT to a directory.",
    ),
    "work-root-not-created-yet": (
        lambda d: (d.tmp / "cache" / "recipe").rmdir(), "Work root",
        "OK    Work root: {tmp}/cache/recipe (the first import creates it): 100.00 GiB free",
    ),
    "little-free-space": (
        lambda d: setattr(d, "free", 2047 * 2**20), "Work root",
        "WARN  Work root: {tmp}/cache/recipe: only 2047.0 MiB free, less than the 2048 MiB an import may need "
        "(RECIPE_MAX_TEMP_DISK_MB); free some space, or set RECIPE_WORK_ROOT to a larger disk.",
    ),
    "log-not-writable": (
        lambda d: unwritable(d.tmp), "Log",
        "WARN  Log: Cannot write {tmp}/state/recipe/importer.log; commands run without the log. Fix the permissions or "
        "set XDG_STATE_HOME.",
    ),
    "mealie-not-configured": (
        lambda d: d.env_file.write_text(""), "Mealie",
        "FAIL  Mealie: Missing configuration: RECIPE_MEALIE_URL, RECIPE_MEALIE_TOKEN. Set it in the environment or in "
        "the env file (template: importer.env.example).",
    ),
    "mealie-down": (
        lambda d: d.mealie.fail.update({("GET", "/api/app/about"): (503, {"detail": "unavailable"})}), "Mealie",
        "FAIL  Mealie: Mealie returned HTTP 503 when trying to read Mealie's version: unavailable.",
    ),
    "mealie-too-old": (
        lambda d: setattr(d.mealie, "version", "v3.30.2"), "Mealie",
        "FAIL  Mealie: http://mealie.test runs Mealie v3.30.2, older than v3.31.0, which fixed 21 security advisories; "
        "upgrade Mealie (deployment/README.md).",
    ),
    "mealie-newer": (
        lambda d: setattr(d.mealie, "version", "v3.32.0"), "Mealie",
        "WARN  Mealie: http://mealie.test runs Mealie v3.32.0, but the publisher was verified on v3.31 only "
        "(docs/FINDINGS.md §4); check the first imports in Mealie.",
    ),
    "mealie-v4": (
        lambda d: setattr(d.mealie, "version", "4.0.0"), "Mealie",
        "WARN  Mealie: http://mealie.test runs Mealie 4.0.0, but the publisher was verified on v3.31 only "
        "(docs/FINDINGS.md §4); check the first imports in Mealie.",
    ),
    "mealie-3.31-patch": (
        lambda d: setattr(d.mealie, "version", "3.31.4"), "Mealie",
        "OK    Mealie: http://mealie.test runs Mealie 3.31.4",
    ),
    "mealie-unreadable-version": (
        lambda d: setattr(d.mealie, "version", "nightly\n"), "Mealie",
        "WARN  Mealie: http://mealie.test runs Mealie 'nightly', a version the doctor cannot read; the publisher was "
        "verified on v3.31 only (docs/FINDINGS.md §4).",
    ),
    "token-rejected": (
        lambda d: d.mealie.fail.update({("GET", "/api/users/self"): (401, {"detail": f"bad {d.token}"})}),
        "Mealie user",
        "FAIL  Mealie user: Mealie rejected the API token (HTTP 401) when trying to read the importer's Mealie user; "
        "create a new token for the importer's user and set RECIPE_MEALIE_TOKEN.",
    ),
    "admin": (
        lambda d: setattr(d.mealie, "admin", True), "Mealie user",
        "WARN  Mealie user: the token works, but its user is an admin (use a dedicated non-admin importer user); see "
        "README.md.",
    ),
    "cannot-organize": (
        lambda d: setattr(d.mealie, "can_organize", False), "Mealie user",
        'FAIL  Mealie user: the token works, but its user may not "organize group data", so a publish that must '
        "create a unit or food fails; see README.md.",
    ),
    "admin-without-organize": (
        lambda d: vars(d.mealie).update(admin=True, can_organize=False), "Mealie user",
        'FAIL  Mealie user: the token works, but its user may not "organize group data", so a publish that must '
        "create a unit or food fails and is an admin (use a dedicated non-admin importer user); see README.md.",
    ),
}


@pytest.mark.parametrize("problem", DOCTOR_PROBLEMS)
def test_doctor_reports_each_problem_and_what_to_do(doctor, capsys, problem):
    change, check, line = DOCTOR_PROBLEMS[problem]
    expected = doctor_lines(doctor)
    change(doctor)
    expected[check] = line.format(tmp=doctor.tmp, env_file=doctor.env_file, models=doctor.model_dir)
    if problem in ("mealie-not-configured", "mealie-down"):  # Mealie did not answer: its user is not checked
        del expected["Mealie user"]
    if check == "Configuration" and line.startswith("FAIL"):  # the checks that need it are skipped
        for skipped in ("Ollama", "Work root", "Mealie", "Mealie user", "Inbox"):
            del expected[skipped]
        expected["Whisper"] = (
            "OK    Whisper: whisper-cli at /usr/bin/whisper-cli; its models need a valid configuration to be checked"
        )
    try:
        status = main(["doctor"])
    finally:
        for path in (doctor.tmp, doctor.tmp / "run", doctor.tmp / "cache" / "recipe"):
            if path.is_dir():
                path.chmod(0o700)
    out, err = capsys.readouterr()
    assert out.splitlines() == list(expected.values())
    assert status == int(line.startswith("FAIL"))
    assert doctor.token not in out + err


def test_doctor_sees_a_gpu_job_holding_the_lock(doctor, capsys):
    lock = doctor.tmp / "run" / "recipe-gpu.lock"
    with lock.open("a") as held:
        fcntl.flock(held, fcntl.LOCK_EX)
        assert main(["doctor"]) == 0
    expected = doctor_lines(doctor)
    expected["GPU lock"] = (
        f"WARN  GPU lock: {lock} is held by a running job, and an import waits until it is released; if no import or "
        "GPU job should be running, find the process that holds it."
    )
    assert capsys.readouterr().out.splitlines() == list(expected.values())
    assert main(["doctor"]) == 0  # released: free again
    assert capsys.readouterr().out.splitlines()[5] == f"OK    GPU lock: {lock}, free"
