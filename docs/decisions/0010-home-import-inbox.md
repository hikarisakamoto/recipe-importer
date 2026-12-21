# 0010 — HomeLab import inbox with a pull-based PC worker

- Status: Accepted (owner decision, 2026-12-02); superseded in part by
  [ADR 0011](0011-inbox-worker-on-demand.md) (the timer, and the PC listening on no port)
- Date: 2026-12-02
- Tasks: recipe-ryy, recipe-ryy.2
- Supersedes in part: [ADR 0003](0003-custom-extractor-mealie-as-publishing-target.md)

## Context

The owner wants to send a YouTube link from any device at home and see whether Mealie, the main PC and Ollama
are available. The PC may be off when the link is submitted, so the queue must live on the always-on HomeLab.
Imports should start automatically when the PC is available, with a way to pause new imports when the GPU and
its VRAM are needed for gaming or other work.

## Decision

### Service and worker

- Add a small, server-rendered inbox page and worker API in a standard-library Python service
  (`importer/inbox_server.py`, `http.server` and `sqlite3`) in the existing Mealie Compose project. The inbox
  owns its queue and has no Mealie token or access to the Mealie data volume.
- The main PC pulls work with the one-shot `recipe inbox` command, run by a systemd user timer
  (`OnStartupSec=1min`, `OnUnitInactiveSec=1min`). The PC listens on no port and the HomeLab never connects to it.
  If the PC is off or asleep, due work waits for the next timer run after startup or wake. Wake-on-LAN is
  out of scope for this increment and may be added later.
  (Superseded 2026-12-21 by [ADR 0011](0011-inbox-worker-on-demand.md): no timer; the HomeLab signals the PC,
  which starts one run per signal.)
- On page load, check Mealie with an unauthenticated `GET /api/app/about` (3-second timeout), the inbox's only
  request to Mealie. The page shows the PC as online if its heartbeat is less than three minutes old or a job
  is running; otherwise show the last-seen time. Ollama status comes from the PC's last report.

### Queue and processing

- SQLite stores each job's ID, video ID, canonical URL, state (`queued`, `running`, `done` or `failed`),
  outcome (`imported` or `skipped`), recipe URL, failure reason, attempt count, next attempt time, and
  creation, claim and completion times. Store the Pause flag and one worker record with last-seen time,
  version, Ollama status and any availability problem. Version migrations with `PRAGMA user_version`.
  Cap the queue at 200 queued jobs and prune completed (`done`) jobs after 30 days.
- Canonicalise submitted YouTube URLs using `sources.canonicalise_url` and recheck them on the PC. A partial
  unique index on the video ID prevents a second queued or running copy. The worker reuses the normal Mealie
  duplicate check and records an existing recipe as `done` / `skipped` with its link. It never uses `--force`.
- Each invocation first takes a non-blocking worker lock under `$XDG_RUNTIME_DIR` and sends an idle heartbeat.
  If paused or no job is due, it exits without starting Ollama. Otherwise it checks Mealie and Ollama before
  claiming anything. If Ollama is down, the PC may start it with `RECIPE_OLLAMA_START` and wait up to 180 seconds
  for readiness. If a pre-check fails, report the problem, exit with status 1 and leave attempts unchanged.
  Use configurable argument lists parsed with `shlex`, without a shell or a hard-coded service manager.
  Run `RECIPE_OLLAMA_STOP` on exit only if this invocation started Ollama.
- The worker claims a due job, runs the existing import, and reports the outcome before claiming another.
  The server claims atomically and refuses a claim while a job is running or the queue is paused. The local
  worker lock prevents overlapping polls; the existing GPU lock serialises the import with manual imports.
  Retry a failed result report up to three times, five seconds apart.
- After an import failure, requeue the job for 24 hours later; after three failed attempts, leave it `failed`
  until manually retried. The first idle heartbeat, sent after taking the single worker lock, requeues any
  running claim immediately without charging an attempt. If publication succeeded before an interruption, the normal
  duplicate check can recover the recipe link on the next import.
- **Pause / Resume** sets a server-side flag respected by the worker and claim endpoint. A running import can
  finish; no new job is claimed while paused. **Run now** makes every queued job due immediately without
  overriding Pause or resetting attempts. **Retry** requeues a failed job immediately with its attempts reset.
  **Remove** deletes a job from the inbox, without affecting Mealie.

