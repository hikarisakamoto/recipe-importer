# Local YouTube Recipe Library

[![CI](https://github.com/hikarisakamoto/recipe-importer/actions/workflows/ci.yml/badge.svg)](https://github.com/hikarisakamoto/recipe-importer/actions/workflows/ci.yml)

The `recipe` CLI turns YouTube cooking videos into structured recipes in your self-hosted [Mealie](https://mealie.io)
library. It combines captions or local transcription with video frames using Ollama on your Linux computer, then
publishes ingredients, instructions, links to video timestamps, and pictures when available. Mealie stays usable
when the computer doing the imports is off.

**Version:** [v0.5.0](https://github.com/hikarisakamoto/recipe-importer/releases/tag/v0.5.0). License: **MIT**.
See [known limitations and verification results](docs/FINDINGS.md#final-end-to-end-verification-2026-12-02-recipe-i8j7).

## Quick start

1. [Deploy Mealie](deployment/README.md) on your LAN and create an API token for the dedicated importer user.
2. [Install the importer and its prerequisites](#main-computer-the-importer) on Linux. The documented setup uses
   an AMD GPU with Vulkan for Ollama and whisper.cpp.
3. [Configure the Mealie URL and token](#configuration) and make sure Ollama is running with the configured model.
4. Check the setup and import a video:

   ```bash
   recipe doctor
   recipe import 'https://www.youtube.com/watch?v=VIDEO_ID'
   ```

On success, the import prints the URL of the recipe in Mealie. The CLI also supports
[batch imports](#import-a-recipe).

## How it fits together

| Machine | Runs | Owns |
|---|---|---|
| HomeLab (always on) | Mealie via Docker Compose, SQLite, local image storage | Recipes, images, users, search, backups |
| Main computer | `recipe` CLI, yt-dlp, FFmpeg, whisper.cpp, Ollama | Temporary media and local model files |

Details: [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md). Requirements: [docs/PROJECT.md](docs/PROJECT.md).
Decisions: [docs/decisions/](docs/decisions/). Investigation results: [docs/FINDINGS.md](docs/FINDINGS.md).

## Repository layout

```text
AGENTS.md            instructions for every coding agent (CLAUDE.md just imports it)
importer/            the `recipe` CLI (Python package)
tests/               pytest suite
importer.env.example configuration template for the CLI (placeholders only)
docs/                requirements, architecture, decisions, findings
deployment/          Mealie Docker Compose for the HomeLab
importer/prompts/    prompt templates
.beads/              Beads configuration (the task database itself is local and git-ignored)
```

## Install

Mealie on the HomeLab first, then the importer on the main computer.

### HomeLab: Mealie

Follow [deployment/README.md](deployment/README.md): deploy with Docker Compose, then at first start change the default
admin, create the non-admin importer user with **Can organize group data**, and create its API token; set up the
nightly backups and their copy to an external disk. Mealie is published on the HomeLab's LAN address only
([Network and firewall](#network-and-firewall)).

### Main computer: the importer

The importer needs Linux, Python 3.12 or newer, yt-dlp with Node.js, FFmpeg (including `ffprobe`), and a running
Ollama server with the configured model. Install `whisper-cli` for local transcription when a video has no usable
manual subtitles. The commands below use Arch-based Linux with an AMD GPU and Vulkan, the tested setup
([docs/FINDINGS.md](docs/FINDINGS.md) §1); other distributions use different package names.

1. System packages (asks for your password):

   ```bash
   sudo pacman -S --needed yt-dlp nodejs ffmpeg whisper-cpp ggml-vulkan vulkan-radeon uv
   ```

   yt-dlp needs Node.js for YouTube; `whisper-cpp` with `ggml-vulkan` provides `whisper-cli` on the GPU;
   `vulkan-radeon` is the AMD Vulkan driver. Leave out any package whose tool you already
   have from elsewhere (for example uv through mise), so that only one copy is installed.
   Rotating EXIF-oriented WebP thumbnails requires FFmpeg 9 or newer; FFmpeg 8.0 and 6.1 leave them unrotated
   (YouTube thumbnails normally have no EXIF orientation).

2. Ollama, on loopback only. If your machine uses the `local-ai` stack, start just its Ollama engine:

   ```bash
   local-ai engine
   local-ai status
   ```

   The stack already provides `gemma4:12b`. When finished, use `local-ai stop` if you started the engine and no
   other part of the stack is in use. Ollama 0.40.18 was verified with this setup ([findings](docs/FINDINGS.md)).
   Otherwise, use any Ollama server at `RECIPE_OLLAMA_URL` (default `http://127.0.0.1:11434`) with the configured
   model available (`ollama pull gemma4:12b` for the default model, about 8 GB). The importer connects to an
   existing server.

3. Copy the `.whl` asset URL from the [GitHub release](https://github.com/hikarisakamoto/recipe-importer/releases).
   Set `WHEEL_URL` to that full URL, then install:

   ```bash
   uv tool install "$WHEEL_URL"
   recipe --version
   ```

   Alternatively, with Python 3.12 or newer available to pipx, run `pipx install "$WHEEL_URL"`.
   If the shell does not find `recipe`, run `uv tool update-shell` or `pipx ensurepath`, depending on which tool
   you used, then open a new terminal.

   To install from a source checkout instead (`uv tool install -e .` puts `recipe` on PATH, in `~/.local/bin`;
   `-e` keeps it pointing at this checkout):

   ```bash
   git clone https://github.com/hikarisakamoto/recipe-importer.git ~/recipe-importer
   cd ~/recipe-importer
   uv tool install -e .
   recipe --version
   ```

   If the shell does not find `recipe`, run `uv tool update-shell` and open a new terminal. Code changes in the
   checkout take effect immediately. After a dependency change, run `uv tool install -e . --reinstall`.

4. The env file with the Mealie URL and the importer user's token: see [Configuration](#configuration).

5. The final check: `recipe doctor` ([Check the setup](#check-the-setup)) should print only `OK` lines. Before the
   first import, a warning that the Whisper models are not downloaded yet is expected: the first import that needs
   Whisper downloads them (~0.9 GB).

## Configuration

Secrets never go into git. Use the example env files as templates and fill in the values locally.

- Mealie (HomeLab): [deployment/README.md](deployment/README.md) — deploy, first start, importer user, advisory
  watch and upgrade with a backup.
- Importer (main computer): environment variables, or the same keys in an env file outside the repository.

In Mealie, create a dedicated **non-admin** importer user with **Can organize group data** enabled. This permission
is needed to create missing units and foods; leave management and invitation permissions off. Create an API token
for that user and set `RECIPE_MEALIE_TOKEN`.

Download the raw [importer.env.example](importer.env.example) if you installed from a release wheel. From the
directory containing the template, run the following, then edit the file:

```bash
mkdir -p ~/.config/recipe
cp importer.env.example ~/.config/recipe/importer.env
chmod 600 ~/.config/recipe/importer.env
```

| Variable | Default | Meaning |
|---|---|---|
| `RECIPE_MEALIE_URL` | none | Mealie base URL as reached from the main computer |
| `RECIPE_MEALIE_TOKEN` | none | API token of the dedicated non-admin importer user (secret, never logged) |
| `RECIPE_INBOX_URL` | none | Home inbox HTTP(S) base URL, required for `recipe inbox` (e.g. `http://<homelab-ip>:9926`; host and port must be in `INBOX_ALLOWED_HOSTS`) |
| `RECIPE_INBOX_TOKEN` | none | Secret matching the HomeLab's `INBOX_WORKER_TOKEN`, required for `recipe inbox`; never logged |
| `RECIPE_CA_FILE` | none | PEM certificate bundle that replaces the built-in trusted list for HTTPS to Mealie and the inbox, e.g. a system bundle that also holds your own gateway's root (absolute path, `~` allowed) |
| `RECIPE_OLLAMA_URL` | `http://127.0.0.1:11434` | Local Ollama server |
| `RECIPE_OLLAMA_MODEL` | `gemma4:12b` | Model ([ADR 0004](docs/decisions/0004-model-and-inference-settings.md)) |
| `RECIPE_OLLAMA_START` | none | Optional inbox-only command when Ollama is down and a job is due; command and readiness checks share 180 seconds (arguments, no shell) |
| `RECIPE_OLLAMA_STOP` | none | Optional inbox-only command on exit after this run attempted to start Ollama; 60-second timeout (arguments, no shell) |
| `RECIPE_WORK_ROOT` | `$XDG_CACHE_HOME/recipe` (`~/.cache/recipe`) | Managed area for temporary import directories (absolute path, `~` allowed) |
| `RECIPE_RETENTION_DAYS` | `7` | Days before `recipe cleanup` removes a retained import directory (0–3650) |
| `RECIPE_MAX_VIDEO_MINUTES` | `60` | Longest video to import (1–60) |
| `RECIPE_MAX_DOWNLOAD_MB` | `512` | Largest video download in MiB, estimated from the metadata (1–512) |
| `RECIPE_MAX_FRAMES` | `60` | Most frames sampled from a video for the model (1–60) |
| `RECIPE_MAX_TEMP_DISK_MB` | `2048` | Most temporary disk one import may need, in MiB (64–2048) |
| `RECIPE_MAX_STEP_IMAGES` | `10` | Most step pictures published in one recipe, besides the cover (0–10; 0 publishes none) |
| `RECIPE_ENV_FILE` | `$XDG_CONFIG_HOME/recipe/importer.env` (`~/.config/recipe/importer.env`) | Env file to read; must exist when set explicitly |

The first four `RECIPE_MAX_*` limits are checked before anything expensive: duration, download size and temporary
disk right after the metadata is fetched, before the video download; the frame cap when frames are sampled (a longer
video gets the same number of frames, spread further apart). A video over a limit fails with an error naming the
setting. These can only be lowered: the defaults are the values the prompt budget was measured for (ADR 0006).
Besides the cap, the import also stops when its estimated temporary disk need (twice the download while yt-dlp merges
the streams, plus the audio for Whisper and 64 MiB for frames and small files) exceeds the free space in the work
root. `RECIPE_MAX_STEP_IMAGES` caps the step pictures Mealie stores per recipe (see [Step pictures](#step-pictures));
it too can only be lowered.

For videos up to one minute, the importer spaces frames by the greater of 2 seconds or the
video duration divided by 16, to catch quick steps and on-screen text. Longer videos keep
the 10-second grid. In both cases the frame cap can increase the spacing.

Precedence: environment variable, then env file, then default. Empty values count as unset. The env file holds one
`KEY=VALUE` per line with whole-line `#` comments; an `export ` prefix and surrounding quotes are accepted, nothing
is expanded. Commands that talk to Mealie stop with a message naming any missing setting.

## Check the setup

```bash
recipe doctor
```

Checks everything an import needs and prints one line per check, `OK`, `WARN` (it works, but read the advice) or
`FAIL`, with what to fix; the exit status is 1 if any check fails:

- **Configuration**: the settings are valid (including the `RECIPE_MAX_*` limits, which it lists) and the env file is
  not readable by other users.
- **yt-dlp** with Node.js, **FFmpeg** (`ffmpeg` and `ffprobe`): installed and running; their versions are shown.
- **Whisper**: `whisper-cli` is installed and the pinned models are in `$XDG_DATA_HOME/recipe/models` and verified
  (missing ones are only a warning: the first import that needs Whisper downloads them).
- **Ollama**: reachable at `RECIPE_OLLAMA_URL`, with `RECIPE_OLLAMA_MODEL` pulled.
- **GPU lock**: `$XDG_RUNTIME_DIR/recipe-gpu.lock` can be opened; a warning if a job holds it right now.
- **Work root**: writable, with at least `RECIPE_MAX_TEMP_DISK_MB` free (less is a warning).
- **Log**: the log location can be written (if not, commands run without the log: a warning).
- **Mealie**: reachable, and its version: v3.31.x passes; another version is a warning (the publisher was verified on
  v3.31 only); anything older than v3.31.0 fails (that release fixed 21 security advisories).
- **Mealie user**: the token works, and its user may organize group data (otherwise it fails: publishing could not
  create units and foods); a warning if the user is an admin.

The doctor only reads: it downloads, pulls, loads and creates nothing and does not write the log. Ollama gets
`GET /api/version` and `GET /api/tags`; Mealie gets `GET /api/app/about` (without the token) and
`GET /api/users/self`. The token is never printed.

## Network and firewall

Nothing can be reached from the internet: Mealie, the optional inbox and its start signal stay on the LAN, Ollama on
loopback, and only outbound connections leave the LAN ([docs/PROJECT.md](docs/PROJECT.md) §15).

| Connection | From → to | Details |
|---|---|---|
| Importer → Mealie | main computer → `<homelab-ip>` | TCP 9925, HTTP, API token in the `Authorization` header |
| Browsers → Mealie | LAN devices → `<homelab-ip>` | TCP 9925, HTTP, Mealie login |
| Browsers → inbox | LAN devices → `<homelab-ip>` | TCP 9926, HTTP, no login |
| Inbox worker → inbox | main computer → `<homelab-ip>` | TCP 9926, HTTP, worker token in the `Authorization` header |
| Inbox → start signal | HomeLab → `<pc-ip>` | TCP 9927, an empty connection that starts one `recipe inbox` run; no data, no authentication ([ADR 0011](docs/decisions/0011-inbox-worker-on-demand.md)) |
| Importer → Ollama | main computer → `127.0.0.1` | TCP 11434, loopback only |
| Outbound | main computer → internet | HTTPS: YouTube (yt-dlp), Hugging Face (Whisper models, once), Ollama registry (`ollama pull`) |
| Outbound | HomeLab → internet | HTTPS: `ghcr.io` (Mealie image) and Docker Hub (inbox Python image), when pulling |

With the inbox, one thing connects to the main computer: the start signal, to a port held by systemd, not by the
importer. Without the inbox nothing does. Mealie never fetches from the main computer (the importer uploads the
cover). Both HomeLab services use plain HTTP, so tokens cross the LAN unencrypted. Run both on a trusted
home LAN only; the inbox has no login, and Mealie serves recipe images without a login (`/api/media/*`).

- **HomeLab.** Both ports are published on the LAN address only (`MEALIE_BIND_ADDR=<homelab-ip>`; without it the
  compose file falls back to loopback). Docker writes its own iptables rules for published ports, which ufw's rules
  do not cover, so the bind address is the control. Never bind either port to `0.0.0.0`.
  Give the HomeLab a DHCP reservation on the router: after an address change Docker can no longer bind the port and
  Mealie does not start.
- **Router.** No port forwarding to the HomeLab or the main computer.
- **Main computer.** Ollama listens on `127.0.0.1:11434` only: leave `OLLAMA_HOST` unset or explicitly set to loopback,
  also in any systemd
  override for the service. The importer needs no inbound firewall rule, except for the inbox's start signal:
  `recipe-inbox.socket` listens on port 9927 on every IPv4 address, so the firewall must allow that port from
  the HomeLab only and deny it otherwise. With ufw (default: deny incoming):

  ```bash
  sudo ufw allow in on <lan-interface> proto tcp from <homelab-ip> to <pc-ip> port 9927 comment 'recipe inbox start signal'
  ```

Check (the Local Address column of `ss` must show exactly the address given). On the HomeLab, `ss` lists
`<homelab-ip>:9925`, and `<homelab-ip>:9926` if you use the inbox (the second line), never `0.0.0.0`, `*` or `[::]`:

```bash
ss -ltn 'sport = :9925'
ss -ltn 'sport = :9926'
```

On the main computer, `ss` lists `127.0.0.1:11434` only (never `0.0.0.0`, `*` or `[::]`), `curl` shows Mealie's
version and `"allowSignup":false`, and `recipe doctor` checks everything an import needs. With the inbox,
`ss -ltn 'sport = :9927'` lists the start signal's socket, and the firewall shows the one rule for it
(`sudo ufw status`):

```bash
ss -ltn 'sport = :11434'
curl -s http://<homelab-ip>:9925/api/app/about
recipe doctor
```

On the router, check that no port forwarding rule exists for either machine.

### After a network change

A new router, another subnet, or a new address for the HomeLab:

1. On the router: a DHCP reservation for the HomeLab's address, and no port forwarding.
2. On the HomeLab, set the address in `~/recipe-mealie/.env` (`MEALIE_BIND_ADDR=<homelab-ip>`,
   `MEALIE_BASE_URL=http://<homelab-ip>:9925`) and recreate the container with the new binding. Repeat
   `docker inspect` until it prints `healthy`; `ss` then lists `<homelab-ip>:9925` only:

   ```bash
   cd ~/recipe-mealie
   docker compose --env-file .env up -d mealie
   docker inspect -f '{{.State.Health.Status}}' recipe-mealie
   ss -ltn 'sport = :9925'
   ```

3. If using the inbox, update `INBOX_ALLOWED_HOSTS` in the HomeLab `.env`, and `INBOX_WORKER_START` if the main
   computer's address changed, and run `docker compose up -d inbox`. On the main computer, replace the firewall
   rule for port 9927 if either address changed.
4. On the main computer, set `RECIPE_MEALIE_URL=http://<homelab-ip>:9925` and, if enabled,
   `RECIPE_INBOX_URL=http://<homelab-ip>:9926` in `~/.config/recipe/importer.env`. Run `ss -ltn 'sport = :11434'`
   and `recipe doctor`.

## Import from any device

The optional home inbox lets you queue a YouTube cooking video from a phone, tablet or computer. Open
`http://<homelab-ip>:9926/` on your home LAN and paste the link. The inbox can accept links while the main computer
is off. It has no login: anyone on the LAN can use it, so **never forward its port**.

Nothing of the importer runs on the main computer in between. When a job is due, the inbox signals the main
computer, which starts one `recipe inbox` run; that run imports every due job and exits. If the main computer does
not answer (off, asleep, away), the inbox tries again every five minutes, six times in all, then stops and waits:
press **Run now** once the computer is on. The page's **Start signal** line shows where it stands. The main
computer must be on with its systemd user session running (`loginctl enable-linger` keeps it running without a
login).

An import uses the same GPU and VRAM as `recipe import`. If shutdown interrupts a job, the next run puts it back
in the queue without counting a failure; nothing starts that run by itself, so press **Run now** (a new link does
it too). Failed jobs retry once a day, up to three attempts total.

- **Pause** stops new claims and lets an active import finish. **Resume** permits new claims.
- **Run now** makes waiting jobs due, including jobs in backoff, and signals the PC at once, starting a new round
  of tries. It does not wake a sleeping PC.
- **Retry** puts a failed job back in the queue with a fresh attempt count.
- **Remove** removes a job from the inbox. It cannot cancel an active job or delete a recipe from Mealie.

### Set up the inbox

1. Follow [HomeLab inbox deployment](deployment/README.md#inbox). On the main computer, complete the regular
   importer setup, then add these to `~/.config/recipe/importer.env`:

   ```dotenv
   RECIPE_INBOX_URL=http://<homelab-ip>:9926
   RECIPE_INBOX_TOKEN=<inbox-worker-token>
   # Optional, for an inbox behind a reverse proxy with your own certificate authority:
   #RECIPE_CA_FILE=/etc/ssl/certs/ca-certificates.crt
   # Optional, for a PC using local-ai:
   RECIPE_OLLAMA_START="local-ai engine"
   RECIPE_OLLAMA_STOP="systemctl --user stop local-ai-ollama.service"
   ```

   The token must match `INBOX_WORKER_TOKEN` on the HomeLab. Leave both Ollama commands empty for a generic setup
   where you run Ollama separately. Only `recipe inbox` may start Ollama, and only when configured and a job is due.
   The stop command runs when the worker attempted the start. With the local-ai example, that also stops Ollama
   for Open WebUI if you started using it during the inbox run.

2. From a checkout of the release tag or its GitHub-generated source archive, copy the user units.
   The service uses `~/.local/bin/recipe`, the default location for `uv tool install` above.
   Adjust the copied `ExecStart` if you installed elsewhere.
   The worker reads its own config file; put secrets there, not in the service unit.

   ```bash
   mkdir -p ~/.config/systemd/user
   install -m 644 deployment/systemd/recipe-inbox.socket deployment/systemd/recipe-inbox@.service ~/.config/systemd/user/
   systemctl --user daemon-reload
   systemctl --user enable --now recipe-inbox.socket
   ```

   The socket listens on TCP 9927 and starts one `recipe inbox` run per connection; no process runs until then.
   Coming from the timer of v0.3.2 and earlier, remove it first:
   `systemctl --user disable --now recipe-inbox.timer`, then delete `recipe-inbox.timer` and `recipe-inbox.service`
   from `~/.config/systemd/user/`.

3. Allow the HomeLab, and only the HomeLab, to reach that port: the firewall rule under
   [Network and firewall](#network-and-firewall). Then set `INBOX_WORKER_START=<pc-ip>:9927` in the HomeLab's `.env`
   and recreate the inbox ([deployment](deployment/README.md#start-signal)). Give the main computer a DHCP
   reservation so that its address stays the same.

4. Check the socket, start a run by hand, and read the output of the runs the socket started. A run with nothing
   due prints nothing and ends within a second:

   ```bash
   systemctl --user status recipe-inbox.socket
   recipe inbox
   journalctl --user -u 'recipe-inbox@*'
   ```

   On the inbox page, **Run now** should change the Start signal line to `the PC answered` and the PC to `online`.
   `no answer` means the connection did not get through: check the address, the socket and the firewall rule.

Links that contain the old address (bookmarks, recipe links printed by earlier imports) stop working; Mealie builds
new links from `MEALIE_BASE_URL`.

### Let the inbox sleep

The inbox can run on demand behind a reverse proxy that stops an idle container and starts it again on the next
request (for example Caddy with Sablier). It is built for that:

- **Its queue is kept.** Jobs and their state are in its SQLite database; a stop between transactions loses nothing.
  On SIGTERM it stops at once. A job claimed before the stop stays claimed: the worker's result report after the
  wake is accepted as usual.
- **A wake carries on with the queue.** When it starts with a job due and nothing running, it begins a new round of
  [start signals](#import-from-any-device): one at once, then every five minutes, six in all. Nothing is eager: if
  it is asleep, nothing signals the main computer.
- **The worker can wake it.** `recipe inbox`, from its socket or by hand, waits up to 75 seconds for each reply, so
  its first request survives a wake. Point `RECIPE_INBOX_URL` at the proxy's name, not at the inbox's own port:
  only requests through the proxy wake it or keep it awake. If the proxy uses your own certificate authority, set
  `RECIPE_CA_FILE` to a bundle that holds its root. That also covers Mealie when it sits behind the same proxy.
- **`GET /healthz`** answers once it is ready; let the proxy wait for the container's health check, polled often
  while it starts (Compose: `start_period` with `start_interval: 1s`), so a wake is held for about 3 seconds (3.3 s
  measured behind Caddy with Sablier) rather than up to the check's normal interval.

Give it an idle time longer than a round of start signals (about 25 minutes with the defaults), so that a round can
finish before it sleeps. While it is asleep, links cannot be queued unless the request wakes it, and the old port
answers nothing.

## Import a recipe

For `recipe import`, Ollama must already be running with the configured model ([Install](#install)). `--force`
imports even if Mealie already has the recipe. `--file` reads one URL per line and skips blank lines and lines
starting with `#`. `recipe inbox` runs the optional home inbox worker once and imports the jobs that are due.

```bash
recipe import 'https://www.youtube.com/watch?v=VIDEO_ID'
recipe import 'https://www.youtube.com/watch?v=VIDEO_ID' --keep-artifacts
recipe import 'https://www.youtube.com/watch?v=VIDEO_ID' --force
recipe import 'https://youtu.be/VIDEO_ID_1' 'https://youtu.be/VIDEO_ID_2'
recipe import --file urls.txt
recipe inbox
```

If Mealie already has a recipe from the video (same canonical YouTube URL as its source), the import is skipped
before anything is downloaded: the command prints that recipe's link and exits 0. If Mealie cannot be asked, the
import fails instead of risking a duplicate. `--force` skips this check and imports anyway: the result is published
as a new recipe next to the existing one, which is never changed or deleted (delete it in Mealie if you no longer
want it). When the forced import produces exactly the same recipe and cover as before, the existing recipe's link is
returned instead of a copy.

Several URLs (the arguments first, then the `--file` lines) are imported one at a time; options go before or after
all URLs. A failed import does not stop the others. At the end, stdout lists each URL as
`imported: URL -> recipe link`, `skipped: URL -> recipe link (already in Mealie)`, `failed: URL (reason)` or
`not started: URL`, then the totals. The exit
status is 1 if any import failed. Ctrl-C or SIGTERM stops the batch after the current import's cleanup, and the
summary still lists what was not started.

On stderr, each import starts with the Mealie duplicate check (unless you use `--force`), then shows stages
`[1/5]` through `[5/5]`. Notes show the transcript source, which frame batch Ollama is analysing, and whether
the import is waiting for the GPU. In an interactive terminal the current line updates with the stage's elapsed
time; otherwise each update is a plain line. Progress is kept out of the diagnostics log and contains no URLs,
video titles or recipe content. Stdout still contains only the recipe link or batch summary.

Each import ends with a resource line on stderr, also when it fails, for example (illustrative values):

```text
Resources: 103.4 s; VRAM peak 12.26 GiB (+9.04 GiB since the start); RAM peak 156.5 MiB importer, 288.3 MiB largest subprocess; temp disk peak 62.7 MiB.
```

- **Time**: wall time of the import, including any wait for the shared GPU lock.
- **VRAM**: the AMD card's VRAM in use (amdgpu sysfs, sampled every 0.5 s), so it includes the desktop and anything
  else on the GPU. The increase since the start is the import's share, mostly Ollama's model.
- **RAM**: the importer's peak RSS, and that of its largest subprocess (yt-dlp, FFmpeg, whisper-cli). Ollama runs as a
  separate service and is not included. In a batch, both are peaks since the command started.
- **Temp disk**: the largest size of the import directory, sampled every 0.5 s.

Without an amdgpu card the line says that VRAM was not measured.

For a single URL the command prints the Mealie recipe URL on success. If no suitable manual subtitles exist, the
first import that needs Whisper downloads and verifies its transcription and voice activity detection models
(~0.9 GB) in `$XDG_DATA_HOME/recipe/models` (`~/.local/share/recipe/models` by default). Later imports reuse
verified files.
If YouTube lists manual subtitles but they cannot be downloaded or read (for example an HTTP 403 refusal, or an empty
or malformed file), or they have no spoken lines (only sound tags such as [Music]), the import continues as if there
were none; the command prints a warning naming the cause on stderr and adds it to the recipe's warnings.
If Whisper is unavailable (whisper-cli missing, or its models cannot be obtained or verified), YouTube's automatic
captions become the transcript when they could be downloaded; the command then prints a warning on stderr and adds
it to the recipe's warnings. Without such captions the import fails.

For an explicit YouTube `/shorts/` link or a video with a blank description, the importer tries
one anonymous lookup of the first five top-sorted comments, without replies. It can supply up to
two top-level comments by the uploader (pinned first), excerpted to a combined 3,000 characters
and 1,500 estimated tokens. A Short submitted as a watch or share link with a nonblank description
does not trigger this lookup. If the lookup is unavailable, the import continues.

The lookup uses no local yt-dlp settings or credentials. Other users' comments and profile details
are filtered in memory before synthesis and are never logged or saved. The Source note records only
how many creator comments were supplied, how many were pinned, and whether any were excerpted.
Saved artifacts contain the derived recipe and provenance, not a copy of the comment response.

If the video or audio download fails with HTTP 403, rerun `recipe import` once to fetch fresh media URLs.
If it still fails, check whether you can play the video on YouTube.

Temporary files are removed by default. If an import fails after saving `recipe.json`, the command keeps it, the
cover and the step pictures (if present). `--keep-artifacts` keeps all files for debugging. The command reports any
retained directory on stderr.

### Step pictures

Besides the cover, a step gets a picture only when it adds something: the model picks, for each step, a frame that
shows it, and the importer then leaves out a frame that is the cover's or an earlier step's, and one that shows
nearly the same shot as the cover or the previous step picture. If more remain than `RECIPE_MAX_STEP_IMAGES`, it keeps
that many, spread evenly over the recipe. Each picture is the frame taken again from the video, at most 960 px on its
longest edge and never enlarged, as WebP quality 75 without metadata: 9–62 KB (median 18 KB) for the frames of test
video V1 at 854×480 ([docs/FINDINGS.md](docs/FINDINGS.md) §5).
Mealie stores it as uploaded, as a recipe asset shown inside the step; the recipe's separate asset list is hidden,
since it would only repeat the step pictures.

A failed import keeps its step pictures (`step-<n>.webp`) next to `recipe.json`, so a retry with `recipe publish`
publishes them too.

## Using it from OpenCode

In the OpenCode TUI, run the CLI in shell mode, with the URL in single quotes:

```text
!recipe import 'https://www.youtube.com/watch?v=VIDEO_ID'
```

This calls no model and OpenCode does not expand anything in it: the line goes to your shell as you typed it, and
the output appears in the session. The CLI accepts only an http(s) YouTube video URL with one valid 11-character
video id and refuses anything else before any work; it passes on only the canonical watch URL rebuilt from that id,
never through a shell. Everything else works as described above, and the CLI needs no OpenCode.

There is deliberately no `/recipe-import` slash command: OpenCode 2.4.3 runs any `` !`…` `` it finds in a slash
command's arguments as a shell command, so text pasted as the URL could run code.

## Retry a failed publication

When publishing fails (for example, Mealie is unreachable), the import prints the command that retries it from the
kept `recipe.json`, `cover.png` and step pictures (`step-<n>.webp`):

```bash
recipe publish ~/.cache/recipe/import-<UTC time>-<video id>-<random>/recipe.json
```

Nothing is downloaded, transcribed or inferred, so Ollama does not need to run. The command prints the recipe URL
and then removes the import directory; `--keep-artifacts` keeps it. While it runs, `recipe cleanup` and other
retries leave that directory alone. If publishing fails again, the directory stays for another retry until it
expires. A `recipe.json` outside the work root is published as it is, with the `cover.png` and `step-<n>.webp`
files next to it if present, and nothing is removed.

New publications file clearly named dishes under a Mealie category, alongside their tags. See the
[category policy and read-only review for older imports](docs/CATEGORY-BACKFILL.md).

## Storage

```bash
recipe storage
```

Prints the disk space the importer uses on this computer: the work root (retained import directories) and the
downloaded Whisper models. Then, when `RECIPE_MEALIE_URL` and `RECIPE_MEALIE_TOKEN` are set, the image storage in
Mealie: the total and average, and one line per imported recipe (largest first) with its size, title and link.
Mealie keeps three WebP files per cover, about 78 KB in all ([docs/FINDINGS.md](docs/FINDINGS.md) §4), plus each
step picture as uploaded; a recipe with neither shows 0. The recipe text in Mealie's database is not included, since
the API does not report it.

Imported recipes are those the importer published (a canonical YouTube source URL and the importer's mark); the
command only reads from Mealie, downloading each image file to count its bytes. The local lines are printed first:
if Mealie cannot be read, the command still shows them, reports the Mealie error on stderr and exits 1.

## Clean up retained files

Retained import directories, and those left by a crash or a restart, stay in the work root until you remove them.
`--dry-run` lists what would be removed; `recipe cleanup` removes directories older than `RECIPE_RETENTION_DAYS`;
with `RECIPE_RETENTION_DAYS=0` it removes every directory no import is using:

```bash
recipe cleanup --dry-run
recipe cleanup
RECIPE_RETENTION_DAYS=0 recipe cleanup
```

Age counts from the creation time in the directory name (`import-<UTC time>-<video id>-<random>`). The command
lists every import directory with what it did. It never touches a running import or publish retry (each holds a
lock that the kernel releases if the process dies), anything outside the work root, or anything the importer did not
create.
It reports such entries on stderr and leaves them alone. The exit status is 1 only if an expired directory could not
be removed; a later run retries it.

## Logs

Commands that do work (`import`, `publish`, `cleanup`, `storage`, `inbox`; not `doctor`) append diagnostics to
`$XDG_STATE_HOME/recipe/importer.log` (default `~/.local/state/recipe/importer.log`, private to your user). The file
rotates at 256 KiB and three older files are kept, so the logs never exceed about 1 MiB.

The log holds operation names, video IDs, timings (including time spent waiting for the GPU lock), sizes, HTTP
status codes, outcomes, the exception type of a failure and each import's resource line. The inbox worker adds job IDs,
video IDs, outcomes and durations, plus pre-check or connection errors; runs that find nothing due do not write
to the log.
The log omits both tokens, authorization headers, URLs, response and request bodies, recipes, tool output,
transcripts and media. User-facing import errors go to stderr.

A log that cannot be written never fails a command: it prints one warning on stderr and carries on without the log.

## Development

Contribute via pull requests to the public `recipe-importer` repository. Follow [AGENTS.md](AGENTS.md) and
run the tests before submitting. Private Beads access is optional for code contributions; maintainers can follow
[ADR 0008](docs/decisions/0008-public-code-repository.md#configure-beads-locally) to set it up in a new clone.

`uv run pytest` runs the test suite (it creates `.venv` from `uv.lock` on first run); `uv run recipe --help` runs
the CLI from the checkout without installing it:

```bash
uv run pytest
uv run recipe --help
```

Dependencies are declared in `pyproject.toml` and pinned in `uv.lock` (both committed).

### CI and the local pre-push hook

Public GitHub Actions runs pytest with locked dependencies on standard GitHub-hosted `ubuntu-26.04` runners on pushes and
pull requests, using Python 3.12 and the version in `.python-version`. To enable the matching local pre-push
checks, run this from the root of a fresh clone:

```bash
git config core.hooksPath .beads/hooks
```

The hook skips deletion-only and no-op pushes. For other pushes, every ref being created or updated must
point directly at the current `HEAD`, and the working tree must be clean. Check out the commit you want
to push and push it separately if needed. A failure on either Python version blocks the push.
To run the same checks manually:

```bash
uv run --locked --isolated --python 3.12 pytest
uv run --locked --isolated --python "$(cat .python-version)" pytest
```

uv downloads missing Python versions as needed. The isolated runs use `uv.lock` and leave your
usual `.venv` alone.
