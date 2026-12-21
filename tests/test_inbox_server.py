import json
import logging
import os
import re
import signal
import socket
import sqlite3
import subprocess
import sys
import threading
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing, contextmanager
from dataclasses import replace
from html import escape
from http.client import HTTPConnection
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from threading import Barrier, Thread
from time import sleep
from urllib.parse import urlencode

import pytest

from importer.inbox_server import Config, InboxError, InboxServer, InboxStore, WorkerStart, mealie_available
from importer.sources import SourceError

TOKEN = "worker-token-for-local-tests-only"
HOST = "inbox.example.test:9926"
MEALIE = "https://recipes.example.test/library"
RECIPE = f"{MEALIE}/g/home/r/soup"
PC = ("192.0.2.5", 9927)
HEARTBEAT = "/api/worker/heartbeat"
CLAIM = "/api/worker/claim"
DAY = 86400


def video(index=0):
    return f"https://youtu.be/{index:011d}"


class Clock:
    now = 1_800_000_000

    def __call__(self):
        return self.now


@pytest.fixture
def clock():
    return Clock()


@pytest.fixture
def config(tmp_path):
    return Config.from_env({
        "INBOX_WORKER_TOKEN": TOKEN,
        "INBOX_ALLOWED_HOSTS": HOST,
        "MEALIE_BASE_URL": MEALIE + "/",
        "INBOX_DB": str(tmp_path / "inbox.db"),
        "INBOX_BIND": "127.0.0.1",
        "INBOX_BIND_PORT": "0",
    })


@pytest.fixture
def store(config, clock):
    return InboxStore(config, clock=clock)


def job(store, job_id):
    return next(row for row in store.snapshot()[1] if row["id"] == job_id)


def record(store, claim, outcome, **fields):
    store.result(claim["id"], claim["claim_id"], outcome, **fields)


def test_config_defaults_and_token(tmp_path):
    env = {"MEALIE_BASE_URL": MEALIE, "INBOX_ALLOWED_HOSTS": f"{HOST}, 127.0.0.1, [::1]:9926"}
    for token in ("", "short", " " * 32):
        with pytest.raises(ValueError, match="INBOX_WORKER_TOKEN"):
            Config.from_env({**env, "INBOX_WORKER_TOKEN": token})

    config = Config.from_env({**env, "INBOX_WORKER_TOKEN": TOKEN})
    assert config.db == Path("/data/inbox.db")
    assert (config.bind, config.port) == ("0.0.0.0", 8000)
    assert config.mealie_url == "http://mealie:9000"
    assert config.allowed_hosts == (HOST, "127.0.0.1", "[::1]:9926")
    with pytest.raises(ValueError, match="INBOX_WORKER_TOKEN"):
        InboxServer(replace(config, token="", db=tmp_path / "inbox.db"))


@pytest.mark.parametrize("hosts", [
    None, "", " ", "inbox.example,", "http://inbox.example", "inbox.example/path",
    "user@inbox.example", "inbox.example:0", "inbox.example:65536", "inbox example",
    "inbox..example", "-inbox.example", "[::bad::]", "::1",
])
def test_config_rejects_missing_or_malformed_hosts(config, hosts):
    env = {"MEALIE_BASE_URL": MEALIE, "INBOX_WORKER_TOKEN": TOKEN}
    if hosts is not None:
        env["INBOX_ALLOWED_HOSTS"] = hosts
    with pytest.raises(ValueError, match="INBOX_ALLOWED_HOSTS"):
        Config.from_env(env)
    with pytest.raises(ValueError, match="INBOX_ALLOWED_HOSTS"):
        InboxServer(replace(config, allowed_hosts=() if hosts is None else tuple(hosts.split(","))))


def test_migrate_empty_file_and_preserve_existing_state(config, clock):
    config.db.touch()
    store = InboxStore(config, clock=clock)
    job_id = store.submit(video())
    store.set_paused(True)
    with closing(sqlite3.connect(config.db)) as db:
        assert db.execute("PRAGMA user_version").fetchone() == (2,)
        db.execute("DROP TABLE inbox_secret")
        db.execute("PRAGMA user_version = 1")
    reopened = InboxStore(config, clock=clock)
    assert reopened.snapshot() == store.snapshot()
    assert job(reopened, job_id)["created_at"] == clock.now
    assert len(reopened.csrf_key) == 32
    assert reopened.csrf_key != store.csrf_key
    assert InboxStore(config, clock=clock).csrf_key == reopened.csrf_key


