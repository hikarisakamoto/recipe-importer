"""Command line entry point: the ``recipe`` command."""

from __future__ import annotations

import argparse
import contextlib
import logging
import math
import os
import re
import resource
import shlex
import shutil
import signal
import subprocess
import sys
import threading
from collections import Counter
from dataclasses import dataclass
from datetime import timedelta
from importlib.metadata import version
from pathlib import Path
from time import monotonic
from urllib.parse import urlsplit

import httpx
from pydantic import ValidationError

from importer import gpu, logs, mealie, media, recipe, sources, synthesis, transcript, workdir
from importer.config import (
    DEFAULT_RETENTION_DAYS,
    ENV_FILE_VAR,
    ENV_VARS,
    Config,
    ConfigError,
    load_config,
)
from importer.workdir import (
    COVER_FILE,
    RECIPE_FILE,
    Outcome,
    WorkDir,
    WorkDirError,
    clean_up,
    in_work_root,
    reopen_work_dir,
    work_dir,
)

DISTRIBUTION = "recipe-importer"
_LOG = logging.getLogger(__name__)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="recipe",
        description="Turn YouTube cooking videos into recipes in a self-hosted Mealie instance.",
        epilog=(
            f"Configuration: environment variables {', '.join(ENV_VARS.values())}, or the same keys in the env "
            f"file $XDG_CONFIG_HOME/recipe/importer.env (default ~/.config/recipe/importer.env; another file via "
            f"{ENV_FILE_VAR}). The environment wins over the file. See README.md."
        ),
    )
    parser.add_argument("--version", action="version", version=f"%(prog)s {version(DISTRIBUTION)}")
    commands = parser.add_subparsers(dest="command")
    import_parser = commands.add_parser(
        "import",
        help="Import YouTube cooking videos into Mealie, one at a time.",
        description=(
            "Import each URL in turn: the arguments first, then the --file lines. A video that Mealie already has a "
            "recipe for is skipped before anything is downloaded, with the link to that recipe. A failed import does "
            "not stop the others. With more than one URL, a summary on stdout lists each recipe link, skip or "
            "failure at the end, and the exit status is 1 if any import failed."
        ),
    )
    import_parser.add_argument("urls", nargs="*", metavar="URL", help="YouTube video URL")
    import_parser.add_argument(
        "--file", metavar="FILE",
        help="text file with one URL per line; blank lines and lines starting with # are skipped",
    )
    import_parser.add_argument("--keep-artifacts", action="store_true", help="Keep all import files for debugging.")
    import_parser.add_argument(
        "--force", action="store_true",
        help="Import even if Mealie has a recipe from this video: publish a new one next to it (the existing one is "
             "never changed or deleted). Skips the duplicate check, so it also works while that check cannot reach "
             "Mealie.",
    )
    import_parser.set_defaults(usage_error=import_parser.error)
    commands.add_parser("inbox", help="Run the home inbox worker once and import jobs that are due.")
    publish_parser = commands.add_parser(
        "publish",
        help="Publish a saved recipe.json to Mealie without inference, e.g. to retry a failed import.",
        description=(
            f"Publish a recipe.json that a failed import kept, with the {COVER_FILE} next to it as the cover. Nothing "
            "is downloaded, transcribed or inferred. A recipe.json in an import directory of the work root is held "
            "while publishing, and the directory is removed afterwards."
        ),
    )
    publish_parser.add_argument("recipe_file", metavar="RECIPE_JSON", help="path to the recipe.json")
    publish_parser.add_argument(
        "--keep-artifacts", action="store_true", help="Keep the import directory after publishing."
    )
    cleanup_parser = commands.add_parser(
        "cleanup",
        help="Remove expired import directories that no import is using.",
        description=(
            "Remove import directories in the work root (RECIPE_WORK_ROOT) older than RECIPE_RETENTION_DAYS "
            f"(default {DEFAULT_RETENTION_DAYS}; 0 removes every one no import is using). Directories of running "
            "imports and anything the importer did not create are left alone."
        ),
    )
    cleanup_parser.add_argument("--dry-run", action="store_true", help="List what would be removed; remove nothing.")
    commands.add_parser(
        "doctor",
        help="Check, read-only, everything an import needs, and say what to fix.",
        description=(
            "Check the configuration, yt-dlp and Node.js, FFmpeg, whisper-cli and its models, Ollama and the "
            "configured model, the GPU lock, the work root, the log location, Mealie and the optional inbox. One line per "
            "check: OK, WARN (works, but see the advice) or FAIL; the exit status is 1 if any check fails. Nothing is "
            "created, downloaded, pulled or loaded, and the log is not written; remote services are only read."
        ),
    )
    commands.add_parser(
        "storage",
        help="Show the disk space the importer uses here and in Mealie.",
        description=(
            "Show the disk space of the work root (RECIPE_WORK_ROOT) and of the downloaded Whisper models, then the "
            "image storage of each imported recipe in Mealie (read-only; skipped when Mealie is not configured)."
        ),
    )
    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    if args.command is None:
        parser.print_help(sys.stderr)
        return 2
    if args.command == "doctor":  # read-only: it does not even write the log
        return _run_doctor()
    urls = _import_urls(args) if args.command == "import" else []
    started = monotonic()
    # The diagnostics log (importer/logs.py) covers every command that does work; it never fails one.
    mealie_token, inbox_token = _configured_tokens()
    with logs.file_logging(token=mealie_token, inbox_token=inbox_token):
        if args.command != "inbox":
            _LOG.info("Command started command=%s urls=%d", args.command, len(urls))
        status = _run_command(args, urls)
        if args.command != "inbox":
            _LOG.info("Command finished command=%s status=%d elapsed_s=%.3f", args.command, status, monotonic() - started)
    return status


