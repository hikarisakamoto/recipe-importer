"""HomeLab inbox store and HTTP interface (ADR 0010).

GET /healthz returns 200 with no body and needs no authentication.
Worker routes are POSTs with Authorization: Bearer <INBOX_WORKER_TOKEN> and
an application/json object of at most 4096 bytes:

* /api/worker/heartbeat accepts {"version": str, "ollama": "up" | "down",
  "problem": str | null (optional), "idle": bool (optional, defaults to true)}.
  Returns 200 {"paused": bool, "due": bool}. An idle heartbeat immediately
  requeues interrupted claims. Send idle=false while working. Due indicates a
  due job and no outstanding claim; check paused separately before starting work.
* /api/worker/claim accepts {}. Returns 200 {"id": int, "url": str,
  "claim_id": str}, or 204 with no body when it cannot claim.
* /api/worker/jobs/<id>/result accepts {"claim_id": str, "outcome": str,
  "recipe_url": str} for imported/skipped, or {"claim_id": str,
  "outcome": "failed", "reason": str}. Returns 204, including an accepted
  report retried for the same claim, without applying it again.

Errors have no body: 400 invalid request, 401 missing/invalid token, 404
unknown path or job, 405 unsupported method, 408 body timeout, 409 stale
claim, 413 body too large, 415 wrong media type, 503 store unavailable.

Run with ``python -m importer.inbox_server``. Set INBOX_WORKER_TOKEN,
INBOX_ALLOWED_HOSTS and MEALIE_BASE_URL. Optional INBOX_DB, INBOX_MEALIE_URL, INBOX_BIND and
INBOX_BIND_PORT configure the data file, Mealie probe URL and listen address.
INBOX_BIND_PORT is the container port; Compose sets its published port separately.

Optional INBOX_WORKER_START=<pc-host>:<port> makes the inbox ask the PC to run its worker (ADR 0011):
it opens and closes a TCP connection to that address, with no data, while a job is due. It tries again
every INBOX_WORKER_START_INTERVAL seconds (default 300) and stops after INBOX_WORKER_START_TRIES tries
(default 6) until Queue video, Run now, Retry or Resume. Unset, the inbox never connects to the PC.
"""

from __future__ import annotations

import hmac
import json
import logging
import os
import re
import secrets
import signal
import socket
import sqlite3
import threading
from collections.abc import Callable, Iterator, Mapping
from contextlib import closing, contextmanager
from dataclasses import dataclass
from datetime import UTC, datetime
from html import escape
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from ipaddress import IPv6Address
from pathlib import Path
from time import time
from urllib.parse import parse_qs, unquote, urlsplit
from urllib.request import HTTPRedirectHandler, ProxyHandler, build_opener

from importer.sources import SourceError, canonicalise_url

_LOG = logging.getLogger(__name__)
_DAY = 24 * 60 * 60
_QUEUE_LIMIT = 200
_BODY_LIMIT = 4096
_CSRF_TTL = 12 * 60 * 60
_PAGE_LIMIT = 50
_START_TIMEOUT = 3
_START_CHECK = 30  # Seconds between looks at the queue for a job that became due by itself.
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
_ACTIONS = ("/submit", "/pause", "/resume", "/run-now")
_JOB_ACTION = re.compile(r"/jobs/([1-9][0-9]{0,18})/(retry|remove)")
_HOST = re.compile(r"([a-zA-Z0-9.-]+|\[[0-9a-fA-F:.]+\])(?::([1-9][0-9]{0,4}))?")
_HOST_LABEL = re.compile(r"[a-zA-Z0-9](?:[a-zA-Z0-9-]{0,61}[a-zA-Z0-9])?")
_MESSAGES = {
    "queued": "Video queued.",
    "duplicate": "That video is already queued or running.",
    "full": "The inbox queue is full.",
    "invalid": "Paste a valid YouTube video URL.",
    "paused": "Inbox paused.",
    "resumed": "Inbox resumed.",
    "run-now": "Queued jobs are due at the PC’s next run, as long as the inbox is resumed.",
    "retried": "Job queued for retry.",
    "removed": "Job removed.",
    "missing": "Job not found.",
    "conflict": "This action is unavailable for the job’s current state.",
    "forbidden": "Form verification failed. Open the inbox again before retrying.",
    "bad-form": "Invalid form submission.",
    "too-large": "The form exceeds 4 KiB.",
    "unavailable": "The inbox is temporarily unavailable.",
}