def test_submit_canonicalises_and_enforces_partial_unique_index(config, store):
    with pytest.raises(SourceError):
        store.submit("https://example.test/invalid")

    job_id = store.submit(video() + "?t=30")
    assert job(store, job_id)["url"] == "https://www.youtube.com/watch?v=00000000000"

    def assert_duplicate_refused(state):
        with pytest.raises(InboxError, match="already queued or running"):
            store.submit(video())
        with closing(sqlite3.connect(config.db)) as db, pytest.raises(sqlite3.IntegrityError):
            db.execute("""
                INSERT INTO jobs (video_id, url, state, created_at)
                SELECT video_id, url, ?, created_at FROM jobs WHERE id = ?
            """, (state, job_id))

    assert_duplicate_refused("queued")
    claim = store.claim()
    assert_duplicate_refused("running")
    record(store, claim, "skipped", recipe_url=RECIPE)
    assert job(store, job_id)["outcome"] == "skipped"
    assert store.submit(video()) != job_id


def test_queue_cap_reserves_space_for_a_running_job(store):
    for index in range(200):
        store.submit(video(index))
    with pytest.raises(InboxError, match="queue is full"):
        store.submit(video(200))
    claim = store.claim()
    with pytest.raises(InboxError, match="queue is full"):
        store.submit(video(200))
    record(store, claim, "failed", reason="No usable recipe")
    assert len([row for row in store.snapshot()[1] if row["state"] == "queued"]) == 200
    store.remove(claim["id"])
    store.submit(video(200))


def test_claim_is_exclusive_under_concurrent_requests(store):
    first = store.submit(video(1))
    second = store.submit(video(2))
    barrier = Barrier(2)

    def claim_together():
        barrier.wait(timeout=5)
        return store.claim()

    with ThreadPoolExecutor(max_workers=2) as pool:
        claims = [claim for claim in pool.map(lambda _: claim_together(), range(2)) if claim is not None]
    assert [claim["id"] for claim in claims] == [first]
    assert store.claim() is None
    record(store, claims[0], "imported", recipe_url=RECIPE)
    assert store.claim()["id"] == second


def test_pause_heartbeat_and_run_now(store, clock):
    job_id = store.submit(video())
    claim = store.claim()
    record(store, claim, "failed", reason="Try again tomorrow")
    assert store.heartbeat("0.1.0", "up") == {"paused": False, "due": False}
    clock.now += 60
    store.set_paused(True)
    store.run_now()
    assert store.heartbeat("0.1.0", "down", problem="Unavailable") == {"paused": True, "due": True}
    assert store.claim() is None
    worker, _ = store.snapshot()
    assert (worker["last_seen"], worker["version"], worker["ollama"], worker["problem"]) == (
        clock.now, "0.1.0", "down", "Unavailable",
    )
    assert job(store, job_id)["attempts"] == 1
    assert job(store, job_id)["next_attempt_at"] == clock.now
    store.set_paused(False)
    assert store.claim()["id"] == job_id


def test_failure_backoff_limit_and_manual_retry(store, clock):
    job_id = store.submit(video())
    for attempt in (1, 2, 3):
        claim = store.claim()
        record(store, claim, "failed", reason="Import failed")
        previous = job(store, job_id)
        record(store, claim, "failed", reason="Retrying the result report")
        assert job(store, job_id) == previous
        assert previous["attempts"] == attempt
        if attempt < 3:
            assert previous["state"] == "queued"
            assert previous["next_attempt_at"] == clock.now + DAY
            clock.now += DAY - 1
            assert store.claim() is None
            clock.now += 1
    assert previous["state"] == "failed"
    assert previous["finished_at"] == clock.now
    assert previous["next_attempt_at"] is None
    assert store.claim() is None

    duplicate = store.submit(video())
    with pytest.raises(InboxError, match="already queued or running"):
        store.retry(job_id)
    store.remove(duplicate)
    store.retry(job_id)
    retried = job(store, job_id)
    assert retried["state"] == "queued"
    assert retried["next_attempt_at"] == clock.now
    assert retried["attempts"] == 0
    assert retried["claimed_at"] is retried["finished_at"] is retried["reason"] is None
    with pytest.raises(InboxError, match="Only failed"):
        store.retry(job_id)
    assert store.claim()["id"] == job_id


def test_idle_heartbeat_recovers_orphan_without_charging_attempt(store, clock):
    job_id = store.submit(video())
    record(store, store.claim(), "failed", reason="First attempt failed")
    clock.now += DAY
    abandoned = store.claim()
    assert not store.heartbeat("0.1.0", "up", idle=False)["due"]
    assert job(store, job_id)["state"] == "running"
    assert store.heartbeat("0.1.0", "down")["due"]
    assert job(store, job_id)["state"] == "queued"
    assert job(store, job_id)["attempts"] == 1
    reclaimed = store.claim()
    assert reclaimed["id"] == job_id
    with pytest.raises(InboxError, match="no longer current") as stale:
        record(store, abandoned, "imported", recipe_url=RECIPE)
    assert stale.value.status == 409
    record(store, reclaimed, "skipped", recipe_url=RECIPE)
    assert job(store, job_id)["state"] == "done"