def _import_urls(args: argparse.Namespace) -> list[str]:
    """The URLs to import: the arguments, then the --file lines. Exits with a usage error if there are none."""
    urls = list(args.urls)
    if args.file is not None:
        try:
            urls += _read_url_file(Path(args.file))
        except (OSError, UnicodeDecodeError) as error:
            why = error.strerror if isinstance(error, OSError) else "not UTF-8 text"
            args.usage_error(f"cannot read --file {args.file}: {why or type(error).__name__}")
    if not urls:
        args.usage_error("give at least one URL, or a --file that lists one")
    return urls


def _run_command(args: argparse.Namespace, urls: list[str]) -> int:
    if args.command == "import":
        return _run_imports(urls, keep_artifacts=args.keep_artifacts, force=args.force)
    if args.command == "inbox":
        from importer import inbox

        return inbox.run()
    if args.command == "publish":
        return _run_publish(args.recipe_file, keep_artifacts=args.keep_artifacts)
    if args.command == "cleanup":
        return _run_cleanup(dry_run=args.dry_run)
    return _run_storage()


def _configured_tokens() -> tuple[str | None, str | None]:
    """Tokens for log redaction; the command itself reports configuration errors."""
    try:
        config = load_config()
    except ConfigError:
        return None, None
    return config.mealie_token, config.inbox_token


class _Terminated(Exception):
    """SIGTERM interrupted an operation."""


def _terminate(_signum: int, _frame: object) -> None:
    raise _Terminated("Interrupted by SIGTERM.")


class _RecipeFileError(Exception):
    """The recipe.json to publish cannot be read or is not a valid recipe."""


@dataclass(frozen=True)
class _ImportResult:
    status: int  # the exit status of this import alone: 0, 1, 130 (Ctrl-C) or 143 (SIGTERM)
    text: str  # the recipe URL (the existing one when skipped), or why the import failed
    skipped: bool = False  # Mealie already had a recipe from this video


def _read_url_file(path: Path) -> list[str]:
    lines = (line.strip() for line in path.read_text(encoding="utf-8-sig").splitlines())
    return [line for line in lines if line and not line.startswith("#")]


def _run_imports(urls: list[str], *, keep_artifacts: bool, force: bool = False) -> int:
    """Import ``urls`` one after another; one GPU runs one import at a time (docs/ARCHITECTURE.md §3).

    One URL prints its recipe URL, as always. Several print progress on stderr and a summary on stdout. A failed
    import does not stop the rest; Ctrl-C or SIGTERM stops the batch, and the summary lists what was not started.
    """
    if len(urls) == 1:
        result = _import(urls[0], keep_artifacts=keep_artifacts, force=force)
        if result.status == 0:
            print(result.text)
        return result.status
    results: list[_ImportResult] = []
    interrupted = None
    previous_handler = signal.signal(signal.SIGTERM, _terminate)  # also between imports
    try:
        for number, url in enumerate(urls, start=1):
            print(f"Importing {number}/{len(urls)}: {url}", file=sys.stderr)
            result = _import(url, keep_artifacts=keep_artifacts, force=force)
            results.append(result)
            if result.skipped:
                print(f"Skipped {number}/{len(urls)}: already in Mealie at {result.text}", file=sys.stderr)
            elif result.status == 0:
                print(f"Imported {number}/{len(urls)}: {result.text}", file=sys.stderr)
            elif result.status != 1:
                interrupted = result.status
                break
    except _Terminated:
        interrupted = 128 + signal.SIGTERM
    except KeyboardInterrupt:
        interrupted = 130
    finally:
        signal.signal(signal.SIGTERM, previous_handler)
    _print_summary(urls, results)
    if interrupted is not None:
        return interrupted
    return 1 if any(result.status for result in results) else 0


def _print_summary(urls: list[str], results: list[_ImportResult]) -> None:
    counts = {"imported": 0, "skipped": 0, "failed": 0, "not started": 0}
    for number, url in enumerate(urls, start=1):
        result = results[number - 1] if number <= len(results) else None
        if result is None:
            line, outcome = f"not started: {url}", "not started"
        elif result.skipped:
            line, outcome = f"skipped: {url} -> {result.text} (already in Mealie)", "skipped"
        elif result.status == 0:
            line, outcome = f"imported: {url} -> {result.text}", "imported"
        else:
            line, outcome = f"failed: {url} ({result.text})", "failed"
        counts[outcome] += 1
        print(f"{number}/{len(urls)} {line}")
    print(", ".join(f"{count} {outcome}" for outcome, count in counts.items() if count) + ".")


_SAMPLE_SECONDS = 0.5


class _Usage:
    """What one import uses (PROJECT.md §9, §18): wall time, peak VRAM, peak RAM and peak temp disk.

    A background thread samples VRAM and the import directory's size every ``_SAMPLE_SECONDS``. VRAM is the whole
    card's usage (``gpu.vram_used()``), so the report also gives the increase since the import started. RAM is the
    peak RSS from ``getrusage``: of the importer, and of its largest subprocess (yt-dlp, FFmpeg, whisper-cli); in a
    batch, both are peaks since the command started. Ollama's own RAM is not included (a separate service).
    """

    def __init__(self) -> None:
        self._started = monotonic()
        self._lock = threading.Lock()
        self._work_path: Path | None = None
        self._vram_start = self._vram_peak = gpu.vram_used()
        self._disk_peak = 0
        self._stop = threading.Event()
        self._thread = threading.Thread(target=self._sample_until_stopped, name="recipe-usage", daemon=True)
        self._thread.start()

    def watch(self, work_path: Path) -> None:
        """Also sample the size of the import directory from now on."""
        self._work_path = work_path
        self.sample()

    def sample(self) -> None:
        vram = gpu.vram_used()
        disk = workdir.disk_usage(self._work_path) if self._work_path is not None else 0
        with self._lock:
            if vram is not None and self._vram_peak is not None:
                self._vram_peak = max(self._vram_peak, vram)
            self._disk_peak = max(self._disk_peak, disk)

    def report(self) -> str:
        """Stop sampling and say what the import used."""
        self._stop.set()
        self._thread.join()
        seconds = monotonic() - self._started
        importer = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss * 1024  # KiB on Linux
        helpers = resource.getrusage(resource.RUSAGE_CHILDREN).ru_maxrss * 1024
        if self._vram_start is None:
            vram = "VRAM not measured (no amdgpu card)"
        else:
            vram = f"VRAM peak {_gib(self._vram_peak)} (+{_gib(self._vram_peak - self._vram_start)} since the start)"
        return (
            f"Resources: {seconds:.1f} s; {vram}; RAM peak {_mib(importer)} importer, {_mib(helpers)} largest "
            f"subprocess; temp disk peak {_mib(self._disk_peak)}."
        )

    def _sample_until_stopped(self) -> None:
        while not self._stop.wait(_SAMPLE_SECONDS):
            self.sample()


