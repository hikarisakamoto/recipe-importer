"""One poll of the home inbox, using the normal PC import pipeline (ADR 0010)."""

from __future__ import annotations

import fcntl
import json
import logging
import os
import re
import signal
import ssl
import subprocess
import sys
from dataclasses import dataclass
from importlib.metadata import version
from pathlib import Path
from time import monotonic, sleep

import httpx

from importer import cli, mealie, sources
from importer.config import Config, ConfigError

_LOG = logging.getLogger(__name__)
_TIMEOUT = 3.0
# The inbox may sleep behind a gateway that holds the first request until it has woken it (a few seconds; Caddy with
# Sablier gives up after its own limit, e.g. 60 s). Any request can be that one: the first heartbeat, or a result
# report after an import longer than the gateway's idle time. So reads from the inbox wait longer than a wake.
_INBOX_TIMEOUT = httpx.Timeout(_TIMEOUT, read=75.0)
_OLLAMA_START_TIMEOUT = 180
_OLLAMA_STOP_TIMEOUT = 60
_LOCK_NAME = "recipe-inbox.lock"
_MAX_REPLY = 4096


class _WorkerError(Exception):
    """A fixed diagnostic safe to print, log and (for pre-checks) send to the inbox."""

    def __init__(self, message: str, *, retryable: bool = False) -> None:
        super().__init__(message)
        self.retryable = retryable


@dataclass(frozen=True)
class _Job:
    id: int
    url: str
    claim_id: str

    @property
    def video_id(self) -> str:
        return self.url.rsplit("=", 1)[1]


def _read_object(response: httpx.Response) -> dict:
    """Read the small JSON replies without keeping an arbitrary server response in memory."""
    data = bytearray()
    for chunk in response.iter_bytes(chunk_size=_MAX_REPLY):
        data.extend(chunk)
        if len(data) > _MAX_REPLY:
            raise ValueError("Reply too large")
    obj = json.loads(data)
    if not isinstance(obj, dict):
        raise ValueError("Expected a JSON object")
    return obj


class _Inbox:
    def __init__(self, client: httpx.Client) -> None:
        self.client = client
        self.version = version(cli.DISTRIBUTION)

    def _post(self, path: str, operation: str, payload: dict, expected: tuple[int, ...]) -> tuple[int, dict]:
        try:
            with self.client.stream("POST", f"/api/worker/{path}", json=payload) as response:
                status = response.status_code
                if status not in expected:
                    raise _WorkerError(
                        f"Inbox {operation} failed: HTTP {status}.", retryable=status >= 500 or status in (408, 429),
                    )
                return status, _read_object(response) if status == 200 else {}
        except httpx.RequestError as error:
            raise _WorkerError(f"Inbox {operation} failed: {type(error).__name__}.", retryable=True) from None
        except httpx.InvalidURL:
            raise _WorkerError("Check RECIPE_INBOX_URL.") from None
        except (ValueError, RecursionError):
            raise _WorkerError(f"Inbox {operation} returned invalid JSON.") from None

    def heartbeat(self, ollama_up: bool, *, idle: bool, problem: str | None = None) -> tuple[bool, bool]:
        _, reply = self._post("heartbeat", "heartbeat", {
            "version": self.version, "ollama": "up" if ollama_up else "down", "idle": idle, "problem": problem,
        }, (200,))
        paused, due = reply.get("paused"), reply.get("due")
        if type(paused) is not bool or type(due) is not bool:
            raise _WorkerError("Inbox heartbeat returned an invalid state.")
        return paused, due

    def claim(self) -> _Job | None:
        status, reply = self._post("claim", "claim", {}, (200, 204))
        if status == 204:
            return None
        job_id, claim_id, url = reply.get("id"), reply.get("claim_id"), reply.get("url")
        if (
            type(job_id) is int and 0 < job_id <= 2**63 - 1
            and isinstance(claim_id, str) and re.fullmatch(r"[a-f0-9]{32}", claim_id)
            and isinstance(url, str)
        ):
            try:
                return _Job(job_id, sources.canonicalise_url(url), claim_id)
            except sources.SourceError:
                pass
        raise _WorkerError("Inbox returned an invalid claim.")

    def result(self, job: _Job, outcome: str, text: str) -> None:
        field = "reason" if outcome == "failed" else "recipe_url"
        payload = {"claim_id": job.claim_id, "outcome": outcome, field: text}
        for attempt in range(3):
            try:
                status, _ = self._post(f"jobs/{job.id}/result", "result report", payload, (204, 409))
            except _WorkerError as error:
                if not error.retryable or attempt == 2:
                    raise
                sleep(5)
            else:
                if status == 409:
                    _LOG.info("Inbox job id=%d claim moved on (HTTP 409)", job.id)
                return