def test_remove_does_not_cancel_running_jobs(store):
    job_id = store.submit(video())
    claim = store.claim()
    with pytest.raises(InboxError, match="running job"):
        store.remove(job_id)
    record(store, claim, "imported", recipe_url=RECIPE)
    store.remove(job_id)
    assert store.snapshot()[1] == []
    with pytest.raises(InboxError, match="Job not found"):
        store.remove(job_id)


@pytest.mark.parametrize("maintenance", ["start", "heartbeat", "submit"])
def test_prune_done_only_after_thirty_days(maintenance, config, store, clock):
    completed = store.submit(video())
    record(store, store.claim(), "imported", recipe_url=RECIPE)
    queued = store.submit(video(1))
    clock.now += 30 * DAY
    store.heartbeat("0.1.0", "up")
    assert job(store, completed)["state"] == "done"
    clock.now += 1
    if maintenance == "start":
        store = InboxStore(config, clock=clock)
    elif maintenance == "heartbeat":
        store.heartbeat("0.1.0", "up")
    else:
        store.submit(video(2))
    assert completed not in {row["id"] for row in store.snapshot()[1]}
    assert job(store, queued)["state"] == "queued"


def test_config_worker_start(config):
    env = {"MEALIE_BASE_URL": MEALIE, "INBOX_ALLOWED_HOSTS": HOST, "INBOX_WORKER_TOKEN": TOKEN}
    assert (config.worker_start, config.start_interval, config.start_tries) == (None, 300, 6)
    # Compose passes unset settings as empty strings.
    empty = Config.from_env({
        **env, "INBOX_WORKER_START": "", "INBOX_WORKER_START_INTERVAL": "", "INBOX_WORKER_START_TRIES": "",
    })
    assert (empty.worker_start, empty.start_interval, empty.start_tries) == (None, 300, 6)
    for address, expected in (
        ("192.0.2.5:9927", PC), (" pc.example.test:1 ", ("pc.example.test", 1)), ("[::1]:65535", ("::1", 65535)),
    ):
        assert Config.from_env({**env, "INBOX_WORKER_START": address}).worker_start == expected
    chosen = Config.from_env({**env, "INBOX_WORKER_START_INTERVAL": "120", "INBOX_WORKER_START_TRIES": "1"})
    assert (chosen.start_interval, chosen.start_tries) == (120, 1)
    for bad in (
        {"INBOX_WORKER_START": "192.0.2.5"}, {"INBOX_WORKER_START": "192.0.2.5:0"},
        {"INBOX_WORKER_START": "192.0.2.5:65536"}, {"INBOX_WORKER_START": "http://192.0.2.5:9927"},
        {"INBOX_WORKER_START_INTERVAL": "0"}, {"INBOX_WORKER_START_INTERVAL": "soon"},
        {"INBOX_WORKER_START_TRIES": "0"}, {"INBOX_WORKER_START_TRIES": "-1"},
    ):
        with pytest.raises(ValueError):
            Config.from_env({**env, **bad})


class Signals:
    """Stands in for the connection to the PC's start port."""

    def __init__(self, store, **settings):
        self.calls = []
        self.answer = False
        store.config = replace(store.config, **{"worker_start": PC, **settings})
        self.start = WorkerStart(store, connect=self.connect)

    def connect(self, address):
        self.calls.append(address)
        if not self.answer:
            raise TimeoutError

    def step(self):
        """Return how many signals this step sent."""
        before = len(self.calls)
        self.start.step()
        return len(self.calls) - before


def test_worker_start_tries_then_gives_up_until_a_new_round(store, clock, caplog):
    caplog.set_level(logging.INFO, logger="importer.inbox_server")
    signals = Signals(store, start_interval=300, start_tries=3)
    start = signals.start
    assert signals.step() == 0 and start.status() == "idle (none sent yet)"

    store.submit(video())
    assert signals.step() == 1 and signals.calls == [PC]
    assert start.status() == "tried 1 of 3 (last at 08:00 UTC, no answer)"
    assert signals.step() == 0
    clock.now += 299
    assert signals.step() == 0
    clock.now += 1
    assert signals.step() == 1
    clock.now += 300
    assert signals.step() == 1
    assert start.status() == "stopped after 3 tries (last at 08:10 UTC, no answer). Press Run now to try again."
    start.answered = None  # while the last try is still under way the line does not say "stopped"
    assert start.status() == "tried 3 of 3 (last at 08:10 UTC, trying now)"
    start.answered = False
    clock.now += 30 * DAY
    assert signals.step() == 0 and len(signals.calls) == 3
    assert caplog.messages == [f"Worker start signal {n}/3: no answer" for n in (1, 2, 3)]

    # Run now, Queue video, Retry and Resume call new_round: one signal at once, then the interval again.
    signals.answer = True
    start.new_round()
    assert start.status() == "trying now"
    assert signals.step() == 1
    assert start.status().startswith("tried 1 of 3 (last at ") and start.status().endswith(", the PC answered)")
    assert signals.step() == 0
    clock.now += 300
    assert signals.step() == 1 and start.tries == 2
    assert caplog.messages[-1] == "Worker start signal 2/3: sent"