def _gib(size: int) -> str:
    return f"{size / 2**30:.2f} GiB"


def _mib(size: int) -> str:
    return f"{size / 2**20:.1f} MiB"


def _kib(size: float) -> str:
    return f"{size / 2**10:.1f} KiB"


class _Progress:
    """Write progress to stderr; redraw only the current stage on an interactive terminal."""

    def __init__(self) -> None:
        self._stream = sys.stderr
        self._live = self._stream.isatty() and os.environ.get("TERM") != "dumb"
        self._lock = threading.RLock()
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self._line_open = False
        self._stage = ""
        self._note: str | None = None
        self._started = 0.0

    def __enter__(self) -> _Progress:
        if self._live:
            self._thread = threading.Thread(target=self._refresh, name="recipe-progress", daemon=True)
            self._thread.start()
        return self

    def __exit__(self, *exc: object) -> None:
        self.close()

    def stage(self, number: int | None, text: str, note: str | None = None) -> None:
        with self._lock:
            if self._stop.is_set():
                return
            self._end_line()
            self._stage = text if number is None else f"[{number}/5] {text}"
            self._note = note
            self._started = monotonic()
            self._draw()

    def note(self, text: str) -> None:
        with self._lock:
            if self._stop.is_set() or text == self._note:
                return
            self._note = text
            self._draw()

    def message(self, text: str) -> None:
        with self._lock:
            if not self._stop.is_set():
                self._end_line()
                print(text, file=self._stream, flush=True)

    def close(self) -> None:
        with self._lock:
            if self._stop.is_set():
                return
            self._stop.set()
            self._end_line()
        if self._thread is not None:
            self._thread.join(timeout=1)

    def _end_line(self) -> None:
        if self._line_open:
            # Use the final elapsed time even if a stage ends between refreshes.
            self._draw()
            print(file=self._stream, flush=True)
            self._line_open = False

    def _draw(self) -> None:
        line = f"{self._stage}: {self._note}" if self._note else self._stage
        if self._live:
            minutes, seconds = divmod(int(monotonic() - self._started), 60)
            line += f"  {minutes}:{seconds:02d}"
            width = max(0, shutil.get_terminal_size().columns - 1)
            print(f"\r{line[:width]}\x1b[K", end="", file=self._stream, flush=True)
            self._line_open = True
        else:
            print(line, file=self._stream, flush=True)

    def _refresh(self) -> None:
        while not self._stop.wait(1):
            with self._lock:
                if self._line_open and not self._stop.is_set():
                    self._draw()


def _import(input_url: str, *, keep_artifacts: bool, force: bool = False) -> _ImportResult:
    """Import one URL, reporting failures, warnings, kept artifacts and resource use on stderr.

    Unless ``force``, a video that Mealie already has a recipe from is skipped before anything is downloaded; a
    lookup that fails fails the import rather than risk a duplicate. Failures are returned, not raised.
    """
    usage = _Usage()
    config = None
    work = None
    recipe_url = None
    previous_handler = signal.signal(signal.SIGTERM, _terminate)
    try:
        with _Progress() as progress:
            explicit_short = False
            with contextlib.suppress(ValueError):  # canonicalise_url reports malformed URLs below.
                explicit_short = urlsplit(input_url).path.startswith("/shorts/")
            url = sources.canonicalise_url(input_url)
            video_id = url.rsplit("=", 1)[1]
            _LOG.info("Import started video_id=%s", video_id)
            config = load_config()
            config.require("mealie_url", "mealie_token")
            if not force:
                progress.stage(None, "Checking Mealie for a recipe from this video")
                if existing := _existing_recipes(url, config):
                    _LOG.info("Import skipped existing=%d", len(existing))
                    more = f" and {len(existing) - 1} more" if len(existing) > 1 else ""
                    display_url = _display(existing[0], config)
                    progress.message(f"recipe import: already in Mealie: {display_url}{more} (--force imports it again).")
                    return _ImportResult(0, existing[0], skipped=True)
            with work_dir(config.work_root, video_id, keep_artifacts=keep_artifacts) as work:
                usage.watch(work.path)
                try:
                    recipe_url = _publish_import(
                        url, video_id, config, work, keep_artifacts=keep_artifacts, progress=progress,
                        explicit_short=explicit_short,
                    )
                finally:
                    usage.sample()  # before cleanup removes the files
    except (
        ConfigError, sources.SourceError, transcript.TranscriptError, media.MediaError, synthesis.SynthesisError,
        recipe.RecipeValidationError, ValidationError, mealie.MealieError, WorkDirError, _Terminated,
    ) as error:
        return _ImportResult(_status(error), _report("import", error, config, recipe_url))
    except KeyboardInterrupt:
        _LOG.info("Import interrupted")
        print("recipe import: interrupted.", file=sys.stderr)
        return _ImportResult(130, "interrupted.")
    finally:
        signal.signal(signal.SIGTERM, previous_handler)
        if work is not None and work.path.exists():
            print(f"Kept import artifacts at {_display(str(work.path), config)}", file=sys.stderr)
            if recipe_url is None and work.recipe_file.is_file():
                command = f"recipe publish {shlex.quote(str(work.recipe_file))}"
                if keep_artifacts:
                    command += " --keep-artifacts"
                print(f"Retry publishing without inference: {_display(command, config)}", file=sys.stderr)
        report = usage.report()
        _LOG.info("Import %s", report)
        print(report, file=sys.stderr)
    _LOG.info("Import succeeded")
    return _ImportResult(0, _display(recipe_url, config))


