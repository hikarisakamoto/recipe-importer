import fcntl
import json
import os
import signal
import ssl
import subprocess
import sys
from collections import deque
from dataclasses import replace
from pathlib import Path

import httpx
import pytest

from importer import cli, inbox
from importer.config import load_config

INBOX_TOKEN = "private-inbox-token-1234567890123456"
MEALIE_TOKEN = "private-mealie-token"
VIDEO = "abcDEF_1234"
CANONICAL = f"https://www.youtube.com/watch?v={VIDEO}"
CLAIM = {"id": 8, "url": f"https://youtu.be/{VIDEO}", "claim_id": "d" * 32}
RECIPE = "https://mealie.test/g/home/r/new-recipe"


class Worker:
    def __init__(self):
        self.requests = []
        self.imports = []
        self.sleeps = []
        self.ollama_up = True
        self.mealie_status = 200
        self.heartbeat_replies = deque()
        self.claims = deque([CLAIM])
        self.results = deque()
        self.import_results = deque()

    def transport(self, request):
        payload = json.loads(request.content) if request.content else None
        self.requests.append((request.url.host, request.method, request.url.path, payload))
        if request.url.host == "ollama.test":
            assert request.method == "GET" and request.url.path == "/api/version"
            assert "authorization" not in request.headers
            if not self.ollama_up:
                raise httpx.ConnectError("unavailable")
            return httpx.Response(200, json={"version": "0.1.2"})
        if request.url.host == "mealie.test":
            assert request.method == "GET" and request.url.path == "/api/users/self"
            assert request.headers["authorization"] == "Bearer " + MEALIE_TOKEN
            return httpx.Response(self.mealie_status, json={"groupSlug": "home", "canOrganize": True})
        assert request.url.host == "inbox.test"
        if request.url.path == "/healthz":
            assert request.method == "GET" and "authorization" not in request.headers
            return httpx.Response(200)
        assert request.method == "POST"
        assert request.headers["authorization"] == "Bearer " + INBOX_TOKEN
        if request.url.path.endswith("/heartbeat"):
            reply = self.heartbeat_replies.popleft() if self.heartbeat_replies else {"paused": False, "due": True}
        elif request.url.path.endswith("/claim"):
            reply = self.claims.popleft() if self.claims else 204
        else:
            assert request.url.path.endswith("/result")
            reply = self.results.popleft() if self.results else 204
        if isinstance(reply, Exception):
            raise reply
        if isinstance(reply, int):
            body = f"{INBOX_TOKEN} {MEALIE_TOKEN} private response body" if reply >= 400 else ""
            return httpx.Response(reply, content=body)
        return httpx.Response(200, json=reply)

    def import_one(self, url, **kwargs):
        self.imports.append((url, kwargs))
        result = self.import_results.popleft() if self.import_results else cli._ImportResult(0, RECIPE)
        if callable(result):
            return result()
        if isinstance(result, BaseException):
            raise result
        return result

    def posts(self, suffix):
        return [body for host, _, path, body in self.requests if host == "inbox.test" and path.endswith(suffix)]


@pytest.fixture
def worker(monkeypatch, tmp_path):
    worker = Worker()
    runtime = tmp_path / "run"
    runtime.mkdir()
    monkeypatch.setenv("XDG_RUNTIME_DIR", str(runtime))
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    worker.config = load_config({
        "XDG_CONFIG_HOME": str(tmp_path / "config"),
        "XDG_CACHE_HOME": str(tmp_path / "cache"),
        "RECIPE_INBOX_URL": "http://inbox.test",
        "RECIPE_INBOX_TOKEN": INBOX_TOKEN,
        "RECIPE_MEALIE_URL": "http://mealie.test",
        "RECIPE_MEALIE_TOKEN": MEALIE_TOKEN,
        "RECIPE_OLLAMA_URL": "http://ollama.test",
    })
    monkeypatch.setattr(cli, "load_config", lambda: worker.config)
    monkeypatch.setattr(cli, "_import", worker.import_one)
    monkeypatch.setattr(inbox, "sleep", worker.sleeps.append)
    client = httpx.Client
    monkeypatch.setattr(httpx, "Client", lambda **kwargs: client(
        **(kwargs | {"transport": httpx.MockTransport(worker.transport)}),
    ))
    return worker