def test_worker_start_round_ends_when_no_job_waits(store, clock):
    signals = Signals(store, start_tries=2)
    start = signals.start
    store.submit(video())
    assert signals.step() == 1
    claim = store.claim()
    # A running job: the worker is at work, so no signal and the round is over.
    clock.now += 300
    assert signals.step() == 0 and start.tries == 0
    assert start.status() == "idle (last at 08:00 UTC, no answer)"
    record(store, claim, "failed", reason="Try again tomorrow")
    clock.now += DAY - 1
    assert signals.step() == 0
    # The job is due again by itself a day later: a new round, with its first signal at once.
    clock.now += 1
    assert signals.step() == 1 and start.tries == 1
    clock.now += 300
    assert signals.step() == 1
    clock.now += 300
    assert signals.step() == 0 and start.status().startswith("stopped after 2 tries")


def test_worker_start_respects_pause_and_recovers_a_job_left_running(store, clock):
    signals = Signals(store)
    start = signals.start
    store.submit(video())
    store.set_paused(True)
    start.new_round()
    assert signals.step() == 0 and start.status() == "off while paused (none sent yet)"
    store.set_paused(False)
    assert signals.step() == 1

    # An interrupted import leaves its job running: only a new round signals then, once.
    store.claim()
    clock.now += 300
    assert signals.step() == 0
    start.new_round()
    assert signals.step() == 1
    clock.now += 300
    assert signals.step() == 0

    # With nothing queued, Run now still sends its one signal.
    store.heartbeat("0.1.0", "up")
    record(store, store.claim(), "imported", recipe_url=RECIPE)
    start.new_round()
    assert signals.step() == 1 and signals.step() == 0 and len(signals.calls) == 3


def test_worker_start_unset_never_signals(store, clock):
    calls = []
    start = WorkerStart(store, connect=calls.append)
    assert store.config.worker_start is None
    store.submit(video())
    start.new_round()
    start.step()
    clock.now += DAY
    start.step()
    assert calls == [] and start.status() == ""


def test_worker_start_thread_survives_an_unexpected_error(store, caplog):
    start = Signals(store).start
    steps = []

    def step():
        steps.append(len(steps))
        if len(steps) == 1:
            raise RuntimeError("secret detail")
        start.close()

    start.step = step
    start._wake.set()  # Do not wait for the next look at the queue.
    start.run()
    assert len(steps) == 2
    assert caplog.messages == ["Worker start signal: unexpected RuntimeError"]


def test_worker_start_unset_starts_no_thread(config, clock):
    def threads():
        return sum(thread.name == "worker-start" for thread in threading.enumerate())

    before = threads()  # Threads of earlier tests may still be ending; they can only become fewer.
    with InboxServer(config, clock=clock):
        assert threads() <= before
    with InboxServer(replace(config, worker_start=("127.0.0.1", 9)), clock=clock):
        assert threads() >= 1


def test_worker_start_opens_and_closes_a_connection_from_its_thread(config, clock, monkeypatch):
    monkeypatch.setattr("importer.inbox_server.mealie_available", lambda url: True)
    with closing(socket.create_server(("127.0.0.1", 0))) as pc:
        pc.settimeout(5)
        with serving(InboxServer(replace(config, worker_start=pc.getsockname()), clock=clock)) as server:
            server.store.submit(video())
            server.worker_start.new_round()
            with closing(pc.accept()[0]) as connection:
                connection.settimeout(5)
                assert connection.recv(1) == b""  # Closed by the inbox with nothing sent.
            for _ in range(500):
                if server.worker_start.answered:
                    break
                sleep(0.01)
            page = browser_request(server, "/")[2]
            assert re.search(r"<p>Start signal: tried 1 of 6 \(last at \d\d:\d\d UTC, the PC answered\)</p>", page)