def _existing_recipes(url: str, config: Config) -> list[str]:
    """Links of the recipes in Mealie from the video ``url`` (canonical); raises MealieError if Mealie cannot say."""
    try:
        return mealie.find_existing(url, config=config)
    except mealie.MealieError as error:
        error.add_note("The duplicate check needs Mealie; --force imports without it.")
        raise


def _run_publish(recipe_file: str, *, keep_artifacts: bool) -> int:
    config = None
    recipe_url = None
    previous_handler = signal.signal(signal.SIGTERM, _terminate)
    try:
        config = load_config()
        config.require("mealie_url", "mealie_token")
        path = Path(os.path.abspath(recipe_file))
        with _retained(path, config, keep_artifacts=keep_artifacts):
            validated = _read_recipe(path)
            _LOG.info("Publish started video_id=%s", validated.source.video_id)
            cover = path.with_name(COVER_FILE)
            if not cover.is_file():
                print(f"recipe publish: warning: no {COVER_FILE} next to {_display(str(path), config)}; publishing "
                      "without a cover.", file=sys.stderr)
                cover = None
            step_images = workdir.step_images(path.parent)  # the pictures a failed import kept next to recipe.json
            recipe_url = mealie.publish(validated, cover=cover, step_images=step_images, config=config)
    except (ConfigError, _RecipeFileError, mealie.MealieError, WorkDirError, _Terminated) as error:
        _report("publish", error, config, recipe_url)
        return _status(error)
    except KeyboardInterrupt:
        _LOG.info("Publish interrupted")
        print("recipe publish: interrupted.", file=sys.stderr)
        return 130
    finally:
        signal.signal(signal.SIGTERM, previous_handler)
    _LOG.info("Publish succeeded")
    print(_display(recipe_url, config))
    return 0


def _retained(path: Path, config: Config, *, keep_artifacts: bool) -> contextlib.AbstractContextManager:
    """Hold the import directory of a recipe.json in the work root while publishing it (``reopen_work_dir()``).

    A file elsewhere is published as it is, and nothing is removed.
    """
    if not in_work_root(path.parent, config.work_root):
        return contextlib.nullcontext()
    if path.name != RECIPE_FILE:
        raise WorkDirError(f"Refusing {path}: only the {RECIPE_FILE} of an import directory can be published from "
                           "the work root.")
    return reopen_work_dir(path.parent, config.work_root, keep_artifacts=keep_artifacts)


def _read_recipe(path: Path) -> recipe.Recipe:
    try:
        return recipe.Recipe.model_validate_json(path.read_bytes())
    except OSError as error:
        raise _RecipeFileError(f"Cannot read {path}: {error.strerror or type(error).__name__}.") from None
    except ValidationError as error:
        problems = "; ".join(
            f"{'.'.join(map(str, problem['loc'])) or 'top level'}: {problem['msg']}" for problem in error.errors()[:3]
        )
        more = error.error_count() - 3
        raise _RecipeFileError(
            f"{path} is not a valid recipe: {problems}{f' (and {more} more)' if more > 0 else ''}."
        ) from None


def _report(command: str, error: Exception, config: Config | None, recipe_url: str | None) -> str:
    """Print why ``recipe <command>`` failed on stderr, and return that text."""
    detail = str(error)
    if isinstance(error, ValidationError):
        detail = "Recipe validation failed; flag the import for manual review."
    elif isinstance(error, WorkDirError) and recipe_url is not None:
        detail = f"Recipe published at {recipe_url}, but cleanup failed: {detail}"
    detail = _display(" ".join((detail, *getattr(error, "__notes__", ()))), config)
    _LOG.info("%s failed cause=%s", command.capitalize(), type(error).__name__)  # never the message (logs.py)
    print(f"recipe {command}: {detail}", file=sys.stderr)
    return detail


def _status(error: Exception) -> int:
    return 128 + signal.SIGTERM if isinstance(error, _Terminated) else 1


def _run_cleanup(*, dry_run: bool) -> int:
    """List every import directory in the work root and what happened to it; fail if a removal failed."""
    outcomes: Counter[Outcome] = Counter()
    try:
        config = load_config()
        retention = timedelta(days=config.retention_days)
        for result in clean_up(config.work_root, retention=retention, dry_run=dry_run):
            outcomes[result.outcome] += 1
            if result.outcome in (Outcome.SKIPPED, Outcome.FAILED):
                print(f"recipe cleanup: {result.reason}", file=sys.stderr)
            elif result.outcome is Outcome.KEPT:
                print(f"Kept until {result.created + retention:%Y-%m-%d %H:%M} UTC: {result.path}")
            else:
                print(f"{_CLEANUP_LABELS[result.outcome]}: {result.path}")
    except (ConfigError, WorkDirError) as error:
        print(f"recipe cleanup: {error}", file=sys.stderr)
        return 1
    except KeyboardInterrupt:
        print("recipe cleanup: interrupted.", file=sys.stderr)
        return 130
    finally:
        counts = " ".join(f"{outcome}={outcomes[outcome]}" for outcome in Outcome)
        _LOG.info("Cleanup finished dry_run=%s %s", dry_run, counts)
    failures = outcomes[Outcome.FAILED]
    if not outcomes:
        print(f"No import directories in {config.work_root}.")
    if failures:
        print(f"recipe cleanup: {failures} expired import director{'ies' if failures > 1 else 'y'} could not be "
              "removed.", file=sys.stderr)
        return 1
    return 0