### Security

- The page uses plain HTTP on the trusted home LAN and has no login. Anyone on the home network can queue,
  pause, retry or remove jobs, but cannot reach Mealie credentials through the inbox or run anything other
  than the existing import of a canonical YouTube URL. Bind only to the HomeLab LAN address and do not forward
  the port from the router.
- Require a single exact `Host` from `INBOX_ALLOWED_HOSTS` on every request except `GET /healthz` to block DNS rebinding.
- Protect worker API requests with a separate Bearer token: `INBOX_WORKER_TOKEN` on the HomeLab must match
  `RECIPE_INBOX_TOKEN` on the PC. Compare secrets with `hmac.compare_digest`, keep them outside Git, and
  never send the worker token to the browser. The Mealie publication token stays on the PC.
- Require an HMAC CSRF form token and check the `Origin` on browser POSTs. Use POST-redirect-GET; GET never
  mutates state, and `GET /?url=` only pre-fills the form for phone shortcuts. Escape all dynamic HTML with
  `html.escape`. Use no JavaScript; a meta refresh can update the status. Set CSP `default-src 'none'`,
  `style-src 'unsafe-inline'`, `form-action 'self'`, `frame-ancestors 'none'`, and headers
  `X-Content-Type-Options: nosniff`, `Referrer-Policy: no-referrer` and `Cache-Control: no-store`.
- Enforce request size and time limits (form bodies at most 4 KiB). Accept result links only under the
  configured `MEALIE_BASE_URL/`; redact secrets from failure reasons and limit them to 500 characters.
  Inbox request logs contain only method, path without query and status; cap Docker logs at three 1 MB
  files. Redact both inbox and Mealie tokens from PC logs.

### Deployment and backups

- Add an `inbox` Compose service using an exact pinned `python:3.14-alpine` release and
  `python -m importer.inbox_server`. Mount the inbox source from a release tag at `./inbox/app:/app:ro` and
  its writable data at `./inbox/data:/data` (`inbox.db`). Run as a non-root user (configured UID), with a
  read-only root filesystem, all capabilities dropped, no new privileges and a 64 MB memory limit.
  Publish `${MEALIE_BIND_ADDR}:${INBOX_PORT:-9926}:8000` and provide a read-only `/healthz`.
- Include the inbox data in the nightly `backup.sh` archive and stop the inbox during the copy for a
  consistent SQLite snapshot. Back up before replacing the released source and restarting the service;
  document restoring the matching data and source on rollback.

## Alternatives

- **Mealie shopping list as a queue:** avoids a service but requires a Mealie login, writes queue state into
  the recipe library, and gives no worker status or effective Run now. The importer user's access to
  shopping lists across Mealie households was not verified.
- **ntfy:** messages can expire, and durable job status would still need to live on the PC, where it is
  unavailable while the PC is off.
- **Shared `urls.txt` file:** awkward to edit from phones and provides no status or job controls.
- **Listening API on the PC:** adds an inbound port and is unreachable when the PC is off.
- **Always-running PC worker:** adds a custom daemon where a user timer and a short-lived command suffice.
- **Basic auth on the page:** adds a shared password to manage and enter on each device. The owner accepts
  access by anyone on the home LAN and requires a separate token for the worker API.

## Consequences

- The HomeLab gains a second always-on service, one LAN port and a small SQLite queue to back up.
  `http.server` is not a production-grade web server. It is acceptable for this small, LAN-only service
  with bounded requests and no access to Mealie credentials; it must not be exposed publicly.
- Run now is picked up on the next poll (up to about a minute while the PC is on, available and unpaused).
  It does not wake the PC or preempt an import already running.
- This supersedes [ADR 0003](0003-custom-extractor-mealie-as-publishing-target.md)'s exclusion of a custom
  UI and database for the inbox only. Mealie remains the recipe library and passive publishing target;
  extraction stays on the PC. It brings mobile submission and automatic polling into scope under
  recipe-ryy, replacing the deferred inbox and persistent-worker proposals (recipe-d81.1 and recipe-d81.2)
  with the inbox service and a one-shot worker.
- The worker can manage Ollama through configured commands; ordinary `recipe import` still expects Ollama
  to be running. Setup and usage documentation will accompany the implementation.