@contextmanager
def serving(server):
    with server:
        thread = Thread(target=server.serve_forever, kwargs={"poll_interval": 0.01})
        thread.start()
        try:
            yield server
        finally:
            server.shutdown()
            thread.join(timeout=5)


def request(server, path, body=None, *, auth=TOKEN, method="POST", media_type="application/json"):
    headers = {"Content-Type": media_type, "Host": HOST}
    if auth is not None:
        headers["Authorization"] = f"Bearer {auth}"
    if isinstance(body, dict):
        body = json.dumps(body).encode()
    with closing(HTTPConnection(*server.server_address, timeout=5)) as connection:
        connection.request(method, path, body=body, headers=headers)
        response = connection.getresponse()
        return response.status, response.read()


def test_http_auth_validation_and_request_logs(config, clock, caplog):
    caplog.set_level(logging.INFO, logger="importer.inbox_server")
    with serving(InboxServer(config, clock=clock)) as server:
        assert request(server, "/healthz", auth=None, method="GET") == (200, b"")
        assert server.store.snapshot()[0]["last_seen"] is None
        assert request(server, "/healthz", method="PUT") == (405, b"")
        assert request(server, CLAIM, method="GET") == (405, b"")
        assert request(server, CLAIM, {}, auth=None) == (401, b"")
        assert request(server, CLAIM, {}, auth="wrong-token") == (401, b"")
        assert request(server, CLAIM, b"{") == (400, b"")
        assert request(server, CLAIM, b"[]") == (400, b"")
        assert request(server, CLAIM, b"{" * 4097) == (413, b"")
        assert request(server, CLAIM, b"{}" + b" " * 4094) == (204, b"")
        assert request(server, CLAIM, {}, media_type="text/plain") == (415, b"")
        assert request(server, HEARTBEAT, {"version": "0.1.0", "ollama": "maybe"}) == (400, b"")
        assert request(server, "/" + TOKEN, method="GET") == (404, b"")
        assert request(server, CLAIM + "?never-log-this", {}) == (204, b"")
    assert f"POST {CLAIM} 204" in caplog.messages
    assert "never-log-this" not in caplog.text
    assert TOKEN not in caplog.text
    assert "wrong-token" not in caplog.text


def test_http_claim_result_validation_and_idempotency(config, clock):
    with serving(InboxServer(config, clock=clock)) as server:
        job_id = server.store.submit(video())
        status, body = request(server, HEARTBEAT, {"version": "0.1.0", "ollama": "down"})
        assert status == 200
        assert json.loads(body) == {"paused": False, "due": True}
        status, body = request(server, CLAIM, {})
        assert status == 200
        claim = json.loads(body)
        assert claim["id"] == job_id
        assert claim["url"] == "https://www.youtube.com/watch?v=00000000000"
        assert request(server, CLAIM, {}) == (204, b"")
        path = f"/api/worker/jobs/{job_id}/result"
        result = {"claim_id": claim["claim_id"], "outcome": "imported"}
        for invalid in (
            "https://other.example.test/r/soup",
            f"{MEALIE}-other/r/soup",
            f"{MEALIE}/%2e%2e/outside",
            f"{MEALIE}/%252e%252e/outside",
            f"{RECIPE}?token={TOKEN}",
        ):
            assert request(server, path, {**result, "recipe_url": invalid}) == (400, b"")
        assert request(server, path.replace(f"/{job_id}/", "/9999/"), {**result, "recipe_url": RECIPE}) == (404, b"")
        assert request(server, path, {**result, "claim_id": "a" * 32, "recipe_url": RECIPE}) == (409, b"")

        other_token = "A" * 42
        reason = f"Error Bearer short-secret; {other_token}; {TOKEN}; " + "abc " * 150
        failed = {"claim_id": claim["claim_id"], "outcome": "failed", "reason": reason}
        assert request(server, path, failed) == (204, b"")
        queued = job(server.store, job_id)
        assert queued["state"] == "queued"
        assert len(queued["reason"]) == 500
        assert queued["reason"].count("[redacted]") == 3
        assert all(secret not in queued["reason"] for secret in (TOKEN, other_token, "short-secret"))
        assert request(server, path, failed) == (204, b"")
        assert job(server.store, job_id) == queued
        server.store.run_now()
        claim_id = json.loads(request(server, CLAIM, {})[1])["claim_id"]
        result.update(claim_id=claim_id, recipe_url=RECIPE)
        assert request(server, path, result) == (204, b"")
        done = job(server.store, job_id)
        clock.now += 10
        assert request(server, path, result) == (204, b"")
        assert job(server.store, job_id) == done
        assert (done["state"], done["outcome"], done["recipe_url"], done["attempts"]) == (
            "done", "imported", RECIPE, 2,
        )