def _run_storage() -> int:
    """Print the disk space in use: retained import directories, the Whisper models, then Mealie's images.

    The local lines come first, so a Mealie error (on stderr, exit status 1) never hides them.
    """
    try:
        config = load_config()
    except ConfigError as error:
        print(f"recipe storage: {error}", file=sys.stderr)
        return 1
    root = config.work_root
    count = sum(1 for path in root.glob(f"{workdir.DIR_PREFIX}*") if path.is_dir() and not path.is_symlink())
    print(
        f"Work root {root}: {_mib(workdir.disk_usage(root))} in {count} import "
        f"director{'y' if count == 1 else 'ies'} (recipe cleanup removes expired ones)"
    )
    print(f"Whisper models {config.whisper_model_dir}: {_mib(workdir.disk_usage(config.whisper_model_dir))}")
    if config.mealie_url is None or config.mealie_token is None:
        print("Mealie: not checked; set RECIPE_MEALIE_URL and RECIPE_MEALIE_TOKEN to include it.")
        return 0
    try:
        recipes = mealie.stored_images(config)
    except mealie.MealieError as error:
        sys.stdout.flush()  # the local lines first, also when stdout is a pipe or file shared with stderr
        print(f"recipe storage: {_display(str(error), config)}", file=sys.stderr)
        return 1
    total = sum(stored.image_bytes for stored in recipes)
    _LOG.info("Storage mealie_recipes=%d image_bytes=%d", len(recipes), total)
    average = f", {_kib(total / len(recipes))} per recipe on average" if recipes else ""
    print(
        f"Mealie {config.mealie_url}: {_mib(total)} of images in {len(recipes)} imported "
        f"recipe{'' if len(recipes) == 1 else 's'}{average} (recipe text in Mealie's database not included)"
    )
    for stored in sorted(recipes, key=lambda stored: -stored.image_bytes):
        print(f"  {_kib(stored.image_bytes):>10}  {_display(stored.name, config)}  {stored.url}")
    return 0


_DOCTOR_TIMEOUT = 10  # seconds for each tool or HTTP check


def _run_doctor() -> int:
    """Check, read-only, what an import needs (PROJECT.md §13): one line each, and 1 if any check fails.

    Nothing is created, downloaded, pulled or loaded. Remote services receive only GET requests.
    """
    failed = False

    def report(name: str, status: str, detail: str) -> None:
        nonlocal failed
        failed |= status == "FAIL"
        print(f"{status:<4}  {name}: {detail}", flush=True)

    try:
        config = load_config()
    except ConfigError as error:
        config = None
        report("Configuration", "FAIL", f"{str(error).rstrip('.')}. Dependent checks were skipped.")
    else:
        report("Configuration", *_doctor_config(config))
    report("yt-dlp", *_doctor_ytdlp())
    report("FFmpeg", *_doctor_ffmpeg())
    report("Whisper", *_doctor_whisper(None if config is None else config.whisper_model_dir))
    if config is not None:
        report("Ollama", *_doctor_ollama(config))
    report("GPU lock", *_doctor_gpu_lock())
    if config is not None:
        report("Work root", *_doctor_work_root(config))
    report("Log", *_doctor_log())
    if config is not None:
        for line in _doctor_mealie(config):
            report(*line)
        report("Inbox", *_doctor_inbox(config))
    return int(failed)


def _doctor_config(config: Config) -> tuple[str, str]:
    settings = (
        f"limits {config.max_video_minutes} min of video, {config.max_download_mb} MiB download, {config.max_frames} "
        f"frames, {config.max_temp_disk_mb} MiB temp disk, {config.max_step_images} step pictures; retention "
        f"{config.retention_days} days"
    )
    try:
        mode = config.env_file.stat().st_mode
    except OSError:
        return "OK", f"no env file at {config.env_file}, so the environment and defaults only; {settings}"
    if mode & 0o077:
        return "WARN", (
            f"{config.env_file} can be read by other users and may hold tokens; run: chmod 600 "
            f"{shlex.quote(str(config.env_file))}; {settings}"
        )
    return "OK", f"{config.env_file}; {settings}"


def _doctor_ytdlp() -> tuple[str, str]:
    ytdlp = _tool_version("yt-dlp", "--version")
    if ytdlp is None:
        return "FAIL", "yt-dlp was not found or does not run; install the system yt-dlp package."
    node = _tool_version("node", "--version")
    if node is None:
        return "FAIL", (
            f"yt-dlp {ytdlp} needs Node.js for YouTube, which was not found or does not run; install the system "
            "Node.js package."
        )
    return "OK", f"yt-dlp {ytdlp}, Node.js {node}"


def _doctor_ffmpeg() -> tuple[str, str]:
    versions = {tool: _tool_version(tool, "-version") for tool in ("ffmpeg", "ffprobe")}
    if missing := [tool for tool, line in versions.items() if line is None]:
        return "FAIL", f"{' and '.join(missing)} not found or not working; install the system ffmpeg package."
    words = versions["ffmpeg"].split()  # "ffmpeg version 8.0 Copyright ..."
    return "OK", f"ffmpeg and ffprobe {words[2] if len(words) > 2 else versions['ffmpeg']}"


def _doctor_whisper(model_dir: Path | None) -> tuple[str, str]:
    whisper_cli = shutil.which("whisper-cli")
    if whisper_cli is None:
        return "FAIL", "whisper-cli was not found; install the system whisper-cpp and ggml-vulkan packages."
    if model_dir is None:
        return "OK", f"whisper-cli at {whisper_cli}; its models need a valid configuration to be checked"
    if missing := transcript.unverified_whisper_models(model_dir):
        return "WARN", (
            f"whisper-cli at {whisper_cli}, but {' and '.join(missing)} not downloaded or not verified in {model_dir}; "
            "the first import that needs Whisper downloads them (~0.9 GB)."
        )
    return "OK", f"whisper-cli at {whisper_cli}; models verified in {model_dir}"


