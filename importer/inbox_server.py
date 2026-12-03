"""HomeLab inbox store and HTTP interface (ADR 0010).

GET /healthz returns 200 with no body and needs no authentication.
Worker routes are POSTs with Authorization: Bearer <INBOX_WORKER_TOKEN> and
an application/json object of at most 4096 bytes:

* /api/worker/heartbeat accepts {"version": str, "ollama": "up" | "down",
  "problem": str | null (optional), "idle": bool (optional, defaults to true)}.
  Returns 200 {"paused": bool, "due": bool}. An idle heartbeat recovers stale
  claims. Send idle=false while working. Due indicates a due job and no
  outstanding claim; check paused separately before starting work.
* /api/worker/claim accepts {}. Returns 200 {"id": int, "url": str,
  "claim_id": str}, or 204 with no body when it cannot claim.
* /api/worker/jobs/<id>/result accepts {"claim_id": str, "outcome": str,
  "recipe_url": str} for imported/skipped, or {"claim_id": str,
  "outcome": "failed", "reason": str}. Returns 204, including an accepted
  report retried for the same claim, without applying it again.

Errors have no body: 400 invalid request, 401 missing/invalid token, 404
unknown path or job, 405 unsupported method, 408 body timeout, 409 stale
claim, 413 body too large, 415 wrong media type, 503 store unavailable.

Run with ``python -m importer.inbox_server``. Set INBOX_WORKER_TOKEN and
MEALIE_BASE_URL. Optional INBOX_DB, INBOX_MEALIE_URL, INBOX_BIND and
INBOX_BIND_PORT configure the data file, Mealie probe URL and listen address.
INBOX_BIND_PORT is the container port; Compose sets its published port separately.
"""

from __future__ import annotations

import hmac
import json
import logging
import os
import re
import secrets
import sqlite3
from collections.abc import Callable, Iterator, Mapping
from contextlib import closing, contextmanager
from dataclasses import dataclass
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from time import time
from urllib.parse import unquote, urlsplit
from urllib.request import HTTPRedirectHandler, ProxyHandler, build_opener

from importer.sources import canonicalise_url

_LOG = logging.getLogger(__name__)
_DAY = 24 * 60 * 60
_QUEUE_LIMIT = 200
_BODY_LIMIT = 4096
_TOKEN = re.compile(r"[A-Za-z0-9._~+/-]+=*")
_CREDENTIAL = re.compile(
    r"""(?ix)
    \bauthorization['"]?\s*[:=]\s*["']?(?:bearer\s+)?[^\s"',;]+
    | \bbearer\s+[^\s"',;]+
    | \b[\w-]*token['"]?\s*[:=]\s*["']?[^\s"',;&]+
    | [A-Za-z0-9_~+/-][A-Za-z0-9._~+/-]{31,}=*
    """
)
_HEARTBEAT = "/api/worker/heartbeat"
_CLAIM = "/api/worker/claim"
_RESULT = re.compile(r"/api/worker/jobs/([1-9][0-9]{0,18})/result")


class InboxError(ValueError):
    """A validation or state conflict that a caller can present to the user."""

    def __init__(self, status: int, message: str) -> None:
        super().__init__(message)
        self.status = status


def _http_base(value: str) -> str:
    parts = urlsplit(value)
    _ = parts.port  # The port is validated only when this property is read.
    if (
        parts.scheme not in ("http", "https") or not parts.hostname or parts.username is not None
        or any(ord(char) <= 32 or ord(char) == 127 for char in value)
        or any(char in value for char in "\\?#")
    ):
        raise ValueError("Expected an HTTP(S) base URL without credentials, query or fragment.")
    return value.rstrip("/")