def healthy(url: str, verify: ssl.SSLContext | bool = True) -> bool:
    """Read the public health endpoint for doctor, without sending a token or changing state; it may wake the inbox."""
    try:
        with httpx.Client(base_url=url, timeout=_INBOX_TIMEOUT, verify=verify, trust_env=False) as client:
            with client.stream("GET", "/healthz") as response:
                return response.status_code == 200
    except (httpx.RequestError, httpx.InvalidURL):
        return False


def _ollama_up(client: httpx.Client, *, timeout: float = _TIMEOUT) -> bool:
    try:
        with client.stream("GET", "/api/version", timeout=timeout) as response:
            if response.status_code == 200:
                reported = _read_object(response).get("version")
                return isinstance(reported, str) and bool(reported.strip())
    except (httpx.RequestError, httpx.InvalidURL, ValueError, RecursionError):
        pass
    return False


def _wait_for_ollama(client: httpx.Client, deadline: float) -> bool:
    while (remaining := deadline - monotonic()) > 0:
        if _ollama_up(client, timeout=min(_TIMEOUT, remaining)):
            return monotonic() < deadline
        remaining = deadline - monotonic()
        if remaining > 0:
            sleep(min(2, remaining))
    return False


def _ollama_command(args: tuple[str, ...], action: str, *, timeout: float) -> None:
    try:
        subprocess.run(
            args, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
            check=True, timeout=timeout,
        )
    except (OSError, subprocess.SubprocessError):
        raise _WorkerError(f"Ollama {action} command failed; check RECIPE_OLLAMA_{action.upper()}.") from None


def _process_job(api: _Inbox, job: _Job, config: Config) -> int:
    started = monotonic()
    outcome = "interrupted"
    try:
        try:
            result = cli._import(job.url, keep_artifacts=False, force=False)
        except (cli._Terminated, KeyboardInterrupt):
            raise
        except Exception:
            # Expected pipeline errors are already rendered by _import. Don't surface an internal traceback.
            result = cli._ImportResult(1, "Unexpected import error.")
        if result.status in (130, 143):
            return result.status
        text = cli._display(result.text, config)
        if result.status:
            outcome, text = "failed", text[:500]
        else:
            outcome = "skipped" if result.skipped else "imported"
        print(cli._display(f"Job {job.id} ({job.video_id}): {outcome}: {text}", config), flush=True)
        api.result(job, outcome, text)
        return result.status
    finally:
        if outcome == "interrupted":
            print(cli._display(f"Job {job.id} ({job.video_id}): interrupted", config), flush=True)
        _LOG.info("Inbox job id=%d video_id=%s outcome=%s elapsed_s=%.3f", job.id, job.video_id, outcome,
                  monotonic() - started)