def _doctor_ollama(config: Config, *, transport: httpx.BaseTransport | None = None) -> tuple[str, str]:
    url, model = config.ollama_url, config.ollama_model
    try:
        with httpx.Client(base_url=url, timeout=_DOCTOR_TIMEOUT, transport=transport) as client:
            version = client.get("/api/version").raise_for_status().json().get("version")
            models = client.get("/api/tags").raise_for_status().json().get("models")
    except httpx.HTTPStatusError as error:
        return "FAIL", (
            f"Ollama at {url} returned HTTP {error.response.status_code} for {error.request.url.path}; check "
            "RECIPE_OLLAMA_URL."
        )
    except httpx.HTTPError as error:
        return "FAIL", (
            f"Cannot reach Ollama at {url} ({type(error).__name__}); start Ollama or check RECIPE_OLLAMA_URL."
        )
    except (ValueError, AttributeError):
        models = None
    if not isinstance(models, list):
        return "FAIL", f"{url} did not answer like Ollama; check RECIPE_OLLAMA_URL."
    names = {
        synthesis._with_tag(entry[key])  # Ollama's own naming: a name without a tag means :latest
        for entry in models if isinstance(entry, dict)
        for key in ("name", "model") if isinstance(entry.get(key), str)
    }
    running = f"Ollama {version}" if isinstance(version, str) else "Ollama"
    if synthesis._with_tag(model) not in names:
        return "FAIL", f"{running} at {url} does not have {model} (RECIPE_OLLAMA_MODEL); run: ollama pull {model}"
    return "OK", f"{running} at {url} has {model}"


def _doctor_gpu_lock() -> tuple[str, str]:
    try:
        path = gpu.lock_path()
    except gpu.GpuLockError as error:
        return "FAIL", str(error)
    try:
        usable = os.access(path, os.R_OK | os.W_OK) if path.exists() else os.access(path.parent, os.W_OK | os.X_OK)
        held = usable and gpu.lock_held(path)
    except OSError:
        usable = held = False
    if not usable:
        return "FAIL", f"Cannot open {path}; check the permissions of {path.parent} (XDG_RUNTIME_DIR)."
    if held:
        return "WARN", (
            f"{path} is held by a running job, and an import waits until it is released; if no import or GPU job "
            "should be running, find the process that holds it."
        )
    return "OK", f"{path}, free"


def _doctor_work_root(config: Config) -> tuple[str, str]:
    root = config.work_root
    try:
        existing = next(path for path in (root, *root.parents) if path.exists())
        if not existing.is_dir():
            return "FAIL", f"{existing} is not a directory; set RECIPE_WORK_ROOT to a directory."
        if not os.access(existing, os.W_OK | os.X_OK):
            return "FAIL", f"Cannot write to {existing}; fix its permissions or set RECIPE_WORK_ROOT."
        free = workdir.free_space(existing)
    except WorkDirError as error:
        return "FAIL", str(error)
    except OSError as error:
        return "FAIL", f"Cannot check the work root {root} ({error.strerror or type(error).__name__})."
    where = str(root) if existing == root else f"{root} (the first import creates it)"
    if free < config.max_temp_disk_mb * 2**20:
        return "WARN", (
            f"{where}: only {_mib(free)} free, less than the {config.max_temp_disk_mb} MiB an import may need "
            "(RECIPE_MAX_TEMP_DISK_MB); free some space, or set RECIPE_WORK_ROOT to a larger disk."
        )
    return "OK", f"{where}: {_gib(free)} free"


def _doctor_log() -> tuple[str, str]:
    path = logs.log_path()
    try:
        existing = next(directory for directory in path.parents if directory.exists())
        writable = existing.is_dir() and os.access(existing, os.W_OK | os.X_OK) and (
            not path.exists() or os.access(path, os.W_OK)
        )
    except OSError:
        writable = False
    if not writable:
        return "WARN", f"Cannot write {path}; commands run without the log. Fix the permissions or set XDG_STATE_HOME."
    return "OK", str(path) if path.exists() else f"{path} (the first command creates it)"


def _doctor_mealie(config: Config) -> list[tuple[str, str, str]]:
    """The Mealie version line, then the token's user; the second only if Mealie answered."""
    try:
        config.require("mealie_url", "mealie_token")
        version = mealie.server_version(config)
    except (ConfigError, mealie.MealieError) as error:
        return [("Mealie", "FAIL", _display(str(error), config))]
    lines = [("Mealie", *_mealie_version(config.mealie_url, version))]
    try:
        user = mealie.importer_user(config)
    except mealie.MealieError as error:
        return [*lines, ("Mealie user", "FAIL", _display(str(error), config))]
    problems = []
    if not user.can_organize:
        problems.append('may not "organize group data", so a publish that must create a unit or food fails')
    if user.admin:
        problems.append("is an admin (use a dedicated non-admin importer user)")
    if problems:
        return [*lines, (
            "Mealie user", "WARN" if user.can_organize else "FAIL",
            f"the token works, but its user {' and '.join(problems)}; see README.md.",
        )]
    detail = f"the token works; non-admin user in group {user.group} who may organize group data"
    return [*lines, ("Mealie user", "OK", detail)]


def _mealie_version(url: str, version: str) -> tuple[str, str]:
    match = re.fullmatch(r"v?([0-9]+)\.([0-9]+)\.([0-9]+)", version)
    if match is None:
        return "WARN", (
            f"{url} runs Mealie {version[:40]!r}, a version the doctor cannot read; the publisher was verified on "
            "v3.31 only (docs/FINDINGS.md §4)."
        )
    number = tuple(int(part) for part in match.groups())
    if number < mealie.MINIMUM_VERSION:
        return "FAIL", (
            f"{url} runs Mealie {version}, older than v3.31.0, which fixed 21 security advisories; upgrade Mealie "
            "(deployment/README.md)."
        )
    if number[:2] != mealie.VERIFIED_VERSION:
        return "WARN", (
            f"{url} runs Mealie {version}, but the publisher was verified on v3.31 only (docs/FINDINGS.md §4); check "
            "the first imports in Mealie."
        )
    return "OK", f"{url} runs Mealie {version}"