@dataclass(frozen=True)
class Config:
    token: str
    mealie_base_url: str
    mealie_url: str
    db: Path
    bind: str
    port: int

    @classmethod
    def from_env(cls, env: Mapping[str, str]) -> Config:
        token = env.get("INBOX_WORKER_TOKEN", "")
        if len(token) < 32 or not _TOKEN.fullmatch(token):
            raise ValueError("INBOX_WORKER_TOKEN must be a Bearer token of at least 32 characters.")
        return cls(
            token,
            _http_base(env.get("MEALIE_BASE_URL", "")),
            _http_base(env.get("INBOX_MEALIE_URL", "http://mealie:9000")),
            Path(env.get("INBOX_DB", "/data/inbox.db")),
            env.get("INBOX_BIND", "0.0.0.0"),
            int(env.get("INBOX_BIND_PORT", "8000")),
        )


class _NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def mealie_available(base_url: str) -> bool:
    """Check only the configured unauthenticated Mealie endpoint."""
    opener = build_opener(ProxyHandler({}), _NoRedirect())
    try:
        with opener.open(f"{base_url}/api/app/about", timeout=3) as response:
            return response.status == 200
    except OSError:
        return False


class InboxStore:
    """SQLite state transitions. Timestamps are UTC Unix seconds."""

    def __init__(self, config: Config, *, clock: Callable[[], float] = time) -> None:
        self.config = config
        self.clock = clock
        with self._transaction() as db:
            version = db.execute("PRAGMA user_version").fetchone()[0]
            if version == 0:
                db.execute("""
                    CREATE TABLE jobs (
                        id INTEGER PRIMARY KEY AUTOINCREMENT,
                        video_id TEXT NOT NULL,
                        url TEXT NOT NULL,
                        state TEXT NOT NULL CHECK (state IN ('queued', 'running', 'done', 'failed')),
                        outcome TEXT CHECK (outcome IN ('imported', 'skipped')),
                        recipe_url TEXT,
                        reason TEXT,
                        attempts INTEGER NOT NULL DEFAULT 0,
                        next_attempt_at INTEGER,
                        created_at INTEGER NOT NULL,
                        claimed_at INTEGER,
                        finished_at INTEGER,
                        claim_id TEXT
                    )
                """)
                db.execute("""
                    CREATE UNIQUE INDEX jobs_active_video ON jobs (video_id)
                    WHERE state IN ('queued', 'running')
                """)
                db.execute("""
                    CREATE TABLE worker (
                        id INTEGER PRIMARY KEY CHECK (id = 1),
                        paused INTEGER NOT NULL DEFAULT 0,
                        last_seen INTEGER,
                        version TEXT,
                        ollama TEXT CHECK (ollama IN ('up', 'down')),
                        problem TEXT
                    )
                """)
                db.execute("INSERT INTO worker (id) VALUES (1)")
                db.execute("PRAGMA user_version = 1")
            elif version != 1:
                raise ValueError("Unsupported inbox database schema version.")
            self._prune(db, int(self.clock()))

    @contextmanager
    def _transaction(self, *, write: bool = True) -> Iterator[sqlite3.Connection]:
        # A connection per transaction, with sqlite3's busy timeout set to five seconds.
        with closing(sqlite3.connect(self.config.db, timeout=5)) as db, db:
            db.row_factory = sqlite3.Row
            db.execute("BEGIN IMMEDIATE" if write else "BEGIN")
            yield db

    @staticmethod
    def _prune(db: sqlite3.Connection, now: int) -> None:
        db.execute("DELETE FROM jobs WHERE state = 'done' AND finished_at < ?", (now - 30 * _DAY,))

    @staticmethod
    def _check_queue_room(db: sqlite3.Connection, video_id: str) -> None:
        active = "state IN ('queued', 'running')"
        if db.execute(f"SELECT 1 FROM jobs WHERE {active} AND video_id = ?", (video_id,)).fetchone():
            raise InboxError(409, "That video is already queued or running.")
        # Reserve the running job's slot so it can always go back on the queue.
        if db.execute(f"SELECT count(*) FROM jobs WHERE {active}").fetchone()[0] >= _QUEUE_LIMIT:
            raise InboxError(409, "The inbox queue is full.")

    def snapshot(self) -> tuple[dict, list[dict]]:
        """Return the worker row (including Pause) and jobs for the inbox page."""
        with self._transaction(write=False) as db:
            worker = dict(db.execute("SELECT * FROM worker").fetchone())
            worker["paused"] = bool(worker["paused"])
            jobs = [dict(job) for job in db.execute("SELECT * FROM jobs ORDER BY id DESC")]
            return worker, jobs

    def submit(self, url: str) -> int:
        url = canonicalise_url(url)
        video_id = url.rsplit("=", 1)[1]
        with self._transaction() as db:
            now = int(self.clock())
            self._check_queue_room(db, video_id)
            self._prune(db, now)
            return db.execute("""
                INSERT INTO jobs (video_id, url, state, created_at, next_attempt_at)
                VALUES (?, ?, 'queued', ?, ?)
            """, (video_id, url, now, now)).lastrowid

    def heartbeat(
        self, version: str, ollama: str, *, problem: str | None = None, idle: bool = True,
    ) -> dict[str, bool]:
        version = self._diagnostic(version, 100)
        if not version or ollama not in ("up", "down") or type(idle) is not bool:
            raise InboxError(400, "Invalid heartbeat.")
        problem = None if problem is None else self._diagnostic(problem)
        with self._transaction() as db:
            now = int(self.clock())
            if idle:
                db.execute("""
                    UPDATE jobs SET state = 'queued', claim_id = NULL, claimed_at = NULL, next_attempt_at = ?
                    WHERE state = 'running' AND claimed_at < ?
                """, (now, now - 3 * 60 * 60))
            self._prune(db, now)
            db.execute("""
                UPDATE worker SET last_seen = ?, version = ?, ollama = ?, problem = ? WHERE id = 1
            """, (now, version, ollama, problem))
            paused = db.execute("SELECT paused FROM worker").fetchone()[0]
            return {"paused": bool(paused), "due": self._due_job(db, now) is not None}

    @staticmethod
    def _due_job(db: sqlite3.Connection, now: int) -> sqlite3.Row | None:
        return db.execute("""
            SELECT id, url FROM jobs WHERE state = 'queued' AND next_attempt_at <= ?
            AND NOT EXISTS (SELECT 1 FROM jobs WHERE state = 'running')
            ORDER BY next_attempt_at, id LIMIT 1
        """, (now,)).fetchone()

    def claim(self) -> dict | None:
        with self._transaction() as db:
            if db.execute("SELECT paused FROM worker").fetchone()[0]:
                return None
            now = int(self.clock())
            job = self._due_job(db, now)
            if job is None:
                return None
            claim_id = secrets.token_hex(16)
            db.execute("""
                UPDATE jobs SET state = 'running', claim_id = ?, claimed_at = ?, next_attempt_at = NULL
                WHERE id = ?
            """, (claim_id, now, job["id"]))
            return {"id": job["id"], "url": job["url"], "claim_id": claim_id}

    def result(
        self, job_id: int, claim_id: str, outcome: str, *,
        recipe_url: str | None = None, reason: str | None = None,
    ) -> None:
        if not isinstance(claim_id, str) or not re.fullmatch(r"[a-f0-9]{32}", claim_id):
            raise InboxError(400, "Invalid claim ID.")
        if outcome in ("imported", "skipped") and reason is None:
            if not self._valid_recipe_url(recipe_url):
                raise InboxError(400, "Expected a recipe URL under MEALIE_BASE_URL.")
        elif outcome == "failed" and recipe_url is None:
            reason = self._diagnostic(reason)
        else:
            raise InboxError(400, "Invalid result.")

        with self._transaction() as db:
            job = self._job(db, job_id)
            if job["claim_id"] != claim_id:
                raise InboxError(409, "The claim is no longer current.")
            if job["state"] != "running":
                return  # Keep the first accepted result, including one that requeued the job.
            now = int(self.clock())
            attempts = job["attempts"] + 1
            if outcome == "failed":
                state = "failed" if attempts >= 3 else "queued"
                next_attempt = now + _DAY if state == "queued" else None
                db.execute("""
                    UPDATE jobs SET state = ?, attempts = ?, reason = ?, next_attempt_at = ?, finished_at = ?
                    WHERE id = ?
                """, (state, attempts, reason, next_attempt, now if state == "failed" else None, job_id))
            else:
                db.execute("""
                    UPDATE jobs SET state = 'done', attempts = ?, outcome = ?, recipe_url = ?,
                        reason = NULL, finished_at = ?
                    WHERE id = ?
                """, (attempts, outcome, recipe_url, now, job_id))

    @staticmethod
    def _job(db: sqlite3.Connection, job_id: int) -> sqlite3.Row:
        job = db.execute("SELECT * FROM jobs WHERE id = ?", (job_id,)).fetchone()
        if job is None:
            raise InboxError(404, "Job not found.")
        return job

    def _diagnostic(self, value: str, limit: int = 500) -> str:
        if not isinstance(value, str):
            raise InboxError(400, "Expected diagnostic text.")
        text = value.replace(self.config.token, "[redacted]")
        text = _CREDENTIAL.sub("[redacted]", text)
        return " ".join(text.split()).encode("utf-8", "replace").decode("utf-8")[:limit]

    def _valid_recipe_url(self, url: str | None) -> bool:
        base = self.config.mealie_base_url + "/"
        if not isinstance(url, str) or not url.startswith(base) or url == base:
            return False
        if (
            any(ord(char) <= 32 or ord(char) == 127 for char in url)
            or any(char in url for char in "\\?#")
            or self.config.token in url
        ):
            return False
        try:
            path = unquote(urlsplit(url).path, errors="strict")
            url.encode("utf-8")
        except ValueError:
            return False
        return (
            not any(ord(char) < 32 or ord(char) == 127 or char in "\\%" for char in path)
            and not {".", ".."}.intersection(path.split("/"))
        )

    def set_paused(self, paused: bool) -> None:
        with self._transaction() as db:
            db.execute("UPDATE worker SET paused = ? WHERE id = 1", (int(paused),))

    def run_now(self) -> None:
        with self._transaction() as db:
            db.execute("UPDATE jobs SET next_attempt_at = ? WHERE state = 'queued'", (int(self.clock()),))

    def retry(self, job_id: int) -> None:
        with self._transaction() as db:
            job = self._job(db, job_id)
            if job["state"] != "failed":
                raise InboxError(409, "Only failed jobs can be retried.")
            self._check_queue_room(db, job["video_id"])
            db.execute("""
                UPDATE jobs SET state = 'queued', attempts = 0, reason = NULL, next_attempt_at = ?,
                    claim_id = NULL, claimed_at = NULL, finished_at = NULL WHERE id = ?
            """, (int(self.clock()), job_id))

    def remove(self, job_id: int) -> None:
        """Remove an inactive record; a running import cannot be cancelled here."""
        with self._transaction() as db:
            if self._job(db, job_id)["state"] == "running":
                raise InboxError(409, "A running job can only be removed after it finishes.")
            db.execute("DELETE FROM jobs WHERE id = ?", (job_id,))