@pytest.fixture
def inbox(config, clock, monkeypatch):
    monkeypatch.setattr("importer.inbox_server.mealie_available", lambda url: True)
    with serving(InboxServer(config, clock=clock)) as server:
        yield server


def browser_request(server, path, *, body=None, headers=None):
    method = "GET" if body is None else "POST"
    if isinstance(body, dict):
        body = urlencode(body)
    with closing(HTTPConnection(*server.server_address, timeout=5)) as connection:
        connection.request(method, path, body=body, headers={"Host": HOST, **(headers or {})})
        response = connection.getresponse()
        return response.status, dict(response.getheaders()), response.read().decode()


def form_token(server):
    page = browser_request(server, "/")[2]
    return re.search(r'name="csrf" value="([^"]+)"', page)[1]


def origin(server):
    return f"http://{server.config.allowed_hosts[0]}"


def form_post(server, path, body, flag, *, media_type="application/x-www-form-urlencoded", **headers):
    status, reply_headers, content = browser_request(
        server, path, body=body, headers={"Content-Type": media_type, **headers},
    )
    assert status == 303
    assert reply_headers["Location"] == f"/?m={flag}"
    assert content == ""


def failed_job(store, index, reason):
    job_id = store.submit(video(index))
    for _ in range(3):
        store.run_now()
        record(store, store.claim(), "failed", reason=reason)
    return job_id


def test_inbox_page_status_jobs_and_escaping(inbox, config, clock, monkeypatch, caplog):
    caplog.set_level(logging.INFO, logger="importer.inbox_server")
    probe_calls = []

    def probe(url):
        probe_calls.append(url)
        return len(probe_calls) == 1

    monkeypatch.setattr("importer.inbox_server.mealie_available", probe)
    status, headers, page = browser_request(inbox, "/")
    assert status == 200
    assert "Mealie: reachable · PC: never seen · Ollama: unknown" in page
    assert "Start signal" not in page
    assert headers["Content-Type"] == "text/html; charset=utf-8"
    assert headers["Content-Security-Policy"] == (
        "default-src 'none'; style-src 'unsafe-inline'; form-action 'self'; frame-ancestors 'none'; base-uri 'none'"
    )
    assert headers["X-Content-Type-Options"] == "nosniff"
    assert headers["Referrer-Policy"] == "no-referrer"
    assert headers["Cache-Control"] == "no-store"
    assert 'name="viewport"' in page and 'inputmode="url"' in page and "autofocus" in page

    payload = """"><script>alert('page-secret')</script>&"""
    store = inbox.store
    failed = failed_job(store, 1, payload)
    done = store.submit(video(2))
    record(store, store.claim(), "imported", recipe_url=RECIPE)
    delayed = store.submit(video(3))
    record(store, store.claim(), "failed", reason="Waiting to retry")
    running = store.submit(video(4))
    assert store.claim()["id"] == running
    store.heartbeat("0.1.0", "down", problem=payload, idle=False)
    store.set_paused(True)
    clock.now += 180
    status, _, page = browser_request(inbox, "/?" + urlencode({"url": payload, "m": payload}))
    assert status == 200
    assert "Mealie: unreachable · PC: online · Ollama: down" in page
    assert all(f"<strong>{state}</strong>" in page for state in ("queued", "running", "done", "failed", "Paused"))
    assert page.count(escape(payload)) == 3  # pre-fill, reason and worker problem; never the message flag
    assert f'value="{escape(payload)}"' in page
    assert "<script" not in page.lower() and TOKEN not in page
    assert f'href="{RECIPE}" rel="noreferrer"' in page
    assert 'href="https://www.youtube.com/watch?v=00000000002" rel="noreferrer"' in page
    assert f'action="/jobs/{failed}/retry"' in page
    assert f'action="/jobs/{done}/remove"' in page
    assert f'action="/jobs/{delayed}/remove"' in page
    assert f'action="/jobs/{running}/remove"' not in page
    assert 'action="/resume"' in page and "<button disabled>Run now</button>" in page
    assert "Attempts: 1 · Next attempt:" in page and " UTC" in page
    assert page.index("<strong>running") < page.index("<strong>queued") < page.index("<strong>done")
    assert "GET / 200" in caplog.messages and "page-secret" not in caplog.text

    store.heartbeat("0.1.0", "up")
    clock.now += 179
    assert "PC: online · Ollama: up" in browser_request(inbox, "/")[2]
    clock.now += 1
    assert "PC: last seen 3 minutes ago · Ollama: up" in browser_request(inbox, "/")[2]
    assert probe_calls == [config.mealie_url] * 4