def _poll(api: _Inbox, ollama: httpx.Client, config: Config) -> int:
    ollama_up = _ollama_up(ollama)
    paused, due = api.heartbeat(ollama_up, idle=True)
    if paused or not due:
        return 0

    started_ollama = False
    try:
        try:
            config.require("mealie_url", "mealie_token")
            mealie.importer_user(config, timeout=_TIMEOUT)
        except ConfigError as error:
            api.heartbeat(ollama_up, idle=False, problem=str(error))
            raise
        except (mealie.MealieError, httpx.InvalidURL, UnicodeError):
            problem = "Mealie pre-check failed; check RECIPE_MEALIE_URL and RECIPE_MEALIE_TOKEN."
            api.heartbeat(ollama_up, idle=False, problem=problem)
            raise _WorkerError(problem) from None

        try:
            if not ollama_up and config.ollama_start:
                # The command can start the service before it fails or times out.
                started_ollama = True
                deadline = monotonic() + _OLLAMA_START_TIMEOUT
                _ollama_command(config.ollama_start, "start", timeout=_OLLAMA_START_TIMEOUT)
                ollama_up = _wait_for_ollama(ollama, deadline)
            if not ollama_up:
                raise _WorkerError("Ollama is unavailable; check RECIPE_OLLAMA_URL or start Ollama.")
        except _WorkerError as error:
            api.heartbeat(ollama_up, idle=False, problem=str(error))
            raise

        job = api.claim()
        if job is None:
            return 0

        status = 0
        while job is not None:
            # A pause here lets this job finish. Only the next claim is blocked by Pause.
            api.heartbeat(ollama_up, idle=False)
            job_status = _process_job(api, job, config)
            if job_status in (130, 143):
                _LOG.info("Inbox poll interrupted status=%d", job_status)
                return job_status
            status = max(status, job_status)
            paused, _ = api.heartbeat(ollama_up, idle=False)
            if paused:
                break
            job = api.claim()
        _LOG.info("Inbox poll finished status=%d", status)
        return status
    finally:
        if started_ollama and config.ollama_stop:
            try:
                _ollama_command(config.ollama_stop, "stop", timeout=_OLLAMA_STOP_TIMEOUT)
            except _WorkerError as error:
                _diagnostic(error, config)


def _diagnostic(error: Exception, config: Config | None) -> None:
    text = cli._display(str(error), config)
    _LOG.error("%s", text)
    print(f"recipe inbox: {text}", file=sys.stderr)


def run() -> int:
    """Hold the non-blocking worker lock through the poll and any Ollama shutdown."""
    config = None
    previous_handler = signal.signal(signal.SIGTERM, cli._terminate)
    try:
        config = cli.load_config()
        config.require("inbox_url", "inbox_token")
        runtime = Path(os.environ.get("XDG_RUNTIME_DIR", ""))
        root = runtime if runtime.is_absolute() else config.work_root
        if root == config.work_root:
            root.mkdir(mode=0o700, parents=True, exist_ok=True)
        with (root / _LOCK_NAME).open("a") as lock:
            try:
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                _LOG.debug("Inbox poll skipped: worker lock held")
                return 0
            with (
                httpx.Client(
                    base_url=config.inbox_url, headers={"Authorization": f"Bearer {config.inbox_token}"},
                    timeout=_INBOX_TIMEOUT, verify=config.tls_verify(), trust_env=False,
                ) as client,
                httpx.Client(base_url=config.ollama_url, timeout=_TIMEOUT, trust_env=False) as ollama,
            ):
                return _poll(_Inbox(client), ollama, config)
    except (ConfigError, _WorkerError) as error:
        _diagnostic(error, config)
    except httpx.InvalidURL:
        _diagnostic(_WorkerError("Check RECIPE_INBOX_URL and RECIPE_OLLAMA_URL."), config)
    except OSError:
        _diagnostic(_WorkerError("Cannot open or acquire the inbox worker lock."), config)
    except cli._Terminated:
        _LOG.info("Inbox poll interrupted status=143")
        return 128 + signal.SIGTERM
    except KeyboardInterrupt:
        _LOG.info("Inbox poll interrupted status=130")
        return 130
    finally:
        signal.signal(signal.SIGTERM, previous_handler)
    return 1