def _doctor_inbox(config: Config) -> tuple[str, str]:
    from importer import inbox

    token = "token set" if config.inbox_token else "token not set"
    if not config.inbox_url:
        return "WARN" if config.inbox_token else "OK", f"not configured (no RECIPE_INBOX_URL; {token})."
    if not inbox.healthy(config.inbox_url, config.tls_verify()):
        return "FAIL", f"cannot reach GET /healthz (check RECIPE_INBOX_URL; {token})."
    if not config.inbox_token:
        return "WARN", "reachable, but token not set (RECIPE_INBOX_TOKEN)."
    return "OK", "reachable, token set."


def _tool_version(*command: str) -> str | None:
    """The first line a tool prints for its version, or None if it is missing, fails or prints nothing."""
    try:
        result = subprocess.run(command, capture_output=True, text=True, timeout=_DOCTOR_TIMEOUT, check=True)
    except (OSError, subprocess.SubprocessError):
        return None
    lines = result.stdout.strip().splitlines()
    return lines[0].strip() if lines else None


_CLEANUP_LABELS = {
    Outcome.REMOVED: "Removed",
    Outcome.EXPIRED: "Would remove",
    Outcome.ACTIVE: "In use by a running import or publish",
}


def _display(text: str, config: Config | None) -> str:
    if config is not None:
        text = logs.redact_tokens(text, config.mealie_token, config.inbox_token)
    return " ".join(text.splitlines())


def _publish_import(
    url: str, video_id: str, config: Config, work: WorkDir, *, keep_artifacts: bool, progress: _Progress,
    explicit_short: bool,
) -> str:
    limits = sources.Limits(
        max_duration_seconds=config.max_video_minutes * 60, max_download_bytes=config.max_download_mb * 2**20,
    )
    progress.stage(1, "Reading the video details from YouTube")
    metadata = sources.fetch_metadata(url, work.path, limits=limits)
    estimate = _check_temp_disk(metadata, config, work.path)
    progress.stage(2, f"Downloading the video (about {estimate / 2**20:.0f} MiB)")
    video = sources.download_video(url, work.path, limits=limits)
    progress.stage(3, "Getting the transcript")
    description = _metadata_text(metadata, "description")
    creator_comments = ()
    if explicit_short or not (description or "").strip():
        progress.note("reading the creator's comments")
        creator_comments = sources.fetch_creator_comments(metadata)
    primary, captions, notices = _transcripts(
        url, metadata, video, config, work.path, keep_artifacts=keep_artifacts, progress=progress,
    )
    for notice in notices:
        progress.message(f"recipe import: warning: {_display(notice, config)}")

    progress.stage(4, "Writing the recipe with Ollama", "extracting the frames")
    frames = media.extract_frames(
        video, work.path / "frames", longest_edge=media.READ_EDGE, allow_upscale=True, max_frames=config.max_frames,
        interval_seconds=media.frame_interval(metadata.get("duration")),
    )
    result = synthesis.synthesize(
        transcript=primary, captions=captions, title=_metadata_text(metadata, "title"),
        description=description, frames=frames, ollama_url=config.ollama_url,
        model=config.ollama_model, progress=progress.note, creator_comments=creator_comments,
    )
    draft = result.draft
    if warnings := [warning for warning in (primary.language_warning, *notices, *result.caption_warnings) if warning]:
        draft = draft.model_copy(update={"warnings": [*draft.warnings, *warnings]})
    validated = recipe.validate_draft(
        draft,
        source=recipe.Source(type="youtube", videoId=video_id, url=url, channel=_metadata_text(metadata, "channel")),
        provenance=recipe.Provenance(
            transcript=primary.provenance if primary.segments else "none",
            transcriptLanguage=primary.language if primary.segments else None,
            creatorComments=result.creator_comments,
        ),
        duration_seconds=metadata["duration"],
        marker_seconds=result.marker_seconds,
        frame_seconds=result.frame_seconds,
        non_recipe_frame_seconds=result.non_recipe_frame_seconds,
        sent_evidence=result.sent_evidence,
    )
    _write_recipe(work.recipe_file, validated)
    progress.stage(5, "Publishing to Mealie", "preparing the cover and step pictures")
    # A model-selected cover needs no thumbnail. If the model gave no valid cover,
    # a suitable upright still is better than a landscape thumbnail with baked-in side panels.
    cover_timestamp = validated.cover_image_timestamp_seconds
    thumbnail = _thumbnail(url, work.path) if cover_timestamp is None else None
    if cover_timestamp is None and sources.is_portrait(metadata):
        fallback = max(
            (frame for frame in result.observations if not frame.non_recipe and frame.cover_suitability > 0
             and 0 <= frame.timestamp_seconds <= metadata["duration"]),
            key=lambda frame: (frame.shows_finished_dish, frame.cover_suitability, -frame.timestamp_seconds),
            default=None,
        )
        if fallback is not None and (thumbnail is None or media.is_landscape_thumbnail(thumbnail)):
            cover_timestamp = fallback.timestamp_seconds
            thumbnail = None
    cover = media.write_cover(
        work.cover_file, video=video, frames=frames, cover_timestamp=cover_timestamp, thumbnail=thumbnail,
    )
    # Pictures only for steps where they add something (PROJECT.md §10): see media.select_step_frames().
    chosen = media.select_step_frames(
        frames, [step.image_timestamp_seconds for step in validated.steps], cover_timestamp=cover_timestamp,
        limit=config.max_step_images,
    )
    step_images = media.write_step_images(work.path, video=video, chosen=chosen)  # kept for a retry, like the cover
    items = ["the recipe"]
    if cover is not None:
        items.append("the cover")
    if step_images:
        count = len(step_images)
        items.append(f"{count} step picture{'s' if count != 1 else ''}")
    detail = ", ".join(items[:-1]) + " and " + items[-1] if len(items) > 1 else items[0]
    progress.note(f"uploading {detail}")
    return mealie.publish(validated, cover=cover, step_images=step_images, config=config)


# Besides the download: 16 kHz mono 16-bit WAV for Whisper (32,000 bytes per second), and room for the frames,
# captions, metadata, thumbnail, cover and recipe.json (the whole V1 work directory, video included, peaked at
# 63 MiB: FINDINGS.md, Phase 1 end-to-end).
_WAV_BYTES_PER_SECOND = 32_000
_OTHER_FILES_BYTES = 64 * 2**20