def test_inbox_form_actions_and_get_never_mutates(inbox, clock, caplog, monkeypatch):
    caplog.set_level(logging.INFO, logger="importer.inbox_server")
    store = inbox.store
    failed = failed_job(store, 1, "Import failed")
    delayed = store.submit(video(2))
    record(store, store.claim(), "failed", reason="Waiting to retry")
    retry = f"/jobs/{failed}/retry"
    remove = f"/jobs/{delayed}/remove"
    token = form_token(inbox)
    before = store.snapshot()
    assert browser_request(inbox, "/?" + urlencode({"url": video(3), "m": "queued"}))[0] == 200
    for path in ("/submit", "/pause", "/resume", "/run-now", retry, remove):
        assert browser_request(inbox, path + "?" + urlencode({"csrf": token, "url": video(3)}))[0] == 405
    assert store.snapshot() == before

    rounds = []
    monkeypatch.setattr(inbox.worker_start, "new_round", lambda: rounds.append(len(caplog.messages)))
    headers = {"Origin": origin(inbox)}
    body = {"csrf": token}
    form_post(inbox, "/submit?hide-query", {**body, "url": video(3)}, "queued", **headers)
    assert len(rounds) == 1
    assert "Video queued." in browser_request(inbox, "/?m=queued")[2]
    form_post(inbox, "/submit", {**body, "url": video(3)}, "duplicate", **headers)
    form_post(inbox, "/submit", {**body, "url": "https://example.test/"}, "invalid", **headers)
    form_post(inbox, "/pause", body, "paused", **headers)
    assert store.snapshot()[0]["paused"]
    assert len(rounds) == 1  # Not for a duplicate, an invalid link or Pause.
    form_post(inbox, "/run-now", body, "run-now", **headers)
    assert job(store, delayed)["next_attempt_at"] == clock.now
    assert store.claim() is None
    form_post(inbox, "/resume", body, "resumed", Referer=origin(inbox) + "/?page")
    assert not store.snapshot()[0]["paused"]
    form_post(inbox, retry, body, "retried", **headers)
    assert (job(store, failed)["state"], job(store, failed)["attempts"]) == ("queued", 0)
    assert len(rounds) == 4  # Run now, Resume and Retry each start a new round of start signals.
    form_post(inbox, retry, body, "conflict", **headers)
    form_post(inbox, remove, body, "removed", **headers)
    form_post(inbox, remove, body, "missing", **headers)
    assert len(rounds) == 4
    assert delayed not in {row["id"] for row in store.snapshot()[1]}
    assert "POST /submit 303" in caplog.messages and "hide-query" not in caplog.text
    assert token not in caplog.text


def test_inbox_rejects_bad_csrf_origin_and_form_bodies(inbox, clock):
    token = form_token(inbox)
    own = origin(inbox)
    for headers in (
        {}, {"Referer": own + ".example.test/"}, {"Origin": own + "/"},
        {"Origin": "https://foreign.example.test", "Referer": own + "/"},
        {"Origin": "null", "Referer": own + "/"},
    ):
        form_post(inbox, "/pause", {"csrf": token}, "forbidden", **headers)
    for body in ("", {"csrf": token[:-1] + "z"}, f"csrf={token}&csrf={token}"):
        form_post(inbox, "/pause", body, "forbidden", Origin=own)
    form_post(inbox, "/pause", {"csrf": token}, "bad-form", media_type="text/plain", Origin=own)
    large_body = f"csrf={token}&url="
    large_body += "a" * (4096 - len(large_body))
    form_post(inbox, "/submit", large_body, "invalid", Origin=own)
    form_post(inbox, "/submit", large_body + "a", "too-large", Origin=own)
    clock.now += 12 * 60 * 60
    form_post(inbox, "/pause", {"csrf": token}, "forbidden", Origin=own)
    assert not inbox.store.snapshot()[0]["paused"]
    assert not inbox.store.snapshot()[1]


