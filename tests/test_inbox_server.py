import json
import logging
import sqlite3
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing, contextmanager
from dataclasses import replace
from http.client import HTTPConnection
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from threading import Barrier, Thread

import pytest

from importer.inbox_server import Config, InboxError, InboxServer, InboxStore, mealie_available
from importer.sources import SourceError

TOKEN = "worker-token-for-local-tests-only"
MEALIE = "https://recipes.example.test/library"
RECIPE = f"{MEALIE}/g/home/r/soup"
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
    env = {"MEALIE_BASE_URL": MEALIE}
    for token in ("", "short", " " * 32):
        with pytest.raises(ValueError, match="INBOX_WORKER_TOKEN"):
            Config.from_env({**env, "INBOX_WORKER_TOKEN": token})

    config = Config.from_env({**env, "INBOX_WORKER_TOKEN": TOKEN})
    assert config.db == Path("/data/inbox.db")
    assert (config.bind, config.port) == ("0.0.0.0", 8000)
    assert config.mealie_url == "http://mealie:9000"
    with pytest.raises(ValueError, match="INBOX_WORKER_TOKEN"):
        InboxServer(replace(config, token="", db=tmp_path / "inbox.db"))


def test_migrate_empty_file_and_preserve_existing_state(config, clock):
    config.db.touch()
    store = InboxStore(config, clock=clock)
    job_id = store.submit(video())
    store.set_paused(True)
    with closing(sqlite3.connect(config.db)) as db:
        assert db.execute("PRAGMA user_version").fetchone() == (1,)
    reopened = InboxStore(config, clock=clock)
    assert reopened.snapshot() == store.snapshot()
    assert job(reopened, job_id)["created_at"] == clock.now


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
    headers = {"Content-Type": media_type}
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