class InboxServer(ThreadingHTTPServer):
    def __init__(self, config: Config, *, clock: Callable[[], float] = time) -> None:
        if len(config.token) < 32 or not _TOKEN.fullmatch(config.token):
            raise ValueError("INBOX_WORKER_TOKEN must be a Bearer token of at least 32 characters.")
        self.config = config
        self.store = InboxStore(config, clock=clock)
        super().__init__((config.bind, config.port), InboxHandler)


class InboxHandler(BaseHTTPRequestHandler):
    server: InboxServer
    timeout = 5

    def _path(self) -> str:
        return self.path.partition("?")[0]

    def handle(self) -> None:
        try:
            super().handle()
        except ConnectionError:
            pass  # The client disconnected; do not log its address or raw request.

    def do_GET(self) -> None:
        path = self._path()
        if path in (_HEARTBEAT, _CLAIM) or _RESULT.fullmatch(path):
            self._reply(405)
        else:
            self._reply(200 if path == "/healthz" else 404)

    def do_POST(self) -> None:
        path = self._path()
        match = _RESULT.fullmatch(path)
        if path not in (_HEARTBEAT, _CLAIM) and match is None:
            self._reply(405 if path == "/healthz" else 404)
            return
        authorization = self.headers.get_all("Authorization", [])
        if len(authorization) != 1 or not hmac.compare_digest(
            authorization[0].encode("latin-1"), f"Bearer {self.server.config.token}".encode("ascii"),
        ):
            self._reply(401)
            return

        store = self.server.store
        try:
            body = self._json_body()
            if path == _HEARTBEAT:
                self._reply(200, store.heartbeat(**body))
            elif path == _CLAIM:
                if body:
                    raise InboxError(400, "Expected an empty JSON object.")
                job = store.claim()
                self._reply(204 if job is None else 200, job)
            else:
                store.result(int(match[1]), **body)
                self._reply(204)
        except InboxError as error:
            self._reply(error.status)
        except (TypeError, OverflowError):
            self._reply(400)
        except sqlite3.Error:
            self._reply(503)

    def _json_body(self) -> dict:
        lengths = self.headers.get_all("Content-Length", [])
        if "Transfer-Encoding" in self.headers or len(lengths) != 1 or not re.fullmatch(r"[0-9]+", lengths[0]):
            raise InboxError(400, "Expected one Content-Length and no Transfer-Encoding.")
        length = lengths[0].lstrip("0") or "0"
        if len(length) > 4 or int(length) > _BODY_LIMIT:
            raise InboxError(413, "Request body too large.")
        if self.headers.get_content_type() != "application/json":
            raise InboxError(415, "Expected application/json.")
        try:
            raw = self.rfile.read(int(length))
            body = json.loads(raw.decode("utf-8"))
        except TimeoutError:
            raise InboxError(408, "Request body timed out.") from None
        except (ValueError, RecursionError):
            raise InboxError(400, "Invalid JSON.") from None
        if len(raw) != int(length) or not isinstance(body, dict):
            raise InboxError(400, "Expected a complete JSON object.")
        return body

    def _reply(self, status: int, body: dict | None = None) -> None:
        payload = b"" if body is None else json.dumps(body).encode("utf-8")
        self.send_response(status)
        if status != 204:
            self.send_header("Content-Length", str(len(payload)))
        if body is not None:
            self.send_header("Content-Type", "application/json")
        if status == 401:
            self.send_header("WWW-Authenticate", "Bearer")
        if status == 405:
            path = self._path() if hasattr(self, "path") else ""
            self.send_header("Allow", "POST" if path in (_HEARTBEAT, _CLAIM) or _RESULT.fullmatch(path) else "GET")
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        if payload:
            self.wfile.write(payload)

    def send_error(self, code, message=None, explain=None):
        # BaseHTTPRequestHandler uses 501 for any method without a handler.
        self._reply(405 if code == 501 else code)

    def log_request(self, code="-", size="-"):
        method = self.command if self.command in ("GET", "POST", "HEAD", "PUT", "DELETE", "PATCH", "OPTIONS") else "-"
        path = self._path() if hasattr(self, "path") else ""
        if path not in ("/", "/healthz", _HEARTBEAT, _CLAIM) and not _RESULT.fullmatch(path):
            path = "-"
        _LOG.info("%s %s %s", method, path, code)

    def log_message(self, format, *args):
        # Default diagnostics can include the raw request line or exception.
        pass


def main() -> None:
    logging.basicConfig(level=logging.INFO, format="%(message)s")
    try:
        config = Config.from_env(os.environ)
        with InboxServer(config) as server:
            server.serve_forever()
    except (ValueError, OSError, sqlite3.Error, OverflowError):
        raise SystemExit("Cannot start inbox: check its environment, bind address and database.") from None
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()