class InboxError(ValueError):
    """A validation or state conflict that a caller can present to the user."""

    def __init__(self, status: int, message: str, *, flag: str | None = None) -> None:
        super().__init__(message)
        self.status = status
        self.flag = flag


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


def _validate_hosts(hosts: tuple[str, ...]) -> None:
    if not hosts:
        raise ValueError("INBOX_ALLOWED_HOSTS must contain at least one host.")
    for value in hosts:
        match = _HOST.fullmatch(value)
        if match:
            host, port = match.groups()
            if port is None or int(port) <= 65535:
                if host.startswith("["):
                    try:
                        IPv6Address(host[1:-1])
                    except ValueError:
                        pass
                    else:
                        continue
                elif len(host.removesuffix(".")) <= 253 and all(
                    _HOST_LABEL.fullmatch(label) for label in host.removesuffix(".").split(".")
                ):
                    continue
        raise ValueError("INBOX_ALLOWED_HOSTS must contain comma-separated host[:port] values.")


@dataclass(frozen=True)
class Config:
    token: str
    mealie_base_url: str
    mealie_url: str
    db: Path
    bind: str
    port: int
    allowed_hosts: tuple[str, ...]
    worker_start: tuple[str, int] | None = None
    start_interval: int = 300
    start_tries: int = 6

    @classmethod
    def from_env(cls, env: Mapping[str, str]) -> Config:
        token = env.get("INBOX_WORKER_TOKEN", "")
        if len(token) < 32 or not _TOKEN.fullmatch(token):
            raise ValueError("INBOX_WORKER_TOKEN must be a Bearer token of at least 32 characters.")
        allowed_hosts = tuple(host.strip() for host in env.get("INBOX_ALLOWED_HOSTS", "").split(","))
        _validate_hosts(allowed_hosts)
        worker_start = None
        if address := env.get("INBOX_WORKER_START", "").strip():
            match = _HOST.fullmatch(address)
            if not match or match[2] is None or int(match[2]) > 65535:
                raise ValueError("INBOX_WORKER_START must be host:port.")
            worker_start = (match[1].strip("[]"), int(match[2]))
        # An empty value means the default, as Compose passes unset settings.
        start_interval = int(env.get("INBOX_WORKER_START_INTERVAL") or 300)
        start_tries = int(env.get("INBOX_WORKER_START_TRIES") or 6)
        if start_interval < 1 or start_tries < 1:
            raise ValueError("INBOX_WORKER_START_INTERVAL and INBOX_WORKER_START_TRIES must be at least 1.")
        return cls(
            token,
            _http_base(env.get("MEALIE_BASE_URL", "")),
            _http_base(env.get("INBOX_MEALIE_URL", "http://mealie:9000")),
            Path(env.get("INBOX_DB", "/data/inbox.db")),
            env.get("INBOX_BIND", "0.0.0.0"),
            int(env.get("INBOX_BIND_PORT", "8000")),
            allowed_hosts,
            worker_start,
            start_interval,
            start_tries,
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
            if version < 2:
                db.execute("""
                    CREATE TABLE inbox_secret (
                        id INTEGER PRIMARY KEY CHECK (id = 1),
                        csrf_key BLOB NOT NULL
                    )
                """)
                db.execute("INSERT INTO inbox_secret VALUES (1, ?)", (secrets.token_bytes(32),))
                db.execute("PRAGMA user_version = 2")
            elif version != 2:
                raise ValueError("Unsupported inbox database schema version.")
            self.csrf_key = db.execute("SELECT csrf_key FROM inbox_secret WHERE id = 1").fetchone()[0]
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
            raise InboxError(409, _MESSAGES["duplicate"], flag="duplicate")
        # Reserve the running job's slot so it can always go back on the queue.
        if db.execute(f"SELECT count(*) FROM jobs WHERE {active}").fetchone()[0] >= _QUEUE_LIMIT:
            raise InboxError(409, _MESSAGES["full"], flag="full")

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
                    WHERE state = 'running'
                """, (now,))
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

    def waiting(self) -> tuple[bool, bool]:
        """Return (paused, due): due means a queued job is due and no job is running."""
        with self._transaction(write=False) as db:
            paused = bool(db.execute("SELECT paused FROM worker").fetchone()[0])
            return paused, self._due_job(db, int(self.clock())) is not None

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


def _connect(address: tuple[str, int]) -> None:
    socket.create_connection(address, timeout=_START_TIMEOUT).close()


class WorkerStart:
    """Ask the PC to run its worker: opening a connection to its start port is the whole signal (ADR 0011).

    A round is at most ``start_tries`` signals, ``start_interval`` seconds apart, sent while the inbox is
    not paused, a queued job is due and no job is running. The round ends when that stops being true.
    After the last try the inbox waits for ``new_round``. The count is in memory: a restart starts a new round.
    """

    def __init__(self, store: InboxStore, *, connect: Callable[[tuple[str, int]], None] = _connect) -> None:
        self.store = store
        self.config = store.config
        self._connect = connect
        self._lock = threading.Lock()
        self._wake = threading.Event()
        self._closed = False
        self._now = False
        self.tries = 0
        self.last_try: int | None = None
        self.answered: bool | None = None  # None while the try is under way.

    def new_round(self) -> None:
        """Start again from the first try and signal at once, even with a job marked running.

        That one signal is what recovers a job left running by an interrupted import: the worker it
        starts requeues the job with its first heartbeat.
        """
        with self._lock:
            self.tries = 0
            self._now = True
        self._wake.set()

    def step(self) -> None:
        """Send one signal if one is due."""
        config = self.config
        if config.worker_start is None:
            return
        paused, due = self.store.waiting()
        now = int(self.store.clock())
        with self._lock:
            forced, self._now = self._now, False
            if paused or not (due or forced):
                self.tries = 0
                return
            if not forced and (
                self.tries >= config.start_tries
                or (self.tries and now - self.last_try < config.start_interval)
            ):
                return
            self.tries += 1
            tries = self.tries
            self.last_try, self.answered = now, None
        try:
            self._connect(config.worker_start)
        except (OSError, UnicodeError):  # UnicodeError: a host name that cannot be encoded.
            answered = False
        else:
            answered = True
        with self._lock:
            self.answered = answered
        _LOG.info("Worker start signal %d/%d: %s", tries, config.start_tries, "sent" if answered else "no answer")

    def status(self) -> str:
        """The page's few words about the signal, or nothing when it is not configured."""
        config = self.config
        if config.worker_start is None:
            return ""
        paused, due = self.store.waiting()
        with self._lock:
            tries, last_try, answered, pending = self.tries, self.last_try, self.answered, self._now
        if last_try is None:
            last = "none sent yet"
        else:
            at = datetime.fromtimestamp(last_try, UTC).strftime("%H:%M UTC")
            result = {None: "trying now", True: "the PC answered", False: "no answer"}[answered]
            last = f"last at {at}, {result}"
        if paused:
            return f"off while paused ({last})"
        if pending:
            return "trying now"
        if not due or not tries:
            return f"idle ({last})"
        if tries >= config.start_tries and answered is not None:  # the last try is over
            return f"stopped after {tries} tries ({last}). Press Run now to try again."
        return f"tried {tries} of {config.start_tries} ({last})"

    def run(self) -> None:
        while not self._closed:
            try:
                self.step()
            except sqlite3.Error:
                _LOG.warning("Worker start signal: the inbox store is unavailable")
            except Exception as error:  # Never let this thread end: nothing would signal the PC until a restart.
                _LOG.error("Worker start signal: unexpected %s", type(error).__name__)
            self._wake.wait(_START_CHECK)
            self._wake.clear()

    def close(self) -> None:
        self._closed = True
        self._wake.set()


def _csrf_token(key: bytes, now: int) -> str:
    timestamp = str(now)
    signature = hmac.digest(key, timestamp.encode("ascii"), "sha256").hex()
    return f"{timestamp}.{signature}"


def _valid_csrf(token: str, key: bytes, now: int) -> bool:
    if not re.fullmatch(r"[0-9]{1,19}\.[0-9a-f]{64}", token):
        return False
    timestamp = int(token.partition(".")[0])
    return 0 <= now - timestamp < _CSRF_TTL and hmac.compare_digest(token, _csrf_token(key, timestamp))


def _ago(seconds: int) -> str:
    for divisor, unit in ((_DAY, "day"), (3600, "hour"), (60, "minute")):
        if seconds >= divisor:
            count = seconds // divisor
            return f"{count} {unit}{'s' if count != 1 else ''} ago"
    return "just now"


def _action_form(path: str, label: str, token_field: str, *, disabled: bool = False) -> str:
    return (
        f'<form method="post" action="{escape(path)}">{token_field}'
        f'<button{" disabled" if disabled else ""}>{escape(label)}</button></form>'
    )


def _job_html(job: dict, now: int, token_field: str) -> str:
    job_id = job["id"]
    state = job["state"]
    next_attempt = job["next_attempt_at"]
    link = f'<a href="{escape(job["url"])}" rel="noreferrer">YouTube</a>'
    if state == "done" and job["recipe_url"]:
        link += f' · <a href="{escape(job["recipe_url"])}" rel="noreferrer">Recipe</a>'
    when = "—"
    if next_attempt is not None:
        when = "Due now" if next_attempt <= now else datetime.fromtimestamp(next_attempt, UTC).strftime(
            "%Y-%m-%d %H:%M UTC",
        )
    reason = f'<p>Reason: {escape(job["reason"])}</p>' if job["reason"] else ""
    actions = ""
    if state == "failed":
        actions = _action_form(f"/jobs/{job_id}/retry", "Retry", token_field)
    if state != "running":
        actions += _action_form(f"/jobs/{job_id}/remove", "Remove", token_field)
    return f"""<li>
      <strong>{escape(state)}</strong> · {escape(job["video_id"])} · {link}
      <p>Attempts: {escape(str(job["attempts"]))} · Next attempt: {escape(when)}</p>
      {reason}<div class="actions">{actions}</div>
    </li>"""


def _inbox_html(store: InboxStore, fields: dict[str, list[str]], start: str = "") -> str:
    worker, jobs = store.snapshot()
    now = int(store.clock())
    token_field = f'<input type="hidden" name="csrf" value="{escape(_csrf_token(store.csrf_key, now))}">'
    mealie = "reachable" if mealie_available(store.config.mealie_url) else "unreachable"
    last_seen = worker["last_seen"]
    if any(job["state"] == "running" for job in jobs) or (last_seen is not None and now - last_seen < 180):
        pc = "online"
    elif last_seen is not None:
        pc = f"last seen {_ago(now - last_seen)}"
    else:
        pc = "never seen"
    ollama = worker["ollama"] or "unknown"
    problem = f'<p>Worker problem: {escape(worker["problem"])}</p>' if worker["problem"] else ""
    start = f"<p>Start signal: {escape(start)}</p>" if start else ""
    paused = worker["paused"]
    banner = "<p><strong>Paused</strong> — Resume to let the PC claim new jobs.</p>" if paused else ""
    toggle = _action_form("/resume", "Resume", token_field) if paused else _action_form("/pause", "Pause", token_field)
    run_now = _action_form("/run-now", "Run now", token_field, disabled=paused)
    message = _MESSAGES.get(fields.get("m", [""])[0])
    notice = f'<p role="status">{escape(message)}</p>' if message else ""
    prefill = escape(fields.get("url", [""])[0])
    rows = "".join(_job_html(job, now, token_field) for job in jobs[:_PAGE_LIMIT])
    return f"""<!doctype html>
<html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<meta name="referrer" content="strict-origin">
<title>Recipe inbox</title>
<style>
body {{ font: 1rem/1.5 system-ui, sans-serif; max-width: 42rem; margin: auto;
        padding: 1rem; overflow-wrap: anywhere; color-scheme: light dark; }}
form, p {{ margin: .5rem 0; }}
input[type=url] {{ width: 100%; box-sizing: border-box; margin: .25rem 0; }}
input, button {{ font: inherit; min-height: 44px; padding: .35rem .7rem; }}
.actions {{ display: flex; flex-wrap: wrap; gap: .5rem; }}
ol {{ padding-left: 1.5rem; }} li {{ margin-bottom: 1rem; }}
</style></head>
<body><main>
<h1>Recipe inbox</h1>
{notice}
<form method="post" action="/submit">
  {token_field}
  <label for="url">YouTube URL</label>
  <input type="url" id="url" name="url" inputmode="url" value="{prefill}" autofocus required>
  <button>Queue video</button>
</form>
<h2>Status</h2>
<p>Mealie: {escape(mealie)} · PC: {escape(pc)} · Ollama: {escape(ollama)}</p>
{start}{problem}{banner}
<div class="actions">{toggle}{run_now}</div>
<h2>Jobs</h2>
<p>Showing {escape(str(min(len(jobs), _PAGE_LIMIT)))} of {escape(str(len(jobs)))} jobs.</p>
<ol>{rows}</ol>
</main></body></html>"""


class InboxServer(ThreadingHTTPServer):
    def __init__(self, config: Config, *, clock: Callable[[], float] = time) -> None:
        if len(config.token) < 32 or not _TOKEN.fullmatch(config.token):
            raise ValueError("INBOX_WORKER_TOKEN must be a Bearer token of at least 32 characters.")
        _validate_hosts(config.allowed_hosts)
        self.config = config
        self.store = InboxStore(config, clock=clock)
        self.worker_start = WorkerStart(self.store)
        super().__init__((config.bind, config.port), InboxHandler)
        if config.worker_start is not None:
            threading.Thread(target=self.worker_start.run, name="worker-start", daemon=True).start()

    def server_close(self) -> None:
        self.worker_start.close()
        super().server_close()


class InboxHandler(BaseHTTPRequestHandler):
    server: InboxServer
    server_version = "recipe-inbox"
    sys_version = ""
    timeout = 5

    def version_string(self) -> str:
        return self.server_version

    def parse_request(self) -> bool:
        if not super().parse_request():
            return False
        if self.command == "GET" and self._path() == "/healthz":
            return True
        hosts = self.headers.get_all("Host", [])
        if len(hosts) != 1 or hosts[0] not in self.server.config.allowed_hosts:
            self._reply(421)
            return False
        return True

    def _path(self) -> str:
        return self.path.partition("?")[0]

    def handle(self) -> None:
        try:
            super().handle()
        except ConnectionError:
            pass  # The client disconnected; do not log its address or raw request.

    def do_GET(self) -> None:
        path = self._path()
        if path == "/":
            fields = parse_qs(self.path.partition("?")[2], keep_blank_values=True)
            try:
                html = _inbox_html(self.server.store, fields, self.server.worker_start.status())
            except sqlite3.Error:
                self._reply(503)
                return
            payload = html.encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(payload)))
            self.send_header(
                "Content-Security-Policy",
                "default-src 'none'; style-src 'unsafe-inline'; form-action 'self'; "
                "frame-ancestors 'none'; base-uri 'none'",
            )
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("Referrer-Policy", "no-referrer")
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(payload)
        elif path in (*_ACTIONS, _HEARTBEAT, _CLAIM) or _RESULT.fullmatch(path) or _JOB_ACTION.fullmatch(path):
            self._reply(405)
        else:
            self._reply(200 if path == "/healthz" else 404)

    def do_POST(self) -> None:
        path = self._path()
        job_action = _JOB_ACTION.fullmatch(path)
        if path in _ACTIONS or job_action:
            self._post_form(path, job_action)
            return
        match = _RESULT.fullmatch(path)
        if path not in (_HEARTBEAT, _CLAIM) and match is None:
            self._reply(405 if path in ("/", "/healthz") else 404)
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

    def _same_origin(self) -> bool:
        # parse_request already checked Host; this server only speaks HTTP.
        own = f"http://{self.headers['Host']}"
        origins = self.headers.get_all("Origin", [])
        if origins:
            return origins == [own]
        referers = self.headers.get_all("Referer", [])
        return len(referers) == 1 and (referers[0] == own or referers[0].startswith(f"{own}/"))

    def _post_form(self, path: str, job_action: re.Match[str] | None) -> None:
        store = self.server.store
        try:
            if not self._same_origin():
                raise InboxError(403, "Invalid form origin.", flag="forbidden")
            raw = self._read_body("application/x-www-form-urlencoded")
            form = parse_qs(raw.decode("utf-8"), keep_blank_values=True, errors="strict", max_num_fields=2)
            tokens = form.get("csrf", [])
            if len(tokens) != 1 or not _valid_csrf(tokens[0], store.csrf_key, int(store.clock())):
                raise InboxError(403, "Invalid form token.", flag="forbidden")
            if path == "/submit":
                urls = form.get("url", [])
                if len(urls) != 1:
                    flag = "invalid"
                else:
                    store.submit(urls[0])
                    flag = "queued"
            elif path in ("/pause", "/resume"):
                store.set_paused(path == "/pause")
                flag = "paused" if path == "/pause" else "resumed"
            elif path == "/run-now":
                store.run_now()
                flag = "run-now"
            elif job_action[2] == "retry":
                store.retry(int(job_action[1]))
                flag = "retried"
            else:
                store.remove(int(job_action[1]))
                flag = "removed"
            if flag in ("queued", "resumed", "run-now", "retried"):
                self.server.worker_start.new_round()
        except InboxError as error:
            flag = error.flag or {404: "missing", 409: "conflict", 413: "too-large"}.get(error.status, "bad-form")
        except SourceError:
            flag = "invalid"
        except (ValueError, OverflowError):
            flag = "bad-form"
        except sqlite3.Error:
            flag = "unavailable"
        self.send_response(303)
        self.send_header("Location", f"/?m={flag}")
        self.send_header("Content-Length", "0")
        self.send_header("Cache-Control", "no-store")
        self.end_headers()

    def _read_body(self, media_type: str) -> bytes:
        lengths = self.headers.get_all("Content-Length", [])
        if "Transfer-Encoding" in self.headers or len(lengths) != 1 or not re.fullmatch(r"[0-9]+", lengths[0]):
            raise InboxError(400, "Expected one Content-Length and no Transfer-Encoding.")
        length = lengths[0].lstrip("0") or "0"
        if len(length) > 4 or int(length) > _BODY_LIMIT:
            raise InboxError(413, "Request body too large.")
        if self.headers.get_content_type() != media_type:
            raise InboxError(415, "Unexpected media type.")
        try:
            raw = self.rfile.read(int(length))
        except TimeoutError:
            raise InboxError(408, "Request body timed out.") from None
        if len(raw) != int(length):
            raise InboxError(400, "Incomplete request body.")
        return raw

    def _json_body(self) -> dict:
        raw = self._read_body("application/json")
        try:
            body = json.loads(raw.decode("utf-8"))
        except (ValueError, RecursionError):
            raise InboxError(400, "Invalid JSON.") from None
        if not isinstance(body, dict):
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
            post_only = path in (*_ACTIONS, _HEARTBEAT, _CLAIM) or _RESULT.fullmatch(path) or _JOB_ACTION.fullmatch(path)
            self.send_header("Allow", "POST" if post_only else "GET")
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
        if (
            path not in ("/", "/healthz", *_ACTIONS, _HEARTBEAT, _CLAIM)
            and not _RESULT.fullmatch(path) and not _JOB_ACTION.fullmatch(path)
        ):
            path = "-"
        _LOG.info("%s %s %s", method, path, code)

    def log_message(self, format, *args):
        # Default diagnostics can include the raw request line or exception.
        pass


def _stop(signum, frame) -> None:
    raise KeyboardInterrupt


def main() -> None:
    logging.basicConfig(level=logging.INFO, format="%(message)s")
    # Docker stops the container with SIGTERM, e.g. when a lifecycle manager puts it to sleep. As PID 1, Python would
    # ignore it and be killed ten seconds later; stop at once instead. Every change is a committed SQLite transaction,
    # so the queue is kept either way.
    signal.signal(signal.SIGTERM, _stop)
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