def _check_temp_disk(metadata: dict, config: Config, work_path: Path) -> int:
    """Refuse a video whose import would need more temporary disk than RECIPE_MAX_TEMP_DISK_MB or is free.

    The estimate is the work directory's peak: yt-dlp keeps the two streams next to the merged MP4 until it has
    written it (twice the download), then the WAV and the other files come on top. Return the download estimate.
    """
    estimate = sources.download_estimate(metadata)
    need = 2 * estimate + math.ceil(metadata["duration"] * _WAV_BYTES_PER_SECOND) + _OTHER_FILES_BYTES
    limit = config.max_temp_disk_mb * 2**20
    if need > limit:
        raise WorkDirError(
            f"The import would need about {_mib(need)} of temporary disk space, more than the {_mib(limit)} "
            "RECIPE_MAX_TEMP_DISK_MB allows; use a shorter or smaller video."
        )
    free = workdir.free_space(work_path)
    if need > free:
        raise WorkDirError(
            f"Not enough free disk space for the import: it needs about {_mib(need)}, and {_mib(free)} is free in "
            f"{config.work_root}. Free some space, or set RECIPE_WORK_ROOT to a larger disk."
        )
    return estimate


def _transcripts(
    url: str, metadata: dict, video: Path, config: Config, work_path: Path, *, keep_artifacts: bool,
    progress: _Progress,
) -> tuple[transcript.Transcript, transcript.Transcript | None, list[str]]:
    """The transcript, the captions that cross-check it, and warnings about the transcript (ADR 0005).

    Manual subtitles are the transcript when present. When they cannot be downloaded or read, or have no spoken lines
    (only sound tags such as [Music]), a warning names the cause and the import goes on as if there were none. Without
    them Whisper is the transcript, cross-checked by the matching original automatic captions. These are optional: a
    failed download or parse only leaves them out, and so does a Whisper result in another language (a cross-check
    compares like with like). Non-empty matching original captions also allow a metadata-language decode when VAD
    found speech but neither language probe was confident. Only when Whisper is unavailable (whisper-cli not
    installed, models that cannot be obtained or verified) do the captions become the transcript, with a warning;
    without them, and after any other Whisper failure, the import fails. When Whisper hears no speech but the
    captions have some, Whisper's result stands and the warning says so.
    """
    track = transcript.select_caption_track(metadata)
    subtitles_failed = None  # why the manual subtitles could not be used
    if track is not None and track.provenance == "manual-subtitles":
        progress.note("reading the manual subtitles")
        try:
            subtitles = transcript.caption_transcript(url, track, work_path)
        except (sources.SourceError, transcript.TranscriptError) as error:
            cause, subtitles_failed = type(error).__name__, str(error)
        else:
            if subtitles.segments:
                return subtitles, None, []
            cause, subtitles_failed = "no-spoken-lines", (
                "The subtitle track has no spoken lines, only sound tags such as [Music] or nothing at all."
            )
        _LOG.info("Manual subtitles unusable cause=%s", cause)
        track = transcript.select_caption_track(metadata, include_manual=False)
    captions = None
    if track is not None:
        progress.note("reading YouTube's automatic captions")
        with contextlib.suppress(sources.SourceError, transcript.TranscriptError):
            captions = transcript.caption_transcript(url, track, work_path)
    progress.note("preparing the audio for Whisper")
    audio = media.extract_audio(video, work_path / "audio.wav")
    language = (_metadata_text(metadata, "language") or "").strip() or None
    try:
        transcript.download_whisper_models(config.whisper_model_dir, progress=progress.note)
        whisper = transcript.transcribe_audio(
            audio, config.whisper_model_dir, language=language,
            has_matching_original_captions=bool(
                captions and captions.segments and transcript.same_language(language, captions.language)
            ),
            keep_audio=keep_artifacts, progress=progress.note,
        )
    except transcript.WhisperUnavailable as error:
        if captions is None:
            if subtitles_failed is None:
                raise
            raise transcript.WhisperUnavailable(
                f"{error} YouTube's manual subtitles could not be used either: {subtitles_failed}"
            ) from None
        notices = [f"YouTube's manual subtitles could not be used: {subtitles_failed}"] if subtitles_failed else []
        notices.append(f"Whisper was unavailable, so YouTube's automatic captions are the transcript: {error}")
        return captions, None, notices
    notices = []
    if subtitles_failed is not None:
        notices.append(
            f"YouTube's manual subtitles could not be used, so Whisper transcribed the audio: {subtitles_failed}"
        )
    if captions is None or not captions.segments:
        return whisper, None, notices
    if not whisper.segments:
        lines = len(captions.segments)
        notices.append(
            f"Whisper heard no speech, but YouTube's automatic captions have {lines} line{'s' * (lines != 1)} of "
            "text; the recipe was written without a transcript."
        )
        return whisper, None, notices
    if not transcript.same_language(whisper.language, captions.language):
        return whisper, None, notices
    return whisper, captions, notices


def _thumbnail(url: str, work_path: Path) -> Path | None:
    """The YouTube thumbnail for the cover fallback (docs/FINDINGS.md §5); a missing one never fails the import."""
    try:
        return sources.download_thumbnail(url, work_path)
    except sources.SourceError:
        return None


def _metadata_text(metadata: dict, key: str) -> str | None:
    value = metadata.get(key)
    return value if isinstance(value, str) else None


def _write_recipe(path: Path, validated: recipe.Recipe) -> None:
    # Do not let a partial write count as a recipe that can be published later.
    draft_path = path.with_suffix(".tmp")
    try:
        draft_path.write_text(validated.model_dump_json(indent=2) + "\n", encoding="utf-8")
        draft_path.replace(path)
    except OSError:
        raise WorkDirError("Cannot save recipe.json; check free space and work directory permissions.") from None