def test_host_allowlist_blocks_rebinding_before_dispatch(inbox, caplog):
    caplog.set_level(logging.INFO, logger="importer.inbox_server")
    evil = "evil.example:9926"
    token = form_token(inbox)
    status, headers, body = browser_request(inbox, "/?private-query", headers={"Host": evil})
    assert (status, body, headers["Server"]) == (421, "", "recipe-inbox")
    status, _, body = browser_request(
        inbox, "/submit", body={"csrf": token, "url": video()},
        headers={"Host": evil, "Origin": f"http://{evil}", "Content-Type": "application/x-www-form-urlencoded"},
    )
    assert (status, body) == (421, "")
    status, _, body = browser_request(
        inbox, HEARTBEAT, body='{"version":"0.1.0","ollama":"up"}',
        headers={"Host": evil, "Authorization": f"Bearer {TOKEN}", "Content-Type": "application/json"},
    )
    assert (status, body) == (421, "")
    assert inbox.store.snapshot()[0]["last_seen"] is None
    assert not inbox.store.snapshot()[1]
    assert request(inbox, HEARTBEAT, {"version": "0.1.0", "ollama": "up"})[0] == 200
    assert browser_request(inbox, "/healthz", headers={"Host": "localhost:8000"})[::2] == (200, "")

    for hosts in ([], [HOST, HOST], [HOST, evil]):
        with closing(HTTPConnection(*inbox.server_address, timeout=5)) as connection:
            connection.putrequest("GET", "/", skip_host=True)
            for host in hosts:
                connection.putheader("Host", host)
            connection.endheaders()
            response = connection.getresponse()
            assert (response.status, response.read()) == (421, b"")
    assert browser_request(inbox, "/")[1]["Server"] == "recipe-inbox"
    assert f"POST {HEARTBEAT} 421" in caplog.messages
    assert "POST /submit 421" in caplog.messages
    assert "private-query" not in caplog.text and evil not in caplog.text


def test_inbox_page_caps_rows_and_reports_full_queue(inbox, monkeypatch):
    monkeypatch.setattr("importer.inbox_server._QUEUE_LIMIT", 51)
    for index in range(51):
        inbox.store.submit(video(index))
    page = browser_request(inbox, "/")[2]
    assert "Showing 50 of 51 jobs." in page
    assert "00000000050" in page and "00000000000" not in page
    form_post(inbox, "/submit", {"csrf": form_token(inbox), "url": video(51)}, "full", Origin=origin(inbox))


def test_inbox_form_token_survives_restart(config, clock, monkeypatch):
    monkeypatch.setattr("importer.inbox_server.mealie_available", lambda url: False)
    with serving(InboxServer(config, clock=clock)) as server:
        token = form_token(server)
    with serving(InboxServer(config, clock=clock)) as server:
        form_post(server, "/pause", {"csrf": token}, "paused", Origin=origin(server))
        assert server.store.snapshot()[0]["paused"]


def test_mealie_probe_uses_only_the_unauthenticated_about_endpoint():
    requests = []

    class MealieHandler(BaseHTTPRequestHandler):
        def do_GET(self):
            requests.append((self.path, self.headers.get("Authorization")))
            if len(requests) == 1:
                self.send_response(200)
            else:
                self.send_response(302)
                self.send_header("Location", "/elsewhere")
            self.end_headers()

        def log_message(self, format, *args):
            pass

    with serving(ThreadingHTTPServer(("127.0.0.1", 0), MealieHandler)) as server:
        host, port = server.server_address
        url = f"http://{host}:{port}"
        assert mealie_available(url)
        assert not mealie_available(url)
    assert requests == [("/api/app/about", None)] * 2


def test_sigterm_stops_the_server_cleanly_and_keeps_the_queue(tmp_path, config):
    InboxStore(config).submit(video())
    with closing(socket.socket()) as probe:
        probe.bind(("127.0.0.1", 0))
        port = probe.getsockname()[1]
    root = Path(__file__).resolve().parents[1]
    env = {
        "PATH": os.environ.get("PATH", ""), "INBOX_WORKER_TOKEN": TOKEN, "INBOX_ALLOWED_HOSTS": HOST,
        "MEALIE_BASE_URL": MEALIE, "INBOX_DB": str(config.db), "INBOX_BIND": "127.0.0.1",
        "INBOX_BIND_PORT": str(port),
    }
    server = subprocess.Popen(
        [sys.executable, "-I", "-c", "import sys; sys.path.insert(0, sys.argv[1]); "
         "import importer.inbox_server as s; s.main()", str(root)],
        env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
    )
    try:
        for _ in range(200):
            try:
                socket.create_connection(("127.0.0.1", port), timeout=0.1).close()
                break
            except OSError:
                sleep(0.05)
        else:
            pytest.fail("the inbox did not start listening")
        server.send_signal(signal.SIGTERM)
        assert server.wait(timeout=5) == 0
    finally:
        server.kill()
        server.wait()
    assert [row["state"] for row in InboxStore(config).snapshot()[1]] == ["queued"]


def test_inbox_import_uses_only_standard_library():
    root = Path(__file__).resolve().parents[1]
    subprocess.run(
        [sys.executable, "-I", "-c", """
import sys
sys.path.insert(0, sys.argv[1])
import importer.inbox_server
assert 'httpx' not in sys.modules
assert 'pydantic' not in sys.modules
assert {name for name in sys.modules if name.startswith('importer.')} == {
    'importer.inbox_server', 'importer.prompt_budget', 'importer.sources',
}
""", str(root)],
        check=True,
    )