@pytest.mark.parametrize("runtime", [True, False])
def test_held_lock_is_silent(worker, monkeypatch, capsys, runtime, tmp_path):
    if runtime:
        root = os.environ["XDG_RUNTIME_DIR"]
    else:
        monkeypatch.delenv("XDG_RUNTIME_DIR")
        worker.config.work_root.mkdir(parents=True)
        root = worker.config.work_root
    with open(os.path.join(root, "recipe-inbox.lock"), "a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        assert cli.main(["inbox"]) == 0
    assert capsys.readouterr() == ("", "")
    assert worker.requests == []
    assert not (tmp_path / "state/recipe/importer.log").exists()


@pytest.mark.parametrize("paused,due", [(True, True), (False, False)])
def test_idle_worker_only_probes_version(worker, paused, due, capsys, tmp_path):
    worker.ollama_up = False
    worker.config = replace(worker.config, ollama_start=("must-not-run",))
    worker.heartbeat_replies.append({"paused": paused, "due": due})
    assert cli.main(["inbox"]) == 0
    assert [(host, path) for host, _, path, _ in worker.requests] == [
        ("ollama.test", "/api/version"), ("inbox.test", "/api/worker/heartbeat"),
    ]
    assert worker.posts("/heartbeat")[0] | {"version": ""} == {
        "version": "", "ollama": "down", "idle": True, "problem": None,
    }
    assert capsys.readouterr() == ("", "")
    assert not (tmp_path / "state/recipe/importer.log").exists()


def test_no_log_if_claim_is_no_longer_due_after_precheck(worker, tmp_path, capsys):
    worker.claims.clear()
    assert cli.main(["inbox"]) == 0
    assert worker.posts("/claim") == [{}]
    assert capsys.readouterr() == ("", "")
    assert not (tmp_path / "state/recipe/importer.log").exists()


@pytest.mark.parametrize("failure", ["mealie", "mealie-missing", "ollama", "start"])
def test_precheck_failure_posts_problem_and_claims_nothing(worker, failure):
    if failure == "mealie":
        worker.mealie_status = 401
    elif failure == "mealie-missing":
        worker.config = replace(worker.config, mealie_token=None)
    else:
        worker.ollama_up = False
    if failure == "start":
        worker.config = replace(worker.config, ollama_start=(sys.executable, "-c", "raise SystemExit(1)"))
    assert cli.main(["inbox"]) == 1
    first, second = worker.posts("/heartbeat")
    assert first["idle"] and first["problem"] is None
    assert not second["idle"] and second["problem"]
    assert not worker.posts("/claim") and not worker.imports


def test_job_outcomes_reuse_import_and_redact(worker, tmp_path, capsys):
    worker.claims.extend([CLAIM | {"id": 9}, CLAIM | {"id": 10}])
    worker.import_results.extend([
        cli._ImportResult(0, RECIPE), cli._ImportResult(0, RECIPE, skipped=True),
        cli._ImportResult(1, f"Failed {INBOX_TOKEN}\n{MEALIE_TOKEN} " + "x" * 600),
    ])
    assert cli.main(["inbox"]) == 1
    assert worker.imports == [(CANONICAL, {"keep_artifacts": False, "force": False})] * 3
    assert [body["outcome"] for body in worker.posts("/result")] == ["imported", "skipped", "failed"]
    assert [body["recipe_url"] for body in worker.posts("/result")[:2]] == [RECIPE, RECIPE]
    reason = worker.posts("/result")[2]["reason"]
    assert len(reason) == 500 and reason.count("[redacted]") == 2 and "\n" not in reason
    out, err = capsys.readouterr()
    assert len(out.splitlines()) == 3 and not err
    log = (tmp_path / "state/recipe/importer.log").read_text()
    assert f"Inbox job id=8 video_id={VIDEO} outcome=imported elapsed_s=" in log
    assert "Inbox poll finished status=1" in log
    assert all(secret not in out + log + reason for secret in (MEALIE_TOKEN, INBOX_TOKEN))


def test_result_retries_then_continues_after_a_stale_claim(worker):
    worker.claims.extend([CLAIM | {"id": 9}, CLAIM | {"id": 10}])
    worker.results.extend([503, httpx.ReadTimeout("private response body"), 204, 409, 204])
    assert cli.main(["inbox"]) == 0
    first, second, third, *_ = worker.posts("/result")
    assert first == second == third
    assert worker.sleeps == [5, 5]
    assert len(worker.imports) == 3


def test_pause_between_jobs(worker):
    worker.claims.append(CLAIM | {"id": 9})
    worker.heartbeat_replies.extend([
        {"paused": False, "due": True}, {"paused": True, "due": True}, {"paused": True, "due": True},
    ])
    assert cli.main(["inbox"]) == 0
    assert len(worker.posts("/claim")) == len(worker.posts("/result")) == 1


@pytest.mark.parametrize("reply", [401, 421, 500, httpx.ConnectError(INBOX_TOKEN), httpx.ReadTimeout(MEALIE_TOKEN)])
def test_inbox_errors_end_poll_without_claim(worker, reply, tmp_path, capsys):
    worker.heartbeat_replies.append(reply)
    assert cli.main(["inbox"]) == 1
    assert not worker.posts("/claim")
    out, err = capsys.readouterr()
    assert not out and len(err.splitlines()) == 1
    assert str(reply if isinstance(reply, int) else type(reply).__name__) in err
    log = (tmp_path / "state/recipe/importer.log").read_text()
    assert all(value not in err + log for value in (INBOX_TOKEN, MEALIE_TOKEN, "private response body"))


@pytest.mark.parametrize("replies,calls", [([401], 1), ([421], 1), ([500, 500, 500], 3)])
def test_unreportable_result_stops_before_next_claim(worker, replies, calls):
    worker.claims.append(CLAIM | {"id": 9})
    worker.results.extend(replies)
    assert cli.main(["inbox"]) == 1
    assert len(worker.posts("/result")) == calls
    assert len(worker.posts("/claim")) == 1


@pytest.mark.parametrize("claim", [
    CLAIM | {"id": True}, CLAIM | {"id": "8"}, CLAIM | {"id": -1},
    CLAIM | {"claim_id": "d" * 31}, CLAIM | {"claim_id": "z" * 32},
    CLAIM | {"url": "http://inbox.test/private"}, CLAIM | {"url": 7}, [],
])
def test_invalid_claim_never_imports(worker, claim):
    worker.claims = deque([claim])
    assert cli.main(["inbox"]) == 1
    assert not worker.imports and not worker.posts("/result")


@pytest.mark.parametrize("case,status", [
    ("ok", 0), ("already-up", 0), ("exception", 1), ("sigterm", 143), ("sigint", 130), ("returned-143", 143),
])
def test_ollama_lifecycle(worker, tmp_path, monkeypatch, case, status):
    commands = tmp_path / "commands"

    def command(action):
        return (sys.executable, "-c", f"open({str(commands)!r}, 'a').write({action!r} + '\\n')")

    worker.config = replace(worker.config, ollama_start=command("start"), ollama_stop=command("stop"))
    worker.ollama_up = case == "already-up"
    monkeypatch.setattr(inbox, "sleep", lambda _: setattr(worker, "ollama_up", commands.exists()))
    if case == "exception":
        worker.import_results.append(RuntimeError(INBOX_TOKEN))
    if case == "sigterm":
        worker.import_results.append(lambda: signal.raise_signal(signal.SIGTERM))
    if case == "sigint":
        worker.import_results.append(KeyboardInterrupt())
    if case == "returned-143":
        worker.import_results.append(cli._ImportResult(143, "interrupted"))
    assert cli.main(["inbox"]) == status
    if case == "already-up":
        assert not commands.exists()
    else:
        assert commands.read_text().splitlines() == ["start", "stop"]
    if status in (130, 143):
        assert not worker.posts("/result")
    if case == "exception":
        assert worker.posts("/result")[0]["reason"] == "Unexpected import error."


@pytest.mark.parametrize("start_result,ready_after,status", [
    ("ok", 169, 0), ("ok", 181, 1), ("timeout", None, 1), ("failed", None, 1),
])
def test_ollama_command_shares_readiness_budget(worker, monkeypatch, start_result, ready_after, status):
    commands = []
    worker.config = replace(worker.config, ollama_start=("start",), ollama_stop=("stop",))
    worker.ollama_up = False
    clock = 0

    def command(args, *, timeout, **kwargs):
        nonlocal clock
        commands.append((args, timeout))
        if args == ("start",):
            if start_result == "timeout":
                clock += timeout
                raise subprocess.TimeoutExpired(args, timeout)
            if start_result == "failed":
                raise subprocess.CalledProcessError(1, args)
            clock += 165

    def sleep(seconds):
        nonlocal clock
        clock += seconds
        worker.ollama_up = clock >= ready_after

    monkeypatch.setattr(inbox.subprocess, "run", command)
    monkeypatch.setattr(inbox, "sleep", sleep)
    monkeypatch.setattr(inbox, "monotonic", lambda: clock)
    assert cli.main(["inbox"]) == status
    assert commands == [(("start",), 180), (("stop",), 60)]
    if status == 0:
        assert clock == 169 and worker.posts("/result")
    else:
        assert not worker.posts("/claim")
        problem = "Ollama is unavailable" if start_result == "ok" else "Ollama start command failed"
        assert problem in worker.posts("/heartbeat")[-1]["problem"]
        if start_result == "ok":
            assert clock == 180


def test_inbox_config_required_only_by_worker(worker, capsys):
    worker.config = replace(worker.config, inbox_url=None, inbox_token=None)
    assert cli.main(["inbox"]) == 1
    assert "RECIPE_INBOX_URL" in capsys.readouterr().err
    assert cli.main(["import", CANONICAL]) == 0
    assert capsys.readouterr().out.strip() == RECIPE
    assert worker.requests == []


def test_doctor_health_does_not_send_token_or_heartbeat(worker):
    assert cli._doctor_inbox(worker.config) == ("OK", "reachable, token set.")
    assert worker.requests == [("inbox.test", "GET", "/healthz", None)]


def test_inbox_clients_wait_for_a_wake_and_use_the_ca_file(worker, monkeypatch):
    # A sleeping inbox behind a gateway answers its first request only once it is awake: reads wait longer than that,
    # and RECIPE_CA_FILE verifies the gateway's certificate. Ollama keeps its short timeout.
    context = ssl.create_default_context()
    worker.config = replace(worker.config, ca_file=Path("/roots.pem"))
    monkeypatch.setattr(type(worker.config), "tls_verify", lambda config: context)
    seen = []
    patched = httpx.Client
    monkeypatch.setattr(httpx, "Client", lambda **kwargs: seen.append(kwargs) or patched(**kwargs))
    worker.heartbeat_replies.append({"paused": False, "due": False})
    assert cli.main(["inbox"]) == 0
    assert cli._doctor_inbox(worker.config) == ("OK", "reachable, token set.")
    inbox_clients = [kwargs for kwargs in seen if str(kwargs["base_url"]) == "http://inbox.test"]
    assert len(inbox_clients) == 2
    for kwargs in inbox_clients:
        assert kwargs["verify"] is context and kwargs["trust_env"] is False
        assert kwargs["timeout"].read == 75.0 and kwargs["timeout"].connect == 3.0
    (ollama,) = [kwargs for kwargs in seen if str(kwargs["base_url"]) == "http://ollama.test"]
    assert ollama["timeout"] == 3.0 and "verify" not in ollama
