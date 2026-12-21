# Phase 0 findings

Concise, dated results of investigations and measurements. Decisions derived from them live in `docs/decisions/`;
task status lives in Beads. Update a section when a re-test changes a result (keep the date).

## 1. Main computer inventory (2026-11-27, task recipe-xxq.4)

| Item | Observed | How |
|---|---|---|
| OS | Omarchy (Arch-based), kernel 7.2.15 | `/etc/os-release`, `uname -a` |
| CPU / RAM | 24 threads, 62 GiB usable RAM, 124 GiB swap | `nproc`, `free -h` |
| GPU | AMD Radeon RX 9070 XT (Navi 48, RDNA4), 16 GiB VRAM — DRM `card1`; iGPU Radeon 610M is `card0` | `lspci`, `/sys/class/drm/card*/device/mem_info_vram_total` |
| Disk | `/home` 1.4 TB free; `/tmp` is tmpfs (31 GB) | `df -h` |
| Ollama | 0.40.18 since 2026-11-27 (signed Arch `extra` packages installed with `pacman -U`; the Omarchy mirror is pinned at 0.40.7), `ollama` + `ollama-vulkan` (no ROCm package). `ollama.service` disabled and points at `/var/lib/ollama`; the user's models are in `~/.ollama/models` and OpenCode expects the server on `127.0.0.1:11434` | `pacman -Q`, `systemctl show ollama`, `~/.config/opencode/opencode.json` |
| Containers | Docker 29.9.2 + compose 5.6.1 installed, daemon socket-activated, user not in `docker` group (needs sudo). Podman 6.1.4 rootless works | `docker info`, `podman info` |
| Media tools | FFmpeg 9.0.2, yt-dlp 2026.11.23 (pacman) | `--version` |
| JS runtime for yt-dlp | node 26.12 (no deno, no bun) | `command -v` |
| Python | 3.14.8, uv 0.13.10 (via mise) | `--version` |
| .NET | runtime 10.0.13, **no SDK** | `dotnet --info` |
| Transcription | whisper.cpp **installed 2026-11-28** from the mirror: `whisper-cpp` 1.9.5 + `ggml` / `ggml-vulkan` 0.26.0 (`/usr/bin/whisper-cli`, backends in `/usr/lib/ggml`) | `pacman -Q` |
| Browser | chromium (usable headless for UI checks) | `command -v` |
| Agent tools | OpenCode v2.4.2; Beads `bd` 1.3.4 (upgraded from 1.3.1 on 2026-11-27, standalone binary in `~/.local/bin`; usage metrics turned off in `~/.config/bd/config.yaml`) | `--version`, `bd metrics` |

### Installed Ollama models (read from manifests, 2026-11-27)

| Model | Weights | Extra layers | Licence blob |
|---|---|---|---|
| `gemma4:12b` | 7.4 GB, Q4_K_M, 11.9 B params, family gemma4, requires Ollama ≥ 0.30.9 | vision projector (175 MB), MTP draft `gemma4-assistant` (465 MB) | Apache-2.0 |
| `mimo-v2.6:9b-q8_0` | 9.5 GB | vision projector (0.9 GB) | MIT (XiaomiMiMo model card) |
| `qwen3.8:27b-q4_K_M` | 16.8 GB (does not fit 16 GB VRAM) | vision projector (0.9 GB) | Apache-2.0 |
| `huihui_ai/qwen3.5-abliterated:9b-q8_0`, `huihui_ai/Qwen3.8-abliterated:27b-q4_K_M` | community fine-tunes | — | not considered |

`gemma4:12b` default params: temperature 1, top_k 64, top_p 0.95, `draft_num_predict` 3.

## 2. HomeLab inventory (2026-11-28, task recipe-xxq.5)

Read-only commands run in the owner's SSH session on the HomeLab.

| Item | Observed |
|---|---|
| Host / OS | `<homelab>`, Ubuntu 24.04.5 LTS, kernel 6.8.0-151, timezone UTC |
| CPU / RAM | Ryzen 5 2500U (8 threads); 6.7 GiB usable, 5.6 GiB free at idle |
| Disk | 1 TB SATA SSD (WDC WDS100T2B0A), LVM root 913 GB, 856 GB free |
| Network | Ethernet, `<homelab-ip>/24` via **DHCP**, gateway `<gateway-ip>` |
| Docker | Engine 29.10.1 (overlay2), Compose v5.8.1, active and enabled; user `<user>` is in the `docker` group (no sudo needed to deploy) |
| Firewall | ufw active (rules need sudo to read; Docker-published ports bypass ufw anyway) |
| Listening ports | 22 (SSH) and local DNS stub only; 9925 free |

Implications: Mealie fits easily (≈ 0.3–0.6 GB RAM measured). Because the address comes from DHCP, give `<homelab>` a DHCP
reservation on the router before binding Mealie's port to `<homelab-ip>` (`MEALIE_BIND_ADDR`), otherwise the bind fails after
an address change.

**Production deployment (2026-12-01, recipe-evb.6).** Deployed by the orchestrator with the owner's authorization over
non-interactive SSH, following [deployment/README.md](../deployment/README.md): `~/recipe-mealie/compose.yaml` identical
to `deployment/compose.yaml` (same SHA-256), `.env` (mode 600, no secrets) binding to `<homelab-ip>:9925`, data in
`~/recipe-mealie/data`. The address has a DHCP reservation (owner). Results:

- `recipe-mealie` healthy within about 30 s, published only on `<homelab-ip>:9925` (`ss`); v3.31.0, production mode,
  `allowSignup` false, OIDC off (`/api/app/about` from the main computer).
- The owner changed the default admin credentials (a login with them now returns HTTP 401) and created the importer
  user and its token: `/api/users/self` with the token reports a non-admin user with `canOrganize` true and
  `canManage`/`canInvite` false. The token lives only in the importer's env file on the main computer (mode 600).
- `recipe storage` reached Mealie end to end (0 imported recipes) and the importer's log held no token.

**Nightly backups (2026-12-01, recipe-i8j.4).** `deployment/backup.sh` installed on the HomeLab with a user crontab
entry at 03:17 UTC (no sudo, no Mealie token). A manual run and a one-off cron run each produced a private archive
(144 KiB on the fresh instance: `data/` with `mealie.db`, `.secret`, images, plus `compose.yaml` and `.env`); Mealie was
healthy again about 18 s after the stop. Restore drill: the archive restored into a throwaway rootless Podman
Mealie v3.31.0 on the main computer's loopback accepted the importer's token (non-admin, `canOrganize`) and rejected
the default admin login, so users, secrets and the changed admin password were restored; the container and every
 local copy of the archive were removed afterwards. Retention 14 (owner).

**External-disk copy and restore (2026-12-04, recipe-2ns.24).** A second user crontab entry at 03:47 UTC copies
finished archives to a private directory on the UUID-pinned ext4 disk, with retention of 14. The first run brought
the external disk up to six archives; all six checksums passed independently and both archives and checksum files
were mode `0600`. Running the exact cron command with a minimal environment verified all six without recopying.
Wrong-UUID and absent-mount checks failed before copying; pruning and corruption handling were exercised with
synthetic archives.

The newest external archive matched the source SHA-256. A private staging restore verified both Mealie and Inbox
SQLite databases, populated recipe and job tables, and restored WebP images. Mealie v3.31.0 passed its application
health check in a disposable container with networking disabled. The Inbox database was checked offline.
The attached disk protects against internal storage failure; it is in the same HomeLab as the primary copy.

**Interrupted backups (2026-12-11, recipe-m78).** The HomeLab's `/bin/sh` is dash 0.5.12. dash runs no EXIT trap
when a signal ends a script, so `backup.sh` up to v0.3.0 left Mealie and the Inbox stopped after a TERM. That was
first confirmed with stand-in services named like the real ones. At shutdown, cron's `KillMode=process` lets
no signal reach the job before Docker has gone, so the restart fails. After the boot, Docker's `unless-stopped`
policy leaves containers that were stopped by hand stopped.

The fix turns TERM, HUP and INT into an exit, and records what it stopped in a marker that `--recover` (`@reboot`)
or the next backup uses. It also locks out overlapping runs. `tests/test_backup.py` covers 35 cases with a fake
Docker that finishes a stop after its client dies.

- **The fix:** all 35 cases pass under bash as `sh`. The first 33 passed under Ubuntu's dash 0.5.12 here; the
  reviewer then ran all 35 under Ubuntu's dash 0.5.12-12ubuntu3, the release v0.3.1's script and tests.
- **v0.3.0 under dash:** TERM, HUP or INT during the stop, the copy or the restart ended the run with the signal
  and left both services stopped.
- **v0.3.0 under bash:** a TERM, HUP or INT during the stop also left both services stopped. Docker finished the
  interrupted stop after the restart.

**Independent review with real Docker (2026-12-11).** A reviewer ran the fix in nested Docker 29.10.1 with Compose
5.8.1 and Ubuntu's dash 0.5.12, and checked the HomeLab's tools read-only. The reviewer reports these results as
verified:

- **Docker behaviour:**
  - A `start` during a stop returns 0 and changes nothing; the stop then completes.
  - The daemon completes a `compose stop` whose client was killed.
- **Unchanged nights:** a normal night issues the same Docker commands, and writes the same completion line, as
  v0.3.0.
- **A service already stopped when the backup begins** stays stopped, and the completion line names only the
  other one.
- **A second TERM or INT during the restart left services stopped.** Compose handles TERM and INT even while the
  shell ignores them. Since that review, the restart runs in a session of its own (`setsid -w`, which passes the
  exit status on). A fake Compose that handles the signals the same way reproduced the loss, and passes with the
  change under dash and bash.
- **Known limit:** if something starts Mealie during the copy, the archive is taken with Mealie running, and
  nothing reports it.

**Second review with real Docker (2026-12-11).** The same reviewer reports as verified, for the change above:

- **A second signal during the restart** (TERM then TERM, TERM then INT, INT then INT, HUP then HUP) leaves both
  services running and no marker.
- **Unchanged nights:** a normal night is identical to v0.3.0.
- **Tests and install steps:** the 33 tests passed under dash and bash, and the README's crontab step worked under
  bash and zsh.

The reviewer also reports:

- **Shutdown** (the reviewer's inference): with cron's `KillMode=process`, nothing reaches the script before
  systemd's final TERM and KILL of every process. By then Docker has stopped, so the marker stays for the
  `@reboot` line.
- **A KILL of the job's process group during the restart** leaves the Compose command running in its own session,
  and it finishes. A start cut off this way ends with both services running and a leftover marker, which is
  harmless. Since the change below, `--recover` at the next boot restarts those services once; otherwise the next
  backup clears the marker.
- **A race in `--recover`,** present before the change below: a KILL during the restart's stop, then `--recover`
  within seconds. `--recover` reported the services started and removed the marker. Docker then finished the stop,
  which left both services stopped with no marker.

`--recover` now stops the listed services before it starts them, as the restart does. The stop waits for one that
Docker is still doing. A normal boot costs nothing more: without a marker, `--recover` runs no Docker command. Two
cases cover a KILL during the backup's stop and during the restart's stop. Without the change both fail under
bash as `sh`: the start leaves the services Docker is still stopping alone, and `--recover` is still waiting for
them to report healthy after 120 s.

**A signal after the restart (2026-12-11, recipe-kty).** Found by the homelab side while building a wrapper around
the backup, in real nested Docker, and confirmed in v0.3.1's source: once the restart was done the script dropped its
handlers, so a TERM, HUP or INT during the health check (up to about 4 minutes with both services) ended it with no
line in `backup.log`. The archive was complete and the services were running, but readers of the log's last line
saw no result. Since v0.3.2 the run logs one error line naming the archive instead. Four cases cover it (each signal
to the job, TERM to the script alone, an error), plus an unhealthy service that still ends with only the completion
line. All 41 cases pass under bash as `sh` and under dash 0.5.12 (Alpine's, in a throwaway container). Under
dash a `Terminated` or `Hangup` line from the shell, for the health check the signal killed, comes just before the
error line, which stays the last line.

### Home Import Inbox v0.2.0 (2026-12-03–04, recipe-ryy.8)

**Deployment and live checks (2026-12-03).** The HomeLab backup succeeded and Mealie returned healthy before
deployment. The HomeLab Inbox and the main PC worker used v0.2.0 (`9a98a08`), following
[ADR 0010](decisions/0010-home-import-inbox.md). Both services were healthy, the Inbox listened only on the
configured LAN address, and its home page and health endpoint responded. The PC worker authenticated, the
systemd user timer was enabled and started (linger was already enabled), and the first poll exited successfully.
The Inbox showed the PC online, Ollama up, and Mealie reachable.

- **Imports:** The owner submitted three videos through the Inbox. One ran while the other two waited; all three
  completed serially on their first attempt, with Mealie recipe links in the Inbox. The PC worker logged
  `imported` in 78.4 s, 87.9 s, and 122.6 s. Ollama was already up.
- **Pause / Resume:** On an empty queue, Pause disabled **Run now**. Resume re-enabled it, and **Run now** was
  tested on the resumed queue.
- **Backoff / Run now:** A synthetic broken link failed twice, each time scheduling its next attempt about
  24 hours later. After the first failure, **Run now** made it due immediately; the next timer poll processed it.
  **Remove** cleared only the test job, leaving the existing jobs and recipe links intact.
- **Duplicate:** Resubmitting a completed video logged `skipped` in 0.196 s. Both Inbox receipts linked to the same
  Mealie recipe; no second recipe was created.

**Later worker activity (2026-12-03–04).** The retained PC `importer.log` entries for the next 56 distinct Inbox
jobs show 45 imports, eight skips, and three failed attempts, with one recorded outcome per job in this interval.
The imports took 26.1–294.3 s each. These counts describe the worker's results; the log alone does not establish
whether the Inbox received every result or what happened to the failed jobs after this interval.

**Reachability (2026-12-04).** Mealie, the Inbox, and SSH on the HomeLab were reported unreachable from the
main PC at the time of this documentation update. The results above describe the earlier deployment checks.

**Deferred boot check (recipe-ryy.10).** Phone submission while the PC is physically off and scheduled import
after boot remain unverified and are outside the launch criteria. Revisit at an approved shutdown and boot
window with an agreed Ollama startup method.

## 3. Test videos

User-provided (2026-11-27). Media is downloaded only to a temporary scratch directory during tests and deleted afterwards.

| Video | URL |
|---|---|
| V1 | https://youtu.be/-Hay0V7JaqE |
| V2 | https://youtu.be/IrYmAtIYV-0 |
| V3 | https://youtu.be/aaIIXKJWwqg |

## 4. Mealie v3.31.0 hands-on (2026-11-27, tasks recipe-evb.1–recipe-evb.5)

Throwaway rootless Podman container `ghcr.io/mealie-recipes/mealie:v3.31.0` on `127.0.0.1:9925`, SQLite, fresh database.
Source-level facts come from the verified research (docs/decisions/0003).

### Footprint

| Measure | Value | Method |
|---|---|---|
| Image size | 1.08 GB | `podman image inspect` |
| Start to ready (fresh DB, migrations) | ~1 s | container log timestamps |
| RAM idle | 240–280 MB | `podman stats --no-stream` |
| RAM after CRUD, uploads, URL scrape, page renders | 443 MB (cgroup peak 570 MB incl. page cache) | `podman stats`, cgroup `memory.peak` |
| Data dir after tests (2 recipes) | 3.6 MB | `du -sb` |

Fits the 8 GB HomeLab comfortably with the upstream-recommended 1000 MB limit.

### API contract for the importer (bearer API token)

- Long-lived token: `POST /api/users/api-tokens {"name": "...", "integrationId": "recipe-importer"}` → JWT valid 5 years,
  stored in plaintext in the DB (and in backups); revoke by deleting it.
- Create: `POST /api/recipes {"name": "..."}` → 201 with the slug. **Every other field is ignored.** Then
  `PATCH /api/recipes/{uuid}` with the full payload (partial update, atomic on failure). `PUT` is a full replace.
  A name change changes the slug, so key on the recipe UUID. `DELETE` → 200, then 404.
- A title whose slug is taken (the same title, or one differing only in characters the slug drops) is not refused:
  the create still answers 201, with the name `"<title> (n)"` and the slug `<slug>-n` for the first free `n`
  (`RepositoryRecipes.create` retries on the slug's unique constraint). Verified 2026-11-30 (recipe-cs7.29): with
  "One-Pot Gochujang Tomato Chicken Rice" stored, two more creates gave `… (1)` / `…-rice-1` and `… (2)` / `…-rice-2`.
  Mealie v3.31 source: create reserves room for the suffix within 250 characters. A PATCH rename instead slugifies
  the full name and then truncates to 250 characters. It returns HTTP 400 on a slug collision, so adding a
  trailing number may produce the same slug again.
- Units and foods **must exist** and be referenced as `{"id", "name"}` (inline new ones → HTTP 500; `{"id"}` alone
  → 422 in v3.31.0, re-tested 2026-11-30). Mealie links the record by `id` only and does not apply the `name`.
  Resolve with `GET /api/units?perPage=-1&queryFilter=name = "gram" OR abbreviation = "gram"` (`OR` and
  `aliases.name` work), create with `POST /api/units` / `POST /api/foods` (existing name → 409, re-query).
  `queryFilter` has no escape for `"` (or `[`/`]`), and `=` compares Python's lower-cased value against SQLite
  `lower()`, which folds ASCII only: re-check matches client-side.
- Unit and food names are unique only exactly: the constraints are on `(name, group_id)`
  (`ingredient_units_name_group_id_key`, `ingredient_foods_name_group_id_key`), so `POST /api/foods {"name": "salt"}`
  next to an existing "Salt" (or "CRÈME FRAÎCHE" next to "crème fraîche") creates a second food instead of
  answering 409; only the exact name gives 409 (source review, 2026-11-30, recipe-cs7.27). The importer therefore
  fetches the full list once per publish (`perPage=-1`, no `queryFilter`) and matches case-insensitively itself.
- Ingredient quantities: a float is rounded on write with Python's `round(value, 3)`
  (`RecipeIngredient.validate_quantity`, `INGREDIENT_QTY_PRECISION = 3`); integers are kept. Stored and read back
  (2026-11-30): 1/3 → 0.333, 2/3 → 0.667, 1/16 → 0.062 (round half to even). A full-precision value never reads
  back equal, so the importer sends and compares quantities rounded to 3 decimals.
- **Creating units and foods needs the user permission "can organize"** (`Perm.GROUP_ORGANIZE`, 2026-11-30): a
  non-admin user without it gets HTTP 403 on `POST /api/units` / `POST /api/foods`, while lookups, recipe
  create/update/delete and inline tags work. The importer's (non-admin) user needs `canOrganize`.
- Tags, categories, tools: inline `{"name": "..."}` or plain strings. `_resolve_organizer` (source review,
  2026-11-30) matches an existing one by name (SQLite `lower(name)` against Python's `name.lower()`, so ASCII case
  only), then by slug, else creates it; the slug is unique per group (`tags_slug_group_id_key`). The slug comes from
  python-slugify 9.1.3 with text-unidecode, which transliterates: "Jalapeño" → `jalapeno`, "Straße" → `strasse`,
  "Smørrebrød" → `smorrebrod`, "Œufs" → `oeufs`, "1,000 Island" → `1000-island`, "Ξηροί καρποί" → `kseroi-karpoi`,
  "ラーメン" → `ramen`. A name whose slug is empty (emoji, punctuation) is never slug-matched. So "Jalapeño" sent
  next to an existing tag "jalapeno" links that tag.
- Times: send integers `prepTimeSeconds`, `performTimeSeconds` (UI "Cook Time"; `cookTime` was removed in v3.31.0),
  `totalTimeSeconds`; step `durationSeconds`. Time strings are stored verbatim (`"PT10M"` stays text).
- Section headers: `title` on the first ingredient or step of a section.
- No range quantities (`"2-3"` → 422) and no per-recipe "disable amounts": store the lower bound with the range in
  `note`/`originalText`, or a note-only line. Viewers get a metric/imperial toggle and a servings scaler.
- **Always send the full `settings` object** on PATCH/PUT. A partial `settings` (or a PUT without it) resets all
  settings to model defaults, including `public: true` (verified: a private recipe became public).
- Duplicate lookup: `GET /api/recipes?queryFilter=orgURL = "https://www.youtube.com/watch?v=<id>"` or
  `extras.key_name = "youtubeId" AND extras.value = "<id>"`. Comparison is **case-insensitive** while YouTube ids are
  case-sensitive: re-check exact equality client-side. Store the canonical `watch?v=` URL (the `youtu.be` form does
  not match).
- Hero image: `PUT /api/recipes/{slug}/image`, multipart `image=@file`, `extension=jpg|png|webp`. This route takes
  **only the slug**: by id it answers 500 `NoResultFound` after already writing the image files (2026-11-30).
  `GET`, `PATCH` and `DELETE /api/recipes/{slug}` accept the slug or the id.
- Assets: `POST /api/recipes/{slug}/assets`, multipart `name`, `icon=mdi-image`, `extension`, `file`; stored as
  `recipes/<id>/assets/<slugified-name>.<ext>`.

Minimal working PATCH body (abridged; ids resolved beforehand):

```json
{"description": "...", "orgURL": "https://www.youtube.com/watch?v=VIDEO_ID",
 "recipeServings": 2, "recipeYieldQuantity": 2, "recipeYield": "plates",
 "prepTimeSeconds": 600, "performTimeSeconds": 900, "totalTimeSeconds": 1500,
 "recipeIngredient": [
  {"title": "For the sauce", "quantity": 2, "unit": {"id": "<clove-id>", "name": "clove"},
   "food": {"id": "<garlic-id>", "name": "garlic"},
   "note": "(2-3 cloves), thinly sliced", "originalText": "2-3 cloves garlic, thinly sliced"},
  {"quantity": null, "unit": null, "food": {"id": "<salt-id>", "name": "salt"}, "note": "to taste"}],
 "recipeInstructions": [{"title": "Cook the pasta", "text": "... [▶ 00:45](https://www.youtube.com/watch?v=VIDEO_ID&t=45s)", "durationSeconds": 540}],
 "tags": [{"name": "Pasta"}], "recipeCategory": [{"name": "Dinner"}],
 "notes": [{"title": "Source", "text": "..."}],
 "extras": {"importer": "recipe-importer", "youtubeId": "VIDEO_ID"},
 "settings": {"public": false, "showNutrition": false, "showAssets": true, "landscapeView": false,
              "disableComments": false, "locked": false}}
```

`POST /api/recipes/create/html-or-json` with schema.org JSON-LD also works but turns every ingredient into an unparsed
note, loses the yield label and drops cuisine/author/video; the native path above is preferred.

### Markdown and timestamped links in steps

Rendered in headless Chromium (anonymous view of a public recipe):

- Markdown links and bare URLs become working links, e.g. `[00:45](https://www.youtube.com/watch?v=ID&t=45s)`.
  They open in the same tab; raw `<a href="…" target="_blank">` is kept. Clicking any link in a step also toggles the
  step to "done" (whole step card is clickable).
- Images render from relative `/api/media/recipes/<id>/assets/<file>` or absolute URLs (media needs no auth). They are
  not width-constrained: use raw `<img src="…" width="100%">` (`style` max-width is stripped).
- A `youtube-nocookie.com/embed/ID?start=<s>` iframe renders as a playable embed; other hosts, scripts, event
  handlers and `javascript:` links are stripped.

### Stored images

Every hero upload is re-encoded to WebP q80 and the upload is discarded; assets are stored byte-for-byte.

| Upload | original.webp | min-original.webp | tiny-original.webp | Total stored |
|---|---|---|---|---|
| 1920×1080 JPEG (798 KB) | 1920×1080, 588 KB | 1024×576, 63 KB | 600×600, 55 KB | 706 KB |
| 1280×720 (YouTube thumbnail) | 1280×720, 105 KB | 1024×576, 73 KB | 600×600, 60 KB | 238 KB |
| 640×360 JPEG (96 KB) | 640×360, 71 KB | 640×360, 71 KB | 600×600 (upscaled), 83 KB | 225 KB |
| 854×480 PNG, V1 cover frame t = 400 s (369 KB), 2026-11-30 | 854×480, 26.6 KB | 854×480, 26.6 KB (same file, not enlarged) | 600×600, 24.8 KB: centre 480×480 crop enlarged 1.25× | 77.9 KB |

Only the three WebP files are kept (`data/recipes/<id>/images/`); the PNG upload is discarded. The 854×480 original
is SSIM 0.987 against the uploaded PNG. The UI uses `original` on the recipe page, `min-original` on recipe cards
and `tiny-original` only for list thumbnails (`RecipeCardMobile` avatar ≈ 100 CSS px, `RecipeCardLineItem` 56×40).

Conclusion (2026-11-30, replaces "upload a 1280×720 frame"): the cover is the chosen frame at the download's own size,
854×480 from 480p, uploaded as PNG (§5, recipe-cs7.8). Mealie stores ≈ 78 KB per recipe, well under the
PROJECT.md §10 target. Pre-encoding WebP gains nothing.

Mobile check (headless Chromium, 390×844 viewport at device scale 3, anonymous view through a temporary share link
of the private recipe, deleted afterwards): the hero fills the width and looks sharp enough (854 px drawn at
1170 device px). Section titles, quantities, units, the "Source" and "Import warnings" notes (Markdown lists) and the
timestamp links all render correctly. `tiny-original` is upscaled from the 480 px height but is only drawn at
≤ 300 device px. Verdict: usable on mobile; no need for a 720p frame (option (b)) or the thumbnail.

### Publishing V1 with the importer (2026-11-30, recipe-cs7.9)

`importer.mealie.publish()` against the throwaway v3.31.0 instance, as the non-admin importer user with
`canOrganize`. Input: the V1 draft fixture through the cs7.7 validation, plus the cover from `media.write_cover()`.
The test fixture `tests/fixtures/recipe/v1-draft.json` now holds an invented recipe (recipe-i8j.51), and this section describes the historical V1 draft.
The recipe was published, read back and verified in 1.46 s (5 units and 18 foods created on the empty database;
"soy sauce" occurs twice and was created once). Settings were stored complete and private. The URL is
`<mealie>/g/<group-slug>/r/<recipe-slug>`, as the UI shows it. Before the fix, the first attempt failed with 422 on
`unit: {"id"}`; the half-created recipe was deleted as designed.

Same title again (2026-11-30, recipe-cs7.29): with the V1 recipe already stored, publishing V1 twice more gave
"One-Pot Gochujang Tomato Chicken Rice (1)" and "(2)" at slugs `…-1` and `…-2`; both verified (0.46 s and 0.47 s,
cover set, private) once verification accepted Mealie's ` (n)` suffix. Before, the name check failed and the recipe
was deleted. The two extra recipes were deleted afterwards.

Fractions, accents and case variants (2026-11-30, recipe-cs7.27): the V1 recipe was re-published and verified in
0.44 s. A recipe with `小さじ1/3`, `1/16 cup` and `2/3 cup` was stored as 0.333, 0.062 and 0.667 and verified; its
tag "Jalapeño" linked a pre-existing tag "jalapeno", and "Café"/"cafe" were sent as one tag. A second recipe with the
food "CRÈME FRAÎCHE" reused the existing "crème fraîche" (still one food of that name) and verified. Both check recipes
were deleted. Before the fix, the 1/3 quantity failed read-back and the recipe was deleted (reproduced by the review
with a fake that rounds like Mealie).

### Staged publication on Mealie v3.31.0 (2026-12-01, recipe-2ns.18)

Verified against a fresh loopback-only rootless Podman instance. `publish()` used a token for a non-admin user with
`canOrganize`. All calls went to Mealie except the explicitly injected HTTP 503 responses below.

- **Publish and repeat:** `GET /api/recipes/<staging-slug>` returned 404 before creation. `POST /api/recipes` with
  only `name` returned 201 with the exact staging slug as a JSON string. The staging PATCH and
  `PUT /api/recipes/<staging-slug>/image` returned 200, and the WebP read by recipe UUID returned 200. The final PATCH
  by UUID returned 200, regenerated the slug from the new name and left the old slug returning 404. The final record
  was private with its cover, canonical `orgURL` and `extras.publicationKey`. The exact same input and cover returned
  the same URL with only GETs and no extra record.
- **Source lookup:** `GET /api/recipes` with `perPage=-1` and `queryFilter=orgURL = "<url>"` returned the matching
  UUID even when the case of the video ID in the filter differed. The list preserved the stored URL's case and
  omitted `extras`; a full GET by UUID returned the publication key. The importer compares the source URL exactly.
- **Rollback and resume:** Injected a 503 on the stored WebP read after a real upload. The real DELETE by UUID
  returned 200; both recipe and image then returned 404, and retry published with a new UUID. With a 503 also
  injected on DELETE, the staged record still had its image and no `orgURL` or publication key. Retry found it by
  staging slug, reused its UUID without a POST, and left the staging slug returning 404.
- **Title collisions:** Renaming to an occupied slug returned 400 with `detail.message = "Recipe already exists"`.
  An ordinary same-title collision published as `Title (1)` at `title-1`. For two distinct titles sharing their
  first 250 slug characters, PATCH truncated away trailing disambiguators; `(1) ` prefixed to the full second title
  produced a different 250-character slug. Retries returned each existing URL. Direct POST on a separate pair
  sharing 250 characters instead reserved room for `-1`, shortening the base to 248 characters before appending it.

No publisher change was needed. Removed the test container and its scratch data after verification.

### Step pictures as recipe assets (2026-12-01, recipe-i8j.6)

Throwaway loopback-only rootless Podman Mealie v3.31.0 with a fresh data directory; the non-admin importer user with
`canOrganize` and its token, as in production. Removed with its data afterwards.

- `POST /api/recipes/<slug>/assets` (multipart `name`, `icon`, `extension`, `file`) returned **200** with
  `{"name", "icon", "fileName"}`; "Step 3" became `step-3.webp`, stored byte for byte in
  `data/recipes/<id>/assets/`. Media under `/api/media/recipes/<id>/assets/<file>` needs no token.
- **Re-uploading the same name does not replace the file:** Mealie stores `step-3_<8 hex>.webp` next to it and appends
  a second asset entry. A retry that only uploaded again would duplicate files and entries.
- A PATCH with `assets` replaces the list, and **deletes the files the list no longer names** (`[]` empties the
  directory). A PATCH without `assets` keeps the list. The step text with a raw `<img>` is stored verbatim.
- Renaming the recipe (new slug) keeps the asset URLs working: they use the recipe id. Deleting the recipe removed its
  directory with the assets (a recipe whose assets had already been emptied left an empty directory).
- `importer.mealie.publish()` with three step pictures (16.2, 15.5 and 16.5 KB): the assets and the files on disk
  matched the uploads, each step ended with its `<img>`, the recipe stayed private, and the same input again returned
  the same URL with GETs only. With a 503 injected on reading back a stored picture, rollback deleted the staging
  recipe and its files; with the DELETE failing too, the stage kept its three assets, and the next run resumed it
  (no create) and ended with exactly three entries and three files, `step-1.webp` to `step-3.webp`.
- `recipe storage` counted 126,124 bytes per recipe, equal to the six files on disk (the cover's three WebP files,
  77,908 bytes, plus the three pictures).
- Mobile check (headless Chromium, 390 px wide, through a temporary share link): each picture fills the step card
  under the instruction and its timestamp link; a step without a picture stays text only. With `showAssets` on
  (the importer's settings until then), the page also listed the pictures in an "Assets" card ("Step 1" … with
  thumbnails and download buttons), repeating them. Since then the importer sends `showAssets: false` within the
  complete settings object. Re-checked on a second fresh throwaway instance: the stored settings had
  `showAssets: false`, the rendered page had no "Assets" card, and both step pictures still showed in their steps.

### Renaming existing recipes (2026-12-04, recipe-822.15)

Question: can an existing import get a clearer title while its UUID, source, content, media, Inbox receipt and other
links stay intact? The evidence comes in two kinds, kept apart below: a **source audit** of the pinned v3.31.0 tag
(read, not executed) and **runtime observations** from one isolated staging run. No live data was read and nothing was
renamed on the HomeLab.

**Staging setup.** Rootless Podman with
`ghcr.io/mealie-recipes/mealie@sha256:97e21ac96e9a8d1ee15aaf558ba3f14998936b9d6f334e40ebb4c6c2127dc12f` (v3.31.0),
`--pull=never`, published only on `127.0.0.1:9927`, fresh SQLite
database. Users: Mealie's default admin and a synthetic non-admin importer user with `canOrganize`, which owns the
published and the locked fixture and made every rename. Fixtures, all synthetic:
- a recipe published with `importer.mealie.publish()`, with a cover and two step pictures;
- a locked recipe with a category, a tool, nutrition, a note and step→ingredient references;
- a recipe whose slug serves as the collision target.

The published recipe also got a rating and favourite, a comment, a timeline event, "made it", a meal plan entry, a
shopping-list item and a share link. Run `20261204T165316Z.46PEK1`: 14 PASS, 4 FAIL, 3 INFO. Its reports and
snapshots stay in the git-ignored `temporary/822-15/`, not in the repository.

**Source audit (Mealie v3.31.0 tag; paths are relative to the Mealie repository).**
- **Routes that take a name.** In `mealie/routes/recipe/recipe_crud_routes.py` only four routes accept a recipe body
  with a name: `PUT /api/recipes/{slug}` (`:706`), bulk `PUT /api/recipes` (`:729`), `PATCH /api/recipes/{slug}`
  (`:754`) and bulk `PATCH /api/recipes` (`:777`). `{slug}` also accepts the UUID
  (`mealie/services/recipe/recipe_service.py:193-204`). Duplicating (`:684`) creates a new recipe with a new UUID.
  The "last made", image and asset routes take no recipe name.
- **Web UI.** The recipe editor saves the whole recipe with `PUT /api/recipes/<slug from the page address>` and then
  moves the page to the new slug (`frontend/app/components/Domain/Recipe/RecipePage/RecipePage.vue:470-488`;
  `updateOne` is a PUT, `frontend/app/lib/api/base/base-clients.ts:71-72`). The recipe data page's owner change sends
  bulk `PATCH /api/recipes` (`frontend/app/pages/group/data/recipes.vue:446-460`). No UI caller of bulk PUT was found.
- **One write path.** Each of the four routes ends in `RepositoryRecipes.update` → `entry.update` → the recipe model's
  `__init__` (`mealie/repos/repository_recipes.py:315-365`; `recipe_service.py:724-741, 764-770`). PATCH keeps only
  the fields set in the request, then overlays them on a dump of the stored recipe
  (`mealie/repos/repository_generic.py:259-267`). So a body with only `name` still passes every child list back in.
- **Slug.** The slug is regenerated only when the name differs from the stored one (`repository_recipes.py:319-320`).
- **Steps.** The recipe model rebuilds every step whenever `recipe_instructions` is present
  (`mealie/db/models/recipe/recipe.py:212-213`). `RecipeInstruction` excludes an incoming `id`
  (`mealie/db/models/recipe/instruction.py:44-50`), so each rebuilt step gets a new `GUID.generate` (`:31`). Its
  ingredient and note reference links are rebuilt with it (`:53-57`). These two link tables hold the only foreign
  keys to a step row (`:11`, `:21`). The recipe page uses `step.id` as a render key and for section-title editor
  state (`frontend/app/components/Domain/Recipe/RecipePage/RecipePageParts/RecipePageInstructions.vue:214-349`).
- **Ingredient rows.** Their `id` is excluded the same way (`mealie/db/models/recipe/ingredient.py:547-553`). The
  upstream comment says "ingredient rows are destroyed and recreated on every recipe save" (`:560-562`).
- **Consequence.** Every successful PUT or PATCH through these routes gives every step a new ID: each UI save, each
  bulk edit, and the importer's own publish PATCHes. The exclusion is unconditional; no documented route or option
  keeps the IDs. `dateUpdated` is set on every update (`recipe.py:230`).
- **Slug-change side effects.** `check_assets` tries to copy a directory named after the old slug. Media live under the
  UUID, so the copy fails and Mealie logs ERROR `Recipe Directory not Found: <old slug>`
  (`recipe_service.py:152-161`). A taken slug raises an integrity error, answered with 400 `Recipe already exists`
  (`recipe_crud_routes.py:153-157`).
- **Page URLs.** For a logged-in member of the group, `/g/<group>/r/<x>` looks `<x>` up by slug only. If nothing
  matches, it returns the app with HTTP 404 (`mealie/routes/spa/__init__.py:239-258`, lookup at `:251`). Everyone else
  takes the public path, which answers 404 for a private recipe or a private group (`:214-236`). By source, an old slug
  and a UUID page URL therefore both answer HTTP 404 to a logged-in member. Whether the app in that 404 page still
  shows the recipe was not checked.

**Runtime observations (staging run).**
- **Stable reads.** For each fixture, two reads by UUID and one by slug were identical (C01).
- **Linked activity.** The rating changed `rating` and `updatedAt`, and the comment changed `comments`. The favourite,
  timeline event, "made it", meal plan, shopping list and share link changed no recipe field. None changed
  `dateUpdated` (C04).
- **Name-only rename.** `PATCH /api/recipes/<uuid>` with `{"name": "Staging Braised Pork"}` answered 200 with the
  predicted slug; the response equalled the stored record.
  - Changed: `name`, `slug`, `dateUpdated`, `updatedAt` and both `recipeInstructions[].id`.
  - Identical: everything else, including ingredients and their `referenceId`s, step texts, notes, assets, image,
    settings, tags, extras, `orgURL`, `createdAt` and `dateAdded` (C07, C08).
- **Same-slug rename.** `Staging Braised Pork!` answered 200 and kept the slug; both step IDs were new again (C14).
- **Old slug.** `GET /api/recipes/<old slug>` answered 404, not a redirect. This is also the slug at the end of the
  recipe URL an Inbox receipt stores. The UUID and the new slug answered the same recipe (C10).
- **Stale editor.** The admin's `PUT /api/recipes/<old slug>` with the pre-rename record answered 404
  `No Entry Found` and changed nothing (C12).
- **Collision.** Renaming to `Staging Collision Target` and to `STAGING collision TARGET!` (both give the existing
  target's slug) answered 400 `Recipe already exists` both times. Neither recipe changed, timestamps included (C13).
- **Rollback.** Renaming back to the original name restored the original slug.
  - The receipt's slug answered 200 with the same UUID, and the intermediate slug answered 404.
  - Against the record before the first rename, only `dateUpdated`, `updatedAt` and the step IDs differed. The steps
    got new IDs, not their original ones (C15).
- **Locked recipe.** The owner renamed the locked fixture by UUID and back: 200 twice, still locked, slugs as
  predicted. Step→ingredient `referenceId`s, category, tool, nutrition, note and settings were unchanged; the step IDs
  were new after each rename (C17).
- **Media.** The three cover WebP files and both step pictures were byte-identical under the UUID path after the
  rename and after the rollback (C09, C15).
- **Linked records.** The rating, favourite, comment, timeline event, "made it", meal plan entry, shopping-list item
  and share link kept the UUID. The meal plan, shopping list and share link showed the current slug each time
  (C10b, C16).
- **Container log.** Each slug change logged `Recipe Directory not Found: <old slug>` at ERROR, including the
  importer's own staging-to-final rename during publication. The same-slug rename logged no such line. The two refused
  collisions logged `SQL Integrity Error on recipe controller action`. Each of these lines appeared twice in a row, and
  there was no traceback (C19).
- **Dry-run draft (unmerged).** The draft `retitle` dry run sent only GETs and changed nothing (C06).
  - It flagged the locked recipe.
  - It classified the published recipe's rename as ready, and as held when an Inbox receipt links that recipe.
  - It skipped the locked recipe's rename onto the taken slug.
  - After the rename and rollback, both reviewed proposals were skipped as drift (C18).

**Limitations.**
- **Scope.** One run on a fresh SQLite instance with synthetic fixtures. Only the recipes' owner renamed; non-owner
  and other-household permissions were not tested.
- **Page check.** The run's only page request was `GET /g/home/r/<old slug>` for the private recipe. It answered HTTP
  404 `text/html`. The run artifacts did not record whether the request carried a login session.
  - Without a session, any private recipe answers 404 (`spa/__init__.py:223-231, 245-246`). This request therefore
    shows nothing about what a logged-in member gets for the old slug or the UUID page URL.
  - No UUID page URL was requested, and no browser check was made.
  - The separate [Inbox receipt browser check](#inbox-recipe-links-after-a-rename-2026-12-05-recipe-ryy11)
    below verifies these routes with a real login.
- **Not exercised at runtime.** Bulk PUT/PATCH, UI saves and a successful single PUT were not run, so their step-ID
  behaviour rests on the source audit only. So does the regeneration of ingredient row IDs: the run's API responses
  carry no ingredient row ID, only `referenceId`.

**Status.** Retrospective title cleanup is optional and deferred. No supported v3.31.0 update path preserves
internal row IDs (source audit; instruction ID regeneration observed for single PATCH). Revisit only if the
owner requests a live review and accepts the ID changes. Hold slug changes that would break or may affect
stored links; any batch of writes requires separate approval and a verified backup. No production recipes
were renamed.

### Category-only updates on Mealie v3.31.0 (recipe-ek1)

2026-12-11, fresh rootless Podman/SQLite with the cached
`ghcr.io/mealie-recipes/mealie@sha256:97e21ac96e9a8d1ee15aaf558ba3f14998936b9d6f334e40ebb4c6c2127dc12f`,
published on loopback only. A synthetic recipe owner used a non-admin importer token with `canOrganize`.
New publication reused a mixed-case equivalent category (`sOuPs AND sTeWs`) by ID and preserved the tags.
Publishing the same draft twice returned the same link. A second draft created `Desserts` inline.
The [historical preview](CATEGORY-BACKFILL.md) listed four recipes: one exact review proposal with the
existing category ID, two preserved, and one unmarked. Its GET scan left the proposal's snapshot unchanged.

Each update fixture had two steps and two ingredients, ingredient and note links from a step, a reference
to another recipe from an ingredient, and a timestamp link. It also had a cover and step asset, tag, tool,
private settings, meal-plan entry, share, comment, favourite, and rating. The bulk fixture had a manual
category before the append. Both routes were called with only the fields below:

| Route | Request body | Result |
|---|---|---|
| `PATCH /api/recipes/{uuid}` | `{"recipeCategory":[{"id":"…","name":"…"}]}` | 200; set the category |
| `POST /api/recipes/bulk-actions/categorize` | `{"recipes":["slug"],"categories":[{"id":"…","name":"…"}]}` | 200; added the category and retained the manual category |

Both operations regenerated two instruction UUIDs, two internal ingredient row IDs, and both instruction
association row IDs. Read-only SQLite queries verified the internal IDs; every write used the supported API.
Ingredient/note `referenceId`s and their links, including the referenced recipe UUID, were unchanged.
After accounting for instruction IDs, only `recipeCategory`, `dateUpdated`, and `updatedAt` differed in
the full recipe response. API lookups by recipe UUID and slug still agreed. Source and timestamp links,
settings, tags, tool, comment, `createdAt`, and `dateAdded` remained intact. The meal-plan and share entries
still pointed to the same UUID and slug; their nested recipe summaries reflected the update. Favourite and
rating rows were unchanged, as were the SHA-256 hashes of the three cover variants and the step asset.
Replaying the bulk append kept one association per category and regenerated ingredient row IDs again.

In the pinned source, `services/recipe/recipe_bulk_service.py` (`categorize`) calls the same recipe
repository update that rebuilds instruction and ingredient rows. It can log and swallow a per-recipe
error, so HTTP 200 on bulk also needs per-recipe readback to establish success. The generic bulk PATCH uses
the same rebuild path (see the title-update audit above). This run exercised the category-specific bulk
endpoint and single PATCH on synthetic, owned recipes. It did not establish safety for other roles,
all associations or media layouts, other releases, or production data.

The subsequent operator-run rollout verified the pre-change backup SHA-256, SQLite integrity, and backed-up
media against live files before writing. It applied one category-only PATCH per reviewed recipe and verified
full recipe readback by UUID and slug, logical references, and media after each save. The final inventory had
no uncategorized completed imports. The shipped backfill CLI remains preview-only.

### Inbox recipe links after a rename (2026-12-05, recipe-ryy.11)

On the same pinned Mealie v3.31.0 digest above, headless Chromium opened the links as full page navigations
against a fresh, loopback-only rootless Podman instance. A synthetic non-admin group member logged in through
Mealie's form (`GET /api/users/self` returned 200 and the expected member). The member owned one private
synthetic recipe. A name-only PATCH by UUID changed its slug and kept its UUID and privacy setting.

| Signed-in navigation | HTML document | App's recipe API request | What Chromium showed |
|---|---:|---:|---|
| Original slug before rename | 200 | 200 | Original title and instructions |
| Original slug after rename | 404 | 404 | “No Entry Found”; no redirect or recipe |
| Current slug after rename | 200 | 200 | Renamed title and instructions |
| UUID before and after rename | 404 both times | 200 both times | Original, then renamed title and instructions; URL stayed on the UUID |

In fresh signed-out browser contexts (`/api/users/self` returned 401), both the current slug and UUID URLs
for this private recipe returned 404 for the HTML and for the public recipe API request. Mealie routed to
login with the original path as the redirect target. After login, both links resumed to that path and
rendered the renamed recipe. No recipe content appeared before login.

**Receipt limit.** The UUID works here because the JavaScript app starts from Mealie's 404 response and
fetches the recipe by UUID. The server recognizes only the slug as a recipe page and Mealie emits slug-based
page URLs. No supported stable private recipe page was found on this pin. Inbox `imported` and duplicate
`skipped` receipts therefore still store the slug URL; an already stored link stops opening the recipe when
that slug changes. There was no receipt code or data change.

### Languages (source review, 2026-11-28)

Recipe output is English only (PROJECT.md §8), so units and foods stay English records (seed the group with English
units). The Mealie UI language is independent of recipe content: v3.31.0 also ships Japanese and Portuguese UI
translations and seed data; their completeness was not checked.

### Native import without AI

`POST /api/recipes/create/url` with a test video URL (no AI provider): 201 in 1.3 s, an OpenGraph placeholder recipe
(video title, truncated description, thumbnail, "Could not detect ingredients/instructions"). It matches orgURL
duplicate checks and repeat calls create `-1` copies. The built-in video importer runs only with a group audio provider
configured (not done; see docs/decisions/0003).

## 5. Source retrieval, captions and frames (2026-11-27, task recipe-dy1.3)

| | V1 `-Hay0V7JaqE` | V2 `IrYmAtIYV-0` | V3 `aaIIXKJWwqg` |
|---|---|---|---|
| Content | English, spoken quantities, 8 chapters | Japanese, quantities only on screen and in description | Japanese, **no speech** (music only), on-screen text |
| Duration | 564 s | 595 s | 90 s |
| Description | no ingredient list (link to blog) | full JA+EN ingredient list | full JA ingredient list |
| Manual subtitles | none | none | none |
| ASR captions | `en-orig` good (one dropped unit) | `ja-orig` with typical ASR errors, no quantities | `[Music]` only |
| 480p download (H.264 + original audio) | 34.0 MB, 11 s | 32.1 MB, 16 s | 10.0 MB, 10 s |

Working commands (yt-dlp 2026.11.23, node as JS runtime; the bundled `yt_dlp_ejs` 0.8.0 solves challenges):

```bash
yt-dlp --ignore-config --js-runtimes node -J -- VIDEO_ID                       # metadata
yt-dlp --ignore-config --js-runtimes node --skip-download --write-auto-subs \
       --sub-langs "<lang>-orig" --sub-format json3 -- VIDEO_ID                # captions, one language per call
yt-dlp --ignore-config --js-runtimes node \
       -f "bv*[height<=480][vcodec^=avc1]+ba[ext=m4a]/b[height<=480]" --merge-output-format mp4 -- VIDEO_ID
```

**2026-12-01 (recipe-cs7.40):** For the hardened video download command, see `download_video` and `VIDEO_FORMAT` in
[`importer/sources.py`](../importer/sources.py). Every selector uses `[protocol=https]`, the FFmpeg merger reads inputs
as MP4 (`--ppa 'Merger+ffmpeg_i:-f mp4'`), and yt-dlp fixups are disabled (`--fixup never`). Format and thumbnail URL
validation rejects schemes other than HTTP and HTTPS; [`importer/media.py`](../importer/media.py) opens downloaded video
with `-f mp4`.

- Machine-translated caption tracks (`tlang`) failed with HTTP 429 every time; a 429 aborts the remaining languages
  of that call. `<lang>-orig` tracks always worked. Parse json3 (line events, word offsets), not the rolling VTT.
- Default `ba` picks the original-language audio; `wa` picks an auto-dub. Without a JS runtime some formats vanish.
- Check the description first: two of three test videos carry the full ingredient list there.
- **FFmpeg pitfall:** `fps=1/10` labels frames ≈ 5 s early. Use a select filter, which is within 33 ms:
  `ffmpeg -i video.mp4 -vf "select='eq(n\,0)+gt(floor(t/10)\,floor(prev_t/10))',showinfo,scale='if(gte(iw,ih),768,-2)':'if(gte(iw,ih),-2,768)':flags=lanczos" -fps_mode vfr -q:v 6 out/%06d.jpg`
  (rename by the `showinfo` pts). 10 s sampling gave 57/60/10 frames, 1.3/1.5/0.2 MB at 768 px.

### Frames, audio and cover on V1 (2026-11-30, tasks recipe-cs7.5, recipe-cs7.8)

`importer/media.py` with FFmpeg n9.0.2 on the V1 480p download (854×480, 29.97 fps, 564 s):

| Output | Result |
|---|---|
| Frames every 10 s at 768 px, JPEG `-q:v 6` | 57 frames in 1.1 s, 1.26 MB (22 KB each); every label within 33 ms of the frame's pts |
| Same, "1280 px" without upscaling | 854×480, 1.43 MB |
| Same, 1280 px with `allow_upscale` (ADR 0004 frames that must be read) | 1280×720, 2.35 MB (41 KB each) |
| Cap of 30 frames | Spacing 18.8 s over the whole video (0–545 s), 0.65 MB |
| Audio for whisper.cpp (16 kHz mono 16-bit PCM WAV) | 0.2 s, 18 MB |

FFmpeg JPEG `-q:v` against ImageMagick's quality estimate: 2 → 94, 3 → 90, 4 → 86, 5 → 83, 6 → 79, 8 → 72.

Cover options for one finished-dish frame (t = 380 s). "WebP" approximates Mealie's re-encode with FFmpeg libwebp
at quality 80; SSIM is against the losslessly decoded frame.

| Option | Cover | Upload | WebP | Cost |
|---|---|---|---|---|
| (a) Frame from the 480p download, PNG | 854×480 | 452 KB | 35 KB, SSIM 0.983 | None: the file is already local |
| (a) Same, JPEG `-q:v 2` / `-q:v 3` | 854×480 | 90 / 68 KB | 34 KB, SSIM 0.981 / 0.980 | |
| (b) One frame by seeking the 720p H.264 stream URL in the cached info.json | 1280×720 | 117 KB (JPEG `-q:v 3`) | 56 KB | 1.4 s; signed URL (expires after ≈ 6 h) with request headers: a second network path |
| (c) YouTube thumbnail (`maxresdefault.webp`, listed as 1920×1080, actually 1280×720), PNG | 1280×720 | 952 KB | 100 KB | 0.8 s yt-dlp download; the creator's picture (V1: the dish, a face and large title text) |

**Decision (recipe-cs7.8):**

- The cover is the frame the model chose. It must be one of the frames sent, and it is taken again from the download
  at its exact pts. It keeps the download's own size (longest edge ≤ 1280 px, never upscaled, so 854×480 from 480p).
- It is written as PNG, keeping only image and colour chunks. Mealie discards the upload after re-encoding it to WebP
  (§4), so the upload's size does not matter and PNG adds no second lossy step. On FFmpeg n9.0.2 (recipe-cs7.21),
  `-map_metadata -1` and bitexact flags still let tagged JPEG and WebP thumbnails produce `IHDR pHYs eXIf IDAT… IEND`.
  After autorotation and scaling, the `sidedata=mode=delete:type=31` filter removes EXIF, including the comment,
  yielding `IHDR pHYs IDAT… IEND`. Both 480×360 sources with EXIF orientation 6 produced 360×480 pixels identical
  to a single explicit clockwise rotation. The PNG encoder did not copy `tEXt`, `zTXt` or `iTXt` from a tagged PNG.
  Deleting only EXIF, stereo and HDR side data also keeps `iCCP`, which deleting all side data would lose.
- Without a valid choice (no frame chosen, or a frame that was not sent), the YouTube thumbnail gets the same
  treatment. Without either, the recipe has no cover.
- Option (b) works, but it adds a second network path only to look sharper on large screens; revisit it if covers
  look soft in Mealie.
- A "last stable frame" fallback was rejected: V1 ends with tasting shots with burned-in subtitles.

This decision replaces the "1280×720 frame" conclusion of §4 Stored images. Measured in the real publish
(recipe-cs7.9, §4 Stored images): the V1 cover (t = 400 s, 854×480 PNG, 369 KB) is stored as 26.6 + 26.6 + 24.8 KB
of WebP and is usable on mobile. That frame has a burned-in subtitle, which the cover then shows (follow-up
recipe-cs7.26).

Thumbnail fallback (recipe-cs7.20, 2026-11-30): the import downloads the thumbnail only when validation left no
cover frame, using `sources.download_thumbnail` on the cached info.json, so nothing is extracted again. The file is
saved as `<id>.thumbnail.<ext>`, and a failed download means no cover, never a failed import. On V1 the download
took 0.90 s and gave a 104,024-byte 1280×720 WebP, which `write_cover` turned into a 1280×720 PNG (952 KB).

**Cover text preference trial (2026-12-01, recipe-cs7.26).** Ran the real importer through draft validation with
`gemma4:12b`, without publishing. For the full draft comparison, regenerated the original-prompt drafts on the same
video, transcript and frames as each revised-prompt run; the first baseline had retained only the cover findings.
The trial told the recipe model to choose a clean finished-dish shot ahead of one with a subtitle or prominent text,
and to keep the best finished-dish shot if no clean one was available.

| Video ID | Original cover | Trial cover / repeat | Clean finished-dish frame available? |
|---|---|---|---|
| `-Hay0V7JaqE` | 400 s, burned-in subtitle | 400 s / 400 s, same subtitle | Yes, 20 s; both frames scored 8/10 |
| `IrYmAtIYV-0` | 470 s, clean | 470 s / 470 s, clean | Yes, the selected frame |
| `aaIIXKJWwqg` | 0 s, prominent title and logo | 0 s / 0 s, same title and logo | No; 80 s is a crossfade with a logo and fading title |

The regenerated original covers matched the first baseline. Frame observations matched across all runs and
correctly reported the chosen frames' overlays or lack of text. Compared every validated field, including source
and provenance. Each revised-prompt repeat exactly reproduced its first revised draft. The differences were:

- `-Hay0V7JaqE`: The trial removed a duplicate, unmeasured garnish row and its missing-quantity warning
  (better: the five measured green onions also supply the garnish). It kept that count and changed the note
  about separating whites and greens. The soy sauce note lost the explicit 1 tbsp gochujang condition
  (worse). Four step edits were wording only; all step links and image timestamps stayed the same.
- `IrYmAtIYV-0`: The description named the chicken, the carrot was no longer marked optional, and the warning
  explained which measurements were for the marinade and which for the sauce (better). Ingredient amounts
  were unchanged and the miso note was rephrased. The prep step restored the stated peeling instructions
  (better). The rice rinse, vegetable prep, mushroom sauté and sauce mix links moved from 127/178/237/349 s
  to 130/181/240/354 s (minor timing shifts). Merging the chicken-cutting and marinating steps and the
  rice-cooker loading and cooking steps lost the separate 159 s and 424 s links and their 170 s and 430 s
  images (worse). The remaining step changes were wording only.
- `aaIIXKJWwqg`: The title became English-only, as requested by the recipe prompt. The ingredient notes
  made the stated count of one clove explicit for garlic and ginger but still left both numeric quantities
  null; the green onion note was rephrased. The first step named dashi-flavored miso rather than the brand,
  and splitting the frying step added a relevant image at 40 s (better). Other step changes were wording
  only. There were still no transcript links, and warnings did not change.

The trial did not improve any cover, and it changed recipe content, so the original prompt was kept.

**2026-12-01, cover selection after synthesis (recipe-cs7.26).** For each import, the same model draft was
validated before and after the cover selection rule, with identical validation inputs and warnings. No recipe
was published.

| Video ID | Before | After | Result |
|---|---:|---:|---|
| `-Hay0V7JaqE` | 400 s | 20 s | A clean finished-dish frame replaced a subtitled cover at the same score (8/10). |
| `IrYmAtIYV-0` | 470 s | 470 s | The original cover was already clean. |
| `aaIIXKJWwqg` | 0 s | 0 s | No clean finished-dish frame qualified; the title-overlay cover stayed. |

Every other validated field matched exactly on all three videos.

### Step pictures on V1 (2026-12-01, recipe-i8j.6)

The 57 frames of V1 (every 10 s), each taken again from the 480p download at 854×480 (never upscaled) and encoded as
WebP quality 75 without metadata: 9,178–62,276 bytes, median 17,754, mean 19,028; all under the 100 KB target of
PROJECT.md §10 and plain lossy WebP (`VP8 ` chunk).

Near-duplicates: SSIM of 160×90 grayscale copies between consecutive frames ranged 0.05–0.78 (median 0.13). Viewed
side by side, every pair at 0.42 or more was the same shot (the tasting and talking segments at 430–550 s, the intro
at 0–10 s, the closed pot at 330–340 s), while pairs at 0.27 or less showed different actions (adding gochujang vs.
pepper to the same bowl at 120/130 s; slicing onion vs. spring onion). No pair fell between 0.27 and 0.42, so the
importer treats SSIM ≥ 0.4 as the same shot. Choosing pictures for 23 steps 20 s apart with the cover at 400 s took
1.2 s and dropped only the cover's frame; with the limit of 10, steps 2, 4, 6, 8, 10, 13, 15, 17, 20 and 22 kept
theirs (12.9–60.8 KiB), written in 0.6 s.

## 6. Local AI on the RX 9070 XT (2026-11-27, tasks recipe-dy1.1, 1.2, 1.4–1.6)

Measured on Ollama 0.40.7 (Vulkan, default environment). After the upgrade to 0.40.18 (recipe-dy1.9) Vulkan again
detected "AMD Radeon RX 9070 XT (RADV GFX1201)"; the iGPU is skipped.

### Models (`ollama show`)

| Model | Params / quant | Capabilities | Notes |
|---|---|---|---|
| `gemma4:12b` | 11.9 B Q4_K_M, ctx 262144 | completion, vision, audio, tools, thinking | MTP draft model; requires ≥ 0.30.9 |
| `mimo-v2.6:9b-q8_0` | 9.0 B Q8_0 | completion, vision, tools, thinking | requires ≥ 0.40.15 (fails on 0.40.7: unknown renderer) |
| `qwen3.8:27b-q4_K_M` | 27.3 B Q4_K_M | completion, vision, tools, thinking | does not fit in VRAM (34 % CPU) |
| `qwen3.5:9b` | pulled 2026-11-27 (6.6 GB) | — | fallback candidate, evaluated in recipe-dy1.11 |

### Performance and memory (num_ctx 16384 unless noted)

| Model | Runner VRAM | Load | Prompt eval | Generation | Full recipe request |
|---|---|---|---|---|---|
| gemma4:12b | 9.0 GiB (9.3 at ctx 32768) | 9.7 s cold, 2.5–2.8 s warm | ~1590 tok/s | 139–145 tok/s (JSON) | 12–17 s |
| mimo-v2.6 (raw workaround) | 9.7 GiB | ~2 s | ~2600 tok/s | ~60 tok/s | ~37 s |
| qwen3.8:27b | 12.5 GiB + 5.9–7.5 GiB RAM | 3.4 s | ~400 tok/s | 8–9 tok/s | ~50 s (400-token cap) |

- Desktop idle VRAM is 2.1–3.4 GiB (drifts); measure runner VRAM via amdgpu fdinfo or sysfs, **not** `ollama ps`
  (shows 1.1–1.4 GB for gemma4).
- `keep_alive` defaults to 5 min; `keep_alive: 0` unloads in 1.5 s. Changing `num_ctx` reloads the model (2.5–3.4 s).
- Temperature 0 is repeatable except for the first run after a (re)load.

### Vision (frames labelled `t=<s>s`, one message per frame)

| Batch (on-screen strings) | gemma4:12b | mimo-v2.6 | qwen3.8:27b |
|---|---|---|---|
| V2 bilingual cards (28) | 28/28 | 28/28 | 28/28 |
| V1 quantities (12) | 12/12 | 11/12 | 12/12 |
| V3 small Japanese text (12), 768 px | 9/12 (one meaning-changing misread) | 10/12 | 12/12 |
| Best cover chosen | 3/3 | 3/3 | 3/3 |
| Distractor (blog page of another recipe) | transcribed, not flagged | flagged, but invented an item | flagged |
| Time per 6-frame batch | 5.5–7.2 s | 12–18 s | 128–164 s |

- **Resolution:** small Japanese text at 768 px 7/11 → 1280 px 11/11 (also when upscaled from 480p). The model input
  size matters, not the source resolution: 480p download is enough.
- **Image tokens per frame (gemma4):** 165 at 768×432, 426 at 1280×720 (Qwen-family models ≈ 2.2×).

### Structured output (schema in `format`, `think: false`, temperature 0; prompts in `importer/prompts/`)

- 37/37 runs parsed and schema-valid, at num_ctx 16384 and 32768 (identical outputs).
- **Timestamps:** with `[mm:ss]` markers most steps came back with concatenated digits (03:08 → 308, still within the
  duration, so a range check misses it). With markers already in seconds (`[188s]`) 100 % of step timestamps matched.
- **No invention:** 6/6 runs returned `null` + warning for quantities absent from the source.
- Failure modes that code must handle: cover timestamp invented when no frames were sent (validate image/cover
  timestamps against the frames actually sent); unit/quantity splitting of Japanese measures (`15cm`, `大さじ`);
  text from non-recipe frames (blog page, adverts) merged into steps.

### Ollama 0.40.18 re-check and fallback comparison (2026-11-28, tasks recipe-dy1.9, recipe-dy1.11)

Same inputs, scripts and settings as above; a GPU gate ensured no request overlapped the whisper.cpp runs (0/53).

| | gemma4:12b on 0.40.7 | gemma4:12b on 0.40.18 | qwen3.5:9b (0.40.18) | mimo-v2.6 (0.40.18) |
|---|---|---|---|---|
| Runner VRAM | 9.0 GiB | 9.0 GiB (49/49 + 5/5 draft layers, Vulkan) | 6.7 GiB | 9.7 GiB |
| Generation (median) | 145 tok/s | 142 tok/s (≈ 1 % slower in paired runs) | 81 tok/s | 59 tok/s |
| Image tokens per frame 768 / 1280 px | 165 / 426 | 165 / 426 | 357 / 901 | ≈ 355 / 940 |
| Vision text A / B / C 768 px | 28/28, 12/12, 9/12 | 28/28, 12/12, 9/12 | 28/28, 12/12, 12/12 | B 12/12 |
| Small JA text at 1280 px (exact) | 11/11 | 10/11 (11/11 fuzzy) | 8/12 and mislabelled frames | — |
| Structured runs schema-valid | 37/37 | 15/15 | 15/15 | — |
| Case b2 (transcript + 6 frames) | 10/10 exact timestamps, cover 370 | same | returned 1 of ~18 ingredients | — |
| No-invention (null quantities) | 6/6 runs | 45/45 null, 41/45 with warning | invented a quantity | 0 invented, but 13 of 18 ingredients |
| Steps with no fitting marker (E2) | frame times put on 17 steps | null on all 18 (correct) | frame times on 21 steps | — |

Verdict: no regression on 0.40.18; no fallback model (ADR 0004). "Quantity not stated" warnings must be generated in
code. Note: at temperature 0 repeated runs are not independent samples (qwen/mimo outputs were byte-identical across
repeats; gemma's 2nd and 3rd runs come from the prompt cache), so each case is effectively one observation. VRAM figures
are from amdgpu fdinfo (MiB ÷ 1024).

### Long videos against the 16k context (2026-11-30, task recipe-cs7.22)

Measured at `4e2d12a` with Ollama 0.40.18 and `gemma4:12b`, using a scratch driver outside the repository. The driver
ran the importer's own functions: metadata, 480p download, captions, audio, 60 frames at 1280 px, Whisper, the real
`synthesize()` and `validate_draft`. Nothing was published. Every GPU run held the shared GPU lock for its whole
duration. VRAM is the total for `card1` (amdgpu sysfs `mem_info_vram_used`), sampled every 0.25 s and including the
desktop (2.8–2.9 GiB). "est" is the code's estimate (ASCII ÷ 3 + 1 per other character); "real" is Ollama's
`prompt_eval_count`. The budget is `NUM_CTX − NUM_PREDICT` = 12,288. Test videos (approved by the owner): L1 carrot
pecan cake (1466 s; the description lists the full recipe), L2 croissants (1796 s), L3 beef Wellington (2323 s,
non-stop narration). All three have English ASR captions, and all transcripts are Whisper (`en`).

**Current code (num_ctx 16384): all three fail.**

| | L1 | L2 | L3 | V1 | V2 |
|---|---:|---:|---:|---:|---:|
| Whisper segments / characters / markers | 411 / 20,945 / 409 | 515 / 26,469 / 514 | 927 / 34,224 / 896 | 198 / 8,749 / 197 | 186 / 3,500 / 186 |
| Transcript lines, est tokens | 8,112 | 10,258 | 14,044 | 3,433 | 3,945 |
| Recipe request before stage 1 (est) | 10,618 | 12,384 | 16,840 | 5,647 | 7,191 |
| Recipe request with observations (est) | 13,115 | 14,702 | 19,315 | 8,862 | 10,307 |
| Recipe request, real tokens | 12,176 | 13,949 | **21,103** | 8,202 | 8,460 |
| Outcome at 16k | fails after stage 1 | fails before stage 1 | fails before stage 1 | ok | ok |
| Whisper time | 24.5 s | 30.9 s | 43.6 s | 13.9 s | 12.4 s |

- The estimate parts: system prompt 1,426 est (1,064 real); descriptions 828 / 442 / 1,115; frame observations
  2,437 / 2,282 / 2,419 est (58–60 recipe frames; the 60-frame cap keeps this independent of the video length).
  Stage 1 is the same for every length: 10 batches of 6 frames, each about 3,000 real tokens (≈ 640 text plus the
  images), 49–52 s in total. L1 loses those 52 s of GPU work, because only the second budget check fails.
- **The estimate is not an upper bound.** L3's recipe request has 21,103 real tokens against an estimate of 19,315
  (+9 %). The other recipe requests measured were 5–21 % below their estimate. Gemma splits numbers into single digits, so a marker such
  as `[1234s] ` costs about 7.8 real tokens: in the probes below, 753 fewer L3 markers saved 5,897 real tokens. The
  estimate counts about 2.6 tokens for such a marker. Prose is the opposite (3.5–4 characters per real token, while the
  estimate assumes 3). Counting each ASCII digit as one token and the rest as before (ASCII ÷ 3 + digits + other
  characters) gave an estimate at or above the real count in all 7 recipe requests measured (real ÷ estimate 0.75–0.96).
- Replies are long. The recipe reply took 2,571 tokens (V1), 3,060 (L1) and 3,418 (L3) out of `NUM_PREDICT` 4096.
  With the current estimate, a digit-heavy prompt that passes the check can leave less than that for the reply.
- Ollama 0.40.18 has no tokenize endpoint (`POST /api/tokenize` returns 404), so the importer cannot count tokens
  exactly before sending a request.

**Compaction within 16k** (real counts from requests with `num_predict` 1 at num_ctx 32768; a small request with
another system prompt ran before each probe, so the prompt cache could not shorten the count):

| Recipe request variant | L1 | L2 | L3 |
|---|---:|---:|---:|
| As today (one line per Whisper segment, all observations) | 12,176 | 13,949 | 21,103 |
| Lines merged into spans < 15 s, all observations | 9,820 (86 lines) | 10,956 (105) | 15,206 (143) |
| Lines merged into spans < 30 s, all observations | 9,512 | 10,533 | 14,686 |
| Spans < 30 s, no observations | 7,473 | 8,647 | 12,569 |
| One marker for the whole transcript, no observations | 7,137 | 8,241 | 12,035 |

- L3 does not fit in 16k without dropping transcript content: even with one marker and no frames, its input is
  12,035 real tokens, and its reply needs about 3,400 more.
- With 15 s spans L1 and L2 would fit in real tokens, but the current estimate rejects them (12,330 and 13,698). L1
  passes the check only with 15 s spans and without the 13 frames that show no ingredient, text, quantity or finished
  dish (11,974 est, 9,487 real). L2 passes only with no frame observations at all (11,375 est, 8,986 real).
- Measured results of those two runs (stage 2 from the cached observations). L1: the same 17 cake quantities as the
  32k run below (eggs with the unit "large" instead of none), plus powdered sugar for the frosting with no quantity. Its 18 steps link to the starts of the
  merged lines. L2: no cover from a frame, and egg wash with no quantities.

**num_ctx 32768 (measurement only, the code keeps 16384):** all three synthesise schema-valid drafts that pass
`validate_draft`.

| | L1 | L2 | L3 | V1 | V2 |
|---|---:|---:|---:|---:|---:|
| Synthesis (stage 1 + recipe + caption check) | 84.4 s | 77.8 s | 97.0 s | 79.9 s (80.8 at 16k) | 81.4 s (81.0 at 16k) |
| Recipe request | 27.0 s | 21.1 s | 34.5 s | 20.7 s (21.0) | 16.2 s (16.1) |
| Caption check, est / real tokens / time | 16,417 / 13,882 / 5.9 s | 19,975 / 16,681 / 7.5 s | 26,530 / 25,541 / 11.7 s | 6,765 / 6,073 / 2.9 s | 8,695 / 6,007 / 4.1 s |
| `card1` peak above the idle desktop | 9.41 GiB | 9.43 GiB | 9.44 GiB | 9.43 GiB (9.03 at 16k) | 9.38 GiB (8.99 at 16k) |

- VRAM: about +0.4 GiB over 16k (+0.39 to +0.43 GiB at the card level in paired V1/V2 runs; ADR 0004 measured
  +0.3 GiB with fdinfo). The peak was 12.2–12.3 GiB in total with the desktop. Whisper peaked at 4.0–4.2 GiB.
- V1 and V2 gave byte-identical recipes at 16k and 32k, with the same token counts and times.
- Each recipe was checked against its source. L1 matches the description in all 17 cake ingredients (quantity and
  unit; neutral oil for the pans has no quantity, as in the description). The spoken frosting has 1 lb cream cheese
  ("a pound of it here, two eight ounce packs"); butter, vanilla bean and salt have no quantity, and the video does
  not say them. L2's transcript states few amounts (120 g milk; the recipe is linked, not listed), and the draft
  adds none, except "1 tbsp heavy cream" and "0.5 egg yolk", both taken from "a half egg shell is a tablespoon".
  L3 has all spoken amounts: 10 oz mushrooms, and 1 cup flour, 2 eggs and 1 cup milk for the crepes. It has two
  misreadings: 4.5 lb tenderloin for "a four, four and a half pound tenderloin" (rule 4 gives 4 with the range in
  notes), and "4 oz butter" from a "four ounce ladle" of crepe batter (Whisper heard "level").
- At 32k the caption check took the whole transcript and the captions uncut (25,541 real tokens for L3).
- Rough wall time for a full import at 32k (download and frames, Whisper, synthesis): L1 ≈ 2.2 min, L2 ≈ 2.3 min,
  L3 ≈ 2.8 min (the three downloads ran in parallel). V1 takes about 1.8 min.

**Decision and final run (2026-12-01).** The owner chose num_ctx 32768 on every request, with the digit-aware
estimate ([ADR 0006](decisions/0006-context-size-for-long-videos.md)). The input budget is 28,672. Evidence over the
budget fails before the first Ollama request (Whisper has already run on the GPU), or right after stage 1, with a
message that names each part's size. All five videos
were re-run through the real code path of this task: the cached Whisper transcripts and captions, the videos
downloaded again for their frames (the same 60 / 57 timestamps), and stage 1 run for real.

- All five synthesised schema-valid drafts that pass `validate_draft`, and every request used num_ctx 32768.
- The stage-1 observations were identical to the earlier runs (297/297).
- The recipes were byte-identical to the measurement runs above: L1–L3 to the 32k runs, and V1/V2 to their 16k
  runs, so V1 and V2 are unchanged.

| | L1 | L2 | L3 | V1 | V2 |
|---|---:|---:|---:|---:|---:|
| Recipe request, est / real tokens | 14,457 / 12,176 | 16,311 / 13,949 | 21,978 / 21,103 | 9,671 / 8,202 | 11,222 / 8,460 |
| Caption check, est / real tokens | 17,452 / 13,882 | 21,228 / 16,681 | 28,661 / 25,431 | 7,234 / 6,073 | 9,139 / 6,007 |
| Synthesis | 84.5 s | 77.8 s | 97.4 s | 80.4 s | 81.4 s |
| `card1` peak above the idle desktop | 9.51 GiB | 9.40 GiB | 9.32 GiB | 9.37 GiB | 9.48 GiB |

- Real tokens are 0.66–0.96 of the estimate in these 10 requests, and 0.73–0.84 in the 14 merged-line probes above.
  `tests/test_synthesis.py` pins all 24 counts (by character class, without the transcripts), plus the old
  estimate's shortfall on L3.
- L3's caption check now reaches the budget, so the last caption lines (about 110 real tokens) were cut. Its one
  contradiction warning (the "four ounce" line at 865 s) is unchanged.
- Capacity: the transcript can use about 22,000–23,000 estimated tokens. That is about 54 minutes at L3's density
  (7.0 per second), and the full 60-minute limit at L1's (6.2 per second). Merging lines when over the budget is
  follow-up recipe-cs7.41 (P3), measured below.
- Every run ended by unloading the model; `synthesize()` waits until `GET /api/ps` no longer lists it. After the last
  run, `/api/ps` was empty and `card1` was back at the desktop's level (3.10 GiB).

**Merging transcript lines over the budget (2026-12-01, recipe-cs7.41).** When the recipe request is over the
budget, before stage 1 or once the frame observations are known, `synthesize()` merges the transcript into lines of
segments that start less than 15 s after the line's first segment, keeps that segment's start as the marker, and checks
the budget again. It still fails with the clear error (now noting the merged lines) if the request does not fit.
`validate_draft` checks step links against the markers actually sent, and the caption check gets the same lines.
Evidence that fits is never merged. Measured on L3 with the scratch driver of the runs above, at `902459a` plus this
change, with the same Ollama, model and GPU lock:

- **Unmerged (real budget 28,672):** L3 fits, so nothing was merged. Whisper produced the same 927 segments, and the
  recipe request was the same as in the final run above: 21,978 est / 21,103 real tokens, 896 markers, 3,418 reply
  tokens. L1, L2, V1 and V2 are 9,671–16,311 est, far below the budget, so they are never merged.
- **Merging forced:** the same transcript and stage-1 observations, with the budget set to 21,977 for this run only,
  one token below the unmerged request. The check before stage 1 (19,224 est) passed unmerged. After stage 1, the
  request was over, so it was merged into 143 lines and passed (18,155 est, 15,206 real tokens, -28 %, as in the
  probe above). The reply took 3,416 tokens, and the recipe request took 33.7 s (34.6 s unmerged). The draft is
  schema-valid and passes `validate_draft`. The caption check ran under the lowered budget too, so more captions were
  cut (21,966 est / 17,469 real).
- **Step links:** both recipes have 29 steps, all linked. 26 step pairs match by text (similarity ≥ 0.5), but one
  of them pairs two different steps, which leaves 25. Of those 25, 20 link to the merged line that contains the
  unmerged link, and 1 to the next line (+6 s). 1 links one line earlier (-19 s): "375 degrees" at 154 s, linked to
  the line starting at 135 s. The other 3 link to another passage that describes the same action, for example the
  mushrooms at 496 s (the line where they go into the pan) instead of 381 s (where they are introduced); the
  differences are +64, +115 and -43 s. The median difference is 9 s, and links are earlier because a merged marker
  is the start of its line. The remaining 3 steps on each side are split or worded differently.
- **Recipe content:** all spoken amounts are the same (4.5 lb tenderloin; 10 oz mushrooms; 1 cup flour, 2 eggs and
  1 cup milk for the crepes). The merged run no longer reads "4 oz regular butter" from the "four ounce level"
  (ladle) line, and it adds a quantity-less butter row to the duxelle. It renames the first section "Main" to "Beef
  Preparation" and spells "prosciutto di Parma" where both sources say "Palma"/"palma". Its caption check reported
  that spelling ("di Palma" against "de palma") as a contradiction, a spelling-only warning that the prompt rules
  out.
- **Capacity:** merged, L3's transcript drops from 16,259 to 12,443 est tokens (7.0 to 5.4 per second of video), so
  at L3's density the transcript fits about 71 minutes instead of 54. A 60-minute video at that density would need
  about 25,000 est tokens, within the 28,672 budget.
- Media and derived caches were deleted afterwards, and `/api/ps` was empty.

**The estimate against Ollama's count, and a backstop (2026-12-01, recipe-cs7.43).** A review of recipe-cs7.22 found
texts that the digit-aware estimate undercounts, and claims about Ollama that did not hold. Measured with `gemma4:12b`
on Ollama 0.40.18 at num_ctx 32768 under the GPU lock, with scratch scripts outside the repository. Each text was sent
alone as the user message of a chat request (`think` false, `num_predict` 1), and "real" is its `prompt_eval_count`.

- The chat template adds 13 tokens: a one-character message counts 14. A marker `[1234s] ` is 7 real tokens ("[",
  four digits, "s", "]"; the space joins the next word), plus 1 for the newline. 400 lines `[1234s] Okay.` cost 10
  tokens each, and so did 400 lines `[1234s] Mm.`. The digit-aware estimate gives them 7.3 and 6.7. The bullets
  ►, 👉, 📷 and 🔪 are one token each.
- `prompt_eval_count` counts the whole prompt, cached part included. The same 9,077-token prompt sent again came from
  the prompt cache in 0.13 s instead of 3.6 s, and still reported 9,077. A `format` schema adds no prompt tokens:
  9,077 with and without the recipe schema.
- Ollama does not cut an over-long prompt silently. A prompt over num_ctx gets HTTP 400: "the prompt is longer than
  the context length currently available to the model; …". A prompt that fits but leaves too little room stops the
  reply when the context is full. 32,495 prompt tokens left room for 271 reply tokens (32,504 and 263 with a JSON
  `format`), with `done_reason` "length", the same reason as the `num_predict` limit. There was no context shift.

| Text (built in `tests/test_synthesis.py`) | Characters | Real | Digit-aware est | Real ÷ est | New est | Real ÷ est |
|---|---:|---:|---:|---:|---:|---:|
| 800 short lines (9.5 characters of text, markers 1200–3597 s) | 14,769 | 9,077 | 7,057 | 1.29 | 10,166 | 0.89 |
| 300 lines of filler speech | 22,458 | 9,871 | 8,192 | 1.20 | 11,425 | 0.86 |
| Description of 80 links with bullets | 6,294 | 3,070 | 2,424 | 1.27 | 3,381 | 0.91 |
| 300 block boundary lines (`<<<NAME hex>>>`) | 10,349 | 6,164 | 5,488 | 1.12 | 7,938 | 0.78 |
| 60 Japanese recipe lines | 2,518 | 1,895 | 2,259 | 0.84 | 2,462 | 0.77 |
| 60 Portuguese recipe lines | 5,466 | 1,969 | 2,099 | 0.94 | 2,406 | 0.82 |

- **New estimate:** ASCII letters and spaces ÷ 3; every other character one token (digits, punctuation, newlines,
  non-ASCII); one more for each letter right after a digit. Counting punctuation and newlines alone still left
  `[1234s] Mm.` lines at 9.3 against 10 real, because the marker's "s" is a token of its own. The new estimate is
  never below the digit-aware one, so the 24 requests pinned above stay below it. The tests pin the six texts above.
- **Backstop:** after each request, `_Ollama.chat` fails with a clear error when `prompt_eval_count` is over the
  budget, and reports a reply that stopped because the context was full (`done_reason` "length" with fewer than
  `NUM_PREDICT` reply tokens).
- Corrections to the earlier claims: real counts of the 10 final-run requests were 0.66–0.96 of the estimate (ADR
  0006 said 0.75–0.96). Whisper has already run on the GPU when the first budget check happens.
- **L3 through the real code path at this change.** A scratch driver ran the download, Whisper (the same 927
  segments), 60 frames, stage 1, `synthesize()` and `validate_draft`, and published nothing. The recipe request was
  27,277 est (21,978 digit-aware) for 21,103 real tokens (0.77), within the budget without merging. The reply took
  3,418 tokens, and the spoken amounts were the same as before (4.5 lb tenderloin, 10 oz mushrooms, 1 cup flour,
  2 eggs, 1 cup milk, and the "4 oz regular butter" misreading). It had 29 steps, all linked, and the draft passes
  `validate_draft`. The parts: transcript 20,319 est (16,259 digit-aware; 4,699 punctuation marks and newlines),
  description 1,717, recipe system prompt 1,676, frame observations 3,080. Synthesis took 94 s.
- **The cost is capacity.** The caption check fills the budget by the estimate, so for L3 it carried about 637 of
  1,138 caption lines, cut after about 1,300 s of 2,313 s (22,225 real tokens, against 25,431 with nearly all
  captions before). It did not report its earlier warning this time (the "four ounce" line at 866 s), although that
  line was still sent. At L3's density the transcript has room for about 41 minutes unmerged (8.7 est per second)
  and 59 minutes merged (6.1 per second), with L3's 1,717-token description; before, it was 54 and 71 minutes. Exact
  counting with a probe request and the prompt cache is follow-up recipe-cs7.48.
- Media and derived data were deleted afterwards, and `/api/ps` was empty.

### Exact prompt budget probe on L3 (2026-12-01, recipe-cs7.48)

Compared the normal import and a probe variant for L3 (`48w9kcBfrVA`) on Ollama 0.40.18 with Gemma 4 12B,
`num_ctx=32768`, and `keep_alive=10m`. Both followed the real pipeline through `validate_draft`, with 927 Whisper
segments, 60 frames in ten batches, and shared source inputs. The scratch driver added a preflight probe before
frame analysis, then sent each final probe immediately before its full request. The final probes changed only
`num_predict` from 4,096 to 1. No application code was changed.

| Request | Estimated tokens | Ollama prompt tokens | Prompt eval (s) | Wall (s) | Reply tokens |
|---|---:|---:|---:|---:|---:|
| Baseline recipe | 27,373 | 21,170 | 9.039 | 37.599 | 3,905 |
| Baseline caption check (637 lines) | 28,662 | 22,228 | 9.504 | 9.757 | 7 |
| Preflight recipe probe (before frames) | 24,207 | 19,089 | 8.263 | 10.200 | 1 |
| Final recipe probe (after frames) | 27,373 | 21,170 | 9.042 | 9.147 | 1 |
| Recipe after probe | 27,373 | 21,170 | 0.074 | 29.308 | 4,004 |
| Full caption probe (1,138 lines) | 33,553 | 25,622 | 11.300 | 11.511 | 1 |
| Full caption check after probe | 33,553 | 25,622 | 0.073 | 0.586 | 40 |

- Each final probe returned the same count as the real request. Prompt evaluation for the adjacent real calls
  fell to about 74 ms; the pair paid for roughly one evaluation. The early probe did not save observable
  prompt-evaluation time after the ten frame batches: the final probe still took as long to evaluate as the
  baseline recipe. The prompt also changed because it gained observations, so this does not isolate cache eviction.
- The full caption check fit with 3,050 input tokens to spare, even though its estimate was 4,881 over budget.
  The baseline estimate kept 637 lines; the estimate would have kept 633 with the probe run's draft. Both drafts
  passed validation. Description, ingredients, steps, tags and warnings differed across the runs, so matching
  prompt counts and cache timing do not establish output equivalence.
- Summed chat wall time was 98.51 s baseline and 110.01 s with all probes, including the 10.20 s cold preflight.
  The proposed estimate-first policy would skip the two recipe probes on this input. Model load took about 1.9 s
  on the first chat of each run, and subsequent requests reused the resident model. Sampled card VRAM peaked at
  12.66 and 12.67 GiB respectively; `/api/ps` was empty after each run, although the card's VRAM counter had not
  returned to its pre-run reading at that point. Media and derived data were deleted and nothing was published.

[ADR 0007](decisions/0007-exact-prompt-budget-probes.md) records the accepted estimate-first design.

#### Implementation check on L3 (2026-12-01, recipe-cs7.48)

The importer ran L3 under the shared GPU lock with 927 Whisper segments, 60 frames in ten batches, and 1,138
caption lines. The recipe estimate of 27,373 fit without a probe or merging; Ollama counted 21,170 prompt tokens.
The full caption check estimated 33,511 tokens and triggered one probe. The probe and the immediately following
check each counted 25,592 prompt tokens and included all 1,138 lines. Prompt evaluation took 11.086 s for the
probe and 0.071 s for the check.

The draft passed `validate_draft` with 26 ingredients, 35 steps, and 26 warnings. The run took 166.90 s through
validation and cleanup. Nothing was published, the work directory was empty, and `/api/ps` confirmed the model
was unloaded. A separate deliberately overlong two-message probe returned Ollama's explicit context-length
HTTP 400; the model list was again empty afterward.

## 7. Transcription: YouTube captions vs whisper.cpp (2026-11-27, task recipe-dy1.7)

whisper.cpp v1.9.6 built with Vulkan in the session scratch directory for evaluation only (deleted afterwards).
Models: `ggml-large-v3-turbo-q8_0` (874 MB), `ggml-small-q8_0` (264 MB), Silero VAD v6.2.0 (0.9 MB).

| Measure | Result |
|---|---|
| turbo + VAD, 9.4–9.9 min videos (GPU) | 12.0–16.7 s wall (34–50× realtime), +1.1–1.3 GiB VRAM, ~250 MiB RSS |
| CPU-only (24 threads) | 85 s for 9.4 min (6.6× realtime) |
| `small-q8_0` | not faster than turbo; less accurate |
| English vs `en-orig` captions | 3.4–3.9 % words differ; quantities vs creator's written recipe: Whisper 18/18, captions 17/18 |
| Japanese vs `ja-orig` captions | ingredient names: Whisper 11/11, captions 8/11; Whisper misheard one amount (小さじ2分の1 → 1分の1) |
| Music-only video | without VAD: 34 invented lines; with `--vad`: 0 segments |
| Segment start vs caption word times (turbo + VAD) | EN median −0.09 s (90 % within 0.5 s); JA median −0.5 s (69 % within 1 s) |
| Language detection | en 0.99, ja 0.999, music-only 0.57 |

Command used: `whisper-cli -m ggml-large-v3-turbo-q8_0.bin -f audio16k.wav -l auto -t 8 --vad -vm ggml-silero-v6.2.0.bin -ojf -of OUT`
(audio: `ffmpeg -i in -vn -ac 1 -ar 16000 -c:a pcm_s16le audio16k.wav`).

Pitfalls to handle in code:

- With `--vad`, only segment offsets are mapped back to the real timeline; token offsets and DTW times are off by
  10–72 s. Use `transcription[].offsets` per segment.
- `-l auto` locks to the language of the first 30 s (a Korean passage in an English video came out garbled); prefer
  `-l <info.json language>`. Detect separately on the first and centered 30-second WAV windows. Override metadata
  only if both windows agree on a different language with probability ≥ 0.6, and report any language disagreement
  to the caller. Without metadata, use the highest-confidence qualifying detection (first window on ties).
  Return no speech when neither window reaches 0.6 or full-audio VAD reports zero speech segments.
- whisper-cli JSON may contain literal control characters and incomplete UTF-8 in segment text. Decode with
  replacement and allow unescaped control characters so a malformed text fragment does not lose the transcript.
- `-dtw` is silently disabled unless flash attention is off (`-nfa`).

Conclusion: no test video had manual subtitles; ASR captions are usable but Whisper is at least as accurate, fast and
cheap, so the plan is manual subtitles when they exist, otherwise Whisper with VAD, with `-orig` captions as a
cross-check. Engine: whisper.cpp (Ollama audio rejected, see below and ADR 0005). Production install path without duplicates:
the mirror's `whisper-cpp` 1.9.5 + `ggml-vulkan` 0.26.0 system packages.

### Ollama audio input as an alternative (2026-11-28, task recipe-dy1.10)

`gemma4:12b` via Ollama 0.40.18 `/v1/audio/transcriptions` (`response_format=verbose_json`, language hint), same WAVs:

| Check | gemma4:12b (Ollama) | whisper.cpp turbo + VAD |
|---|---|---|
| V1 English, 34 quantity/heat mentions | 34/34 | 34/34 |
| V1 word disagreement vs captions (first 375 s) | 5.2 % | 6.4 % |
| V2 Japanese full file | HTTP 500 "token repeat limit" in 2/2 runs, all chunks discarded; works only if split client-side | OK |
| V2 errors | plausible substitutions: 2合目盛り → 250ml, お醤油 → 干し椎茸 (invented), invented sentence | 小さじ2分の1 → 1分の1 |
| V3 music only | refusal/meta text in all 4 chunks | 0 segments |
| Timestamps | one per internal chunk (21–30 s); SRT rejected, word granularity ignored | per segment, ~0.1–0.5 s EN |
| Speed (warm) / VRAM | 22× realtime / 8.4 GiB runner (always n_ctx 4096 → reload when switching to extraction) | 34–50× / +1.1–1.3 GiB |

Verdict: rejected (ADR 0005); whisper.cpp stays.

### System package check (2026-11-28)

`/usr/bin/whisper-cli` (whisper-cpp 1.9.5, ggml 0.26.0) loads `/usr/lib/ggml/libggml-vulkan.so` and runs on Vulkan
device 0 (RX 9070 XT). V1 (563.6 s audio), turbo-q8_0 + VAD, `-l en`: 12.6 s wall (≈ 45× realtime), 198 segments.
Mesa prints "radv is not a conformant Vulkan implementation" for this GPU; harmless. The models are not part of the
package and must be downloaded and checksum-verified by the importer (task recipe-cs7.12).

### Two-window language check (2026-11-30, task recipe-cs7.18)

System whisper-cli 1.9.5, turbo-q8_0 and Silero VAD. Wall time includes both detection runs and transcription,
excluding download and WAV extraction.

| Video | Metadata → selected | First window | Middle window | Segments | Wall |
|---|---|---|---|---:|---:|
| V1 | `en-US` → `en` | `en` 0.994188 | `en` 0.999655 | 198 | 14.33 s |
| V2 | `ja` → `ja` | `ja` 0.998450 | `ja` 0.998317 | 186 | 12.81 s |

Neither run returned a language disagreement. Detection took 0.38–0.39 s per window.

### Caption cross-check (2026-11-30, task recipe-cs7.28)

Measured with a scratch driver that runs the importer's own functions up to `validate_draft` (no publish), using
`gemma4:12b` at temperature 0. The same evidence without captions reproduced the recipe-2ns.11 results exactly.

- **Captions as evidence in the recipe request** (their own block, no time markers): 8 variants, varying one caption
  per line or running text, placement before or after the transcript, and five prompt wordings (one said "never copy
  anything from them"). Every variant changed V1:
  - extra rows with no quantity ("water", "chicken stock");
  - "boneless skinless chicken thighs", copied from an error in the captions (the creator's recipe says skin-on;
    Whisper heard "bonnet skin on");
  - changed units and sections.

  One variant also broke V2's sections.
- **Adopted: a separate check after the recipe request** (`importer/prompts/caption-check.txt`). It receives the draft's
  ingredients, the transcript, and the captions as running text, and returns contradictions as
  {ingredient, transcript, captions}. Code keeps only those that name a draft ingredient, really differ, and quote
  both sources: each quote non-empty, at most 120 characters, and found as whole words and numbers in the text that
  was sent (recipe-cs7.36; before, a review reproduced a fabricated "9 kg of soy sauce", an empty quote and a
  4,081-character quote as published warnings). Both tests use one normalisation (recipe-cs7.39): case, punctuation
  and character width are ignored; numbers keep the separators between their digits, one form per kind ("1,5" equals
  "1.5", "2-3" equals "2〜3", but "1/2" never matches "12" or "1.2"); each Chinese or Japanese character, each number
  and each run of other letters is a token, so spacing is ignored next to Chinese or Japanese characters and between
  a number and a word ("500g" equals "500 g"), and matters only where it splits a number or a run of letters
  ("skin on" differs from "skinon"). Before, digits joined across separators and segment joins, so a quote "12 cup"
  counted as found in "1/2 cup", and Japanese pairs that differed only in spacing were warned. Since recipe-cs7.44,
  numbers compare by value, read with the amount parser of `validate_draft`: "1½" equals "1 1/2" and "1.5" (NFKC
  alone had made "1½" the token "11/2"), spaced fractions, ranges and decimal marks equal unspaced ones ("1 / 2",
  "2 - 3", "1 , 5"), ".5" is 0.5, and "-18" differs from "18". An unsure number such as "1,500" or "1.500"
  grounds a quote only as written, but in quote comparisons either reading counts: "1,500" agrees with "1.5" and
  "1500", and differs from "1,000". Quotes that differ only in spelling (accents, or one vowel for another in a word)
  are dropped too, as the prompt asks: the L3 merge run in §6 published "di Palma" against "de palma". That warning
  did not occur at the normal budget: the unmerged L3 runs reported only the "four ounce" line (recipe-cs7.22 final
  run and recipe-cs7.41) or nothing (recipe-cs7.43, captions cut after about 1,300 s). A failed check request only
  loses the check. The recipe request itself is unchanged.
  - V1: the recipe is identical, with one new warning for the real discrepancy (transcript "one pound of bonnet skin
    on chicken thighs", captions "1 lb of boneless skinless chicken thighs"). The prototype reported the same in 4/4
    runs (temperature 0, and 0.5 with seeds 1–3). With the captions altered to "2 teaspoons of gochujang" and "three
    tablespoons of ketchup", it reported both, 4/4. Re-run after recipe-cs7.36 (same settings): the same single
    contradiction, both quotes found in the sent text, so the warning stays; the recipe equals the run without
    captions. Check request 6,765 estimated tokens, captions uncut; synthesis 79.7 s (76.6 s without captions).
  - V2: the recipe and warnings are identical, with no contradictions. The `ja-orig` captions spell some names
    differently (締めじ for しめじ), which counts as agreement.
  - Cost per import (V1 / V2): the check request is 6,758 / 8,692 estimated tokens against the 12,288 budget (6,075 /
    6,036 real prompt tokens) and takes 2.9 / 4.0 s. The captions (6,501 / 3,949 characters) fit uncut. The recipe
    request stays at 8,736 / 10,181 estimated tokens.
- **Same language, speech in both** (recipe-cs7.36): the captions cross-check Whisper only when Whisper chose their
  language (same primary subtag); otherwise they are left out without a warning. When Whisper hears no speech but the
  captions have lines, Whisper's result stands (ADR 0005) and a warning says so. V3's captions are `[Music]` only (§5),
  which the json3 parser drops as a non-speech cue, so V3 would get no such warning (not re-measured).
- **Whisper fallback** (corrected in recipe-cs7.36): the recipe-cs7.28 measurement ran whisper-cli against an empty
  model directory without the model download step, so whisper-cli exited 3. That exercised the generic failure path
  ("Whisper failed (exit N)"), not unavailability: through the CLI the models are downloaded first, and since
  recipe-cs7.36 such a failure fails the import. Only a missing `whisper-cli` or models that cannot be obtained or
  verified make the captions the transcript. Measured on V1 with the importer's own transcript selection: with the
  model directory impossible to create, and with `whisper-cli` hidden from `PATH` (models present and verified), the
  import continued with the 177 `en-orig` segments as the transcript (provenance `asr-captions`) and the warning
  "Whisper was unavailable, so YouTube's automatic captions are the transcript: <cause>", which the CLI also prints
  to stderr.

## Phase 1 end-to-end (recipe-cs7.11)

2026-11-30. Canonical run at `5278a6b` (after the recipe-cs7.32 cleanup fix); first attempt at
`d894a92`. Test environment: RX 9070 XT, Ollama 0.40.18 with `gemma4:12b`, and throwaway rootless
Podman Mealie v3.31.0, using its non-admin importer account with `canOrganize`. Before each V1 run
the previous V1 recipe was identified by its canonical URL and `extras.youtubeId` in the recipe
detail response, then deleted via `DELETE /api/recipes/<slug>` (HTTP 200; in the canonical run a
follow-up `GET` returned 404). The recipe list was empty before each V1 run.

```bash
RECIPE_ENV_FILE=<test-importer.env> uv run recipe import https://youtu.be/-Hay0V7JaqE
```

Default work root (`~/.cache/recipe`), without `--keep-artifacts`. A wrapper measured monotonic wall
time and sampled amdgpu `mem_info_vram_used` and `du -sk` of the work root once per second. The VRAM
baseline was recorded immediately before launch with no model in `GET /api/ps`. VRAM is total card
usage, including the desktop (ADR 0004). The canonical runs used a copy of the same wrapper with
two additions. It follows the children of every `uv` thread, so it captures the CLI process's own
`VmHWM`, and it records which work-directory entries exist in each sample.

**Result:** Phase 1's exit criterion is met. V1 published; the CLI exited 0, printed the recipe
URL and wrote nothing to stderr. The recipe was independently read back (below). Afterwards the
work root was empty (no video, audio or frames), `GET /api/ps` returned `{"models":[]}`, and both
cached Whisper model files kept their inode, size and mtime. V2 was run the same way as extra
evidence and also met these checks (see V2 below).

| Measurement | V1 | V2 |
|---|---:|---:|
| Exit code; work root after exit | 0; empty | 0; empty |
| Total wall time through CLI exit | 103.39 s | 107.00 s |
| RX 9070 XT (`card1`) idle → peak → post-exit | 3.226 → 12.262 → 3.223 GiB (+9.037 GiB, at 87 s) | 3.237 → 12.247 → 3.209 GiB (+9.009 GiB, at 38 s) |
| `card1` peak during Whisper | 4.412 GiB | 4.446 GiB |
| Other amdgpu device (`card0`) | 16.0 MiB throughout | 16.0 MiB throughout |
| Work-root disk peak (allocated space) | 64,160 KiB (62.66 MiB) | 53,012 KiB (51.77 MiB) |
| CLI process `VmHWM` (last sample before exit) | 160,284 KiB (156.53 MiB) | 56,116 KiB (54.80 MiB) |
| Peak RSS reported by `wait4` for `uv run` | 295,216 KiB (288.30 MiB) | 279,756 KiB (273.20 MiB) |

`wait4` includes child accounting. The last `VmHWM` sample was 0.35 s (V1) and 0.95 s (V2)
before exit. The CLI emits no stage timings. Approximate milestones (V1 / V2), taken from when an
entry first appeared in the one-second samples:
- yt-dlp metadata: 4 / 4 s.
- Merged MP4: 12 / 17 s.
- `audio.wav` and `whisper-cli`: 13 / 18 s; `whisper-cli` was last seen at 26 / 28 s.
- `frames/` (57 / 60 frames): 27 / 31 s.
- `recipe.json`: 103 / 106 s.

Synthesis therefore took about 76 s (V1) and 75 s (V2). VRAM was back at idle in the last sample
before exit, so the model was unloaded before the CLI ended.

First attempt (`d894a92`, before recipe-cs7.32): V1 published and verified in 104.39 s.
- `card1` VRAM: 3.358 → 12.380 GiB (+9.023 GiB).
- Disk peak: 64,160 KiB. `wait4` RSS: 296,072 KiB.
- Exit 1, because Btrfs cleanup failed (see below).

### Independent Mealie read-back (V1)

The canonical run's recipe matched the first attempt's in every field below. The values are from
the canonical run.

- `GET /api/users/self`: `admin=false`, `canOrganize=true`. `GET /api/recipes/<slug>`: **One-Pot
  Gochujang Tomato Chicken Rice**, slug `one-pot-gochujang-tomato-chicken-rice` (no rename suffix).
  `public`, `showNutrition`, `landscapeView`, `disableComments` and `locked` were false; `showAssets`
  was true. `orgURL` was `https://www.youtube.com/watch?v=-Hay0V7JaqE`; `extras.youtubeId` was
  `-Hay0V7JaqE` and `extras.importer` was `recipe-importer`.
- **19 ingredients** (17 with quantities), with amounts and units cross-checked against the
  [creator's recipe](https://aaronandclaire.com/gochujang-tomato-chicken-pot-rice/). API section order
  and amounts:
  - Rice: 2 cups short-grained rice.
  - Seasoned water: 1 tbsp chicken bouillon powder, ½ tbsp soy sauce, 1½ cups water.
  - Chicken: 1 lb boneless skin-on chicken thighs, 2 tbsp gochujang, ½ tbsp soy sauce, ½ tbsp oyster
    sauce, 1 tbsp mirin, 1 tsp sugar, 1 tbsp olive oil, black pepper (no quantity or unit).
  - Vegetables: 2 tomatoes, 6 cloves garlic, ¼ onion, 5 green onions. Cooking Oil: 2 tbsp oil.
    Vegetables resumes with 2 tbsp ketchup. Finishing: butter (no quantity or unit).
- **14/14 steps** had a Markdown link to V1 with a clock label matching the jump parameter,
  within the 564 s video duration (yt-dlp metadata), in non-decreasing order. Jump times, in
  seconds: 68, 93, 110, 152, 187, 204, 226, 228, 246, 266, 306, 316, 328, 350.
- Tags: `chicken`, `tomato`, `one-pot`, `gochujang`, `rice`. The **Source** note named Aaron and
  Claire, the canonical video URL and `whisper.cpp transcript (en)`. **Import warnings**:
  “Quantity not stated for black pepper”; “Quantity not stated for butter”; “Ignored on-screen content
  that is not part of this recipe (adverts, other recipes, promotions) at 02:30, 04:50.”
- Cover was set. `GET /api/media/recipes/<id>/images/original.webp` returned HTTP 200 and a
  26,556-byte `image/webp` with a RIFF/WebP header, the same size in both runs. The cover timestamp
  (400 s) comes from the first attempt's retained `recipe.json`; the canonical run removed its own
  `recipe.json`, as designed.

### First attempt: cleanup failure and reproduction

Immediately after exit, `GET /api/ps` returned `{"models":[]}`. The default work root still held one
import directory (46.34 MiB allocated), including the video and 57 JPEG frames. No WAV remained.
The CLI reported “Directory not empty” after publishing, from `importer/workdir.py:_clean`.

On the default Btrfs filesystem, a minimal normal `work_dir()` block that created a nested file
and `recipe.json` failed cleanup 3/3 times (Linux 7.2.15, Python 3.14.8); on tmpfs the same block
passed 3/3. In a separate Btrfs probe, the first `os.listdir(work_fd)` on the descriptor opened
at directory creation returned zero entries; a fresh descriptor opened relative to it and a
path-based listing each saw all three entries. Explicit managed removal via `remove_work_dir()`,
after the import exited, removed the V1 artifacts and left the default work root empty. The
published recipe was left in the throwaway Mealie. The optional V2 run was deferred until the
cleanup bug is fixed. `uv run pytest`: 557 passed.

**Cause and fix (recipe-cs7.32).** POSIX leaves it unspecified whether a directory stream returns
entries added after it was opened, and on this Btrfs it does not. In probes (Linux 7.2.15, Python
3.14.8), a directory descriptor listed only the entries that existed when it was opened or last
`lseek`ed to 0. CPython rewinds the descriptor after `os.listdir(fd)`, which is why a second listing
saw the entries, and an entry added after that rewind was missed again. tmpfs lists new entries
immediately, so the `/tmp`-based unit tests passed. `_clean` listed the descriptor that `work_dir()`
opened on the still-empty directory, so on Btrfs every import directory looked empty, even one
holding only the marker (created through that descriptor), and the final `rmdir` failed with
ENOTEMPTY. Fix: `_clean` now lists a new descriptor opened as `"."` relative to the work
directory's descriptor, with the same `O_DIRECTORY|O_NOFOLLOW` flags, so its stream starts after
every entry exists. Deletion stays descriptor-relative, links are never followed, and the marker
lock is held throughout. Regression tests: every `root`-based test in `tests/test_workdir.py` also
runs on a temporary root under the repository's git-ignored `.pytest_cache/`, on the repository's
own filesystem; a deterministic test simulates open-time directory streams on any filesystem. On
the old code, 7 repository-filesystem cases failed on Btrfs and the 4 deterministic cases failed on
both filesystems. Verified on Btrfs under `~/.cache/recipe` with CLI-style
`work_dir(config.work_root, video_id)` blocks (video, audio, 57 frames, outward symlinks):
- Success removed the directory, 3/3.
- A failure kept only the marker, `recipe.json` and `cover.png`; a failure without `recipe.json`
  removed everything.
- `keep_artifacts` kept all 65 entries, and `remove_work_dir()` then removed them.
- The symlink targets outside the work root were untouched, and the work root was left empty.

`uv run pytest`: 603 passed.

### V2 (extra evidence)

Run right after V1, with the same wrapper and the same command for `https://youtu.be/IrYmAtIYV-0`;
the V1 recipe stayed in Mealie. Measurements are in the table above. Read-back as for V1:
- **Mushroom Takikomi Gohan (Japanese Mixed Rice with Mushrooms)**, slug
  `mushroom-takikomi-gohan-japanese-mixed-rice-with-mushrooms`.
- The same private settings as V1. `orgURL` was canonical, `extras.youtubeId` was `IrYmAtIYV-0`,
  and `extras.importer` was `recipe-importer`.
- 4 servings (the description says 4〜5人分). Tags: `easy-recipe`, `mushroom`, `takikomi-gohan`.
- The Source note named the channel, the canonical URL and `whisper.cpp transcript (ja)`.
- **8/8 steps** had a matching link within the 595 s video, in non-decreasing order: 127, 144, 178,
  240, 354, 376, 402 and 437 s.
- The cover was a 27,882-byte `image/webp` with a RIFF/WebP header.
- **12 ingredients** (11 with quantities), compared with the description's ingredient list:
  - These match: 2 cups rice (the creator's English for 2合; one 合 is a 180 ml rice-cooker cup),
    150 g chicken thigh, 100 g shimeji, 70 g maitake, 10 g ginger, and in the Sauce section 2 tbsp
    miso and ½ tsp sugar.
  - 30 g carrot matches, but carries the note "optional", which the description does not say.
  - Oil has no quantity and its own warning; the description gives none either.
- Import warnings: the range warning below, "Quantity not stated for Oil", and ignored on-screen
  content at 05:50, 09:30, 09:40 and 09:50.

**Defect:** the description gives paired amounts for soy sauce (`小さじ1｜小さじ2`), mirin
(`小さじ1｜大さじ1`) and sake (`小さじ1｜大さじ1`). The first value of each pair is the step-2
marinade (1 tsp each, which step 2 states) and the second the step-5 sauce. The model read each
pair as a range and stored only the lower bound: the Sauce section has 1 tsp each of soy sauce,
mirin and sake, and a warning says "The draft uses the lower bound". As stored, the sauce gets
1 tsp each instead of 2 tsp soy sauce, 1 tbsp mirin and 1 tbsp sake. The marinade has no
ingredient rows, though the step text keeps its amounts. V1 has no such notation and its quantities are correct, so this does not
block recipe-cs7.11. It is filed as recipe-2ns.11.

#### Fix: paired per-use amounts (recipe-2ns.11)

2026-11-30, on `8a3598a` plus the prompt change, with the same Ollama and `gemma4:12b`. A scratch driver ran the
importer's own functions (metadata, download, Whisper, frames, `synthesize()`, `validate_draft`) and printed the
recipe without publishing.

- **Representation:** one row per amount, each in the section of its use. Every row keeps one stated amount as
  `quantity` and `unit`, so Mealie scaling stays right. One row with both uses in its note would keep the second
  amount only as text, and a total would need arithmetic across units (1 tsp + 1 tbsp). The contract and
  `section_titles` already support this, so no code change was needed. A test pins that `小さじ1｜小さじ2` glued into
  the unit is left as stated, never read as a range.
  Rule 4 was later narrowed to per-use pairs only; see recipe-2ns.13 below.
- **Prompt** (`importer/prompts/recipe-system.txt`):
  - Rule 4: amounts separated by `｜`/`|` are not a range. Each gets its own row, with the section of its use (a step
    that states the amount shows which use it is). The rows of the first use come before those of the second.
    The model must never merge, drop or add up the amounts, and must warn when a use is unclear.
  - Rule 12: a range of servings gives the lower bound. Without it, the rule-4 change flipped V2's `4〜5人分` to
    null or 5.
  - The examples are neutral, not V2's own lines.
- **V2, full pipeline** (108.3 s, synthesis 76.6 s):
  - Marinade: 150 g chicken thigh and 1 tsp each of sake, mirin and soy sauce.
  - Sauce: 2 tbsp miso, 2 tsp soy sauce, 1 tbsp mirin, 1 tbsp sake and ½ tsp sugar.
  - Each section is contiguous; there are 4 servings and no range warning. The other quantities are unchanged.
  - 11 steps instead of 8, all linked and in order.
- **Robustness, V2 stage 2 only** (same cached evidence):
  - Temperature 0 is greedy, so a different seed alone changes nothing. ASCII `|` at temperature 0 and temperature
    0.5 with seeds 1–3 all split correctly (4/4), with contiguous sections and 4 servings.
  - A genuine range added to another line (`生姜 10〜15g`) stayed a range (10 g, range in notes), and the pairs still
    split.
  - Limitation: with one pair replaced by a range that contradicts step 2 (`醤油 小さじ1〜2`), the model also collapsed
    the remaining mirin and sake pairs into one row each at the lower bound, with a lower-bound warning.
  - An earlier wording that only asked for the rows to be grouped interleaved Marinade and Sauce rows in 3 of 5 runs.
- **V1, full pipeline**, compared with the old prompt on the same cached evidence (which reproduced the canonical V1
  above exactly):
  - All 19 names, quantities and units, and all warnings, are identical.
  - Section labels changed: Chicken became Marinade (the transcript says "let's marinate the chicken" at 110 s), and
    Cooking Oil became Cooking. Ketchup moved from the resumed Vegetables run to Cooking; it is added while cooking,
    at 233 s. Every section is now one contiguous run.
  - Also changed: 19 steps instead of 14 (all linked and in order), and the tags are `gochujang` and `chicken rice`
    instead of five.

`uv run pytest`: 606 passed.

**Narrowed (2026-11-30, recipe-2ns.13).** Measured on `c11eded` with the previous prompt and the rule-4 change
committed as `14dfe73` (merged as `75ff102`). `uv run pytest`: 642 passed at `14dfe73`.
The review found that this rule 4 also split pairs that are the same quantity in two
units: "All-purpose flour 190 g | 1 1/2 cups" gave two rows (190 g and 1.5 cup). A Portuguese
"1 xícara de óleo | 240 ml" lost the cup amount. Rule 4 now handles two amounts separated by `｜`/`|` in two ways:
- The same quantity in two units, where one converts into the other ("100 g | 3/4 cup", "1/2 xícara | 100 g"), or
  one column per number of servings, gives one row: the first amount, with the other in notes.
- Otherwise the recipe-2ns.11 per-use rule applies, almost word for word.

Two wordings that only split "when the steps use the amounts separately" kept V2's split but put 1 tsp in the Sauce
rows. The same equivalence-first wording without two of recipe-2ns.11's per-use clauses did that in 1 of 3 sampled
runs. Measured with `gemma4:12b` at production settings (temperature 0, seed 42, context 16384, output limit 4096),
except where sampling is noted:
- **Reviewer's probe** (synthetic evidence through `synthesize()`, with two cases added):
  - English metric|imperial: one row each, the second amount in notes ("1 1/2 cups"). The previous prompt gave two
    rows per ingredient.
  - Portuguese xícara|ml/g: one cup row each, with "240 ml", "400 g" and "300 g" in notes.
  - Serving columns `2人分｜4人分`: the first column, with the 4-serving amount in notes.
  - "2 tbsp butter | 2 tbsp olive oil": unchanged.
  - An English per-use pair (marinade and glaze): still split.
  - "2-3 cloves" and "1 to 2 tsp": still ranges. "Flour 120 g | 1 cup" is one row (the previous prompt gave two).
  - With temperature 0.5 and seeds 1–3, the English and Portuguese cases gave one row each in 6/6 runs.
- **V2:** on the cached evidence from the real video above, the description has `醤油 小さじ1｜小さじ2`,
  `みりん 小さじ1｜大さじ1` and `酒 小さじ1｜大さじ1`; step 2 states 1 tsp of each for the marinade, and the second
  amount goes in the step-5 sauce. The split is unchanged at temperature 0 and in all three sampled runs
  (temperature 0.5, seeds 1–3). With ginger changed to `生姜 10〜15g`, it stays a range and the pairs still split.
  In the full pipeline the ingredients are identical to the same-evidence run with the previous prompt.
- **V1:** at temperature 0, quantities, names, sections and warnings matched. Only two units read "cup" instead
  of "cups" in the cached-evidence comparison; the full-pipeline result matched. The previous prompt also
  produced the singular at one sampled seed, and the publisher matches both forms. At temperature 0.5 (seeds
  1–3, same cached evidence), sections differed in 2/3 runs with the new rule: seed 1 renamed Marinade to Chicken
  on eight rows, and seed 3 left eight rows without sections. No sampled run with the previous prompt changed
  sections (0/3). Three runs per prompt are too few to establish a regression.

<details>
<summary>Synthetic synthesis probe inputs (recipe-2ns.13)</summary>

For each case, call `synthesize()` with the title, description, transcript and `frames=[]`. The transcript uses
`manual-subtitles` provenance, the indicated language, and segments ending eight seconds after each marker.
Compare the two prompt versions with the settings above. The English metric/imperial and Portuguese probes were
also run at temperature 0.5 with seeds 1–3. The title and transcript labels below are field boundaries, not part
of the input text. The original descriptions end with a newline except for Fluffy Pancakes.

```text
Title: Fluffy Pancakes | Easy Breakfast Recipe
Description:
Fluffy pancakes in 15 minutes!

INGREDIENTS (makes 8 pancakes)
- All-purpose flour 190 g | 1 1/2 cups
- Milk 300 ml | 1 1/4 cups
- Sugar 25 g | 2 tbsp
- Baking powder 2 tsp
- 1 egg
- Melted butter 30 g | 2 tbsp

Follow me on Instagram | TikTok
Transcript (en):
[0s] Today we're making fluffy pancakes.
[10s] In a bowl add the flour, the sugar and the baking powder and whisk.
[25s] Add the milk, the egg and the melted butter and mix until just combined.
[40s] Cook on a medium pan for about 2 minutes per side.

Title: Bolo de cenoura fofinho | Receita fácil
Description:
Ingredientes:
- 3 cenouras médias
- 3 ovos
- 1 xícara de óleo | 240 ml
- 2 xícaras de açúcar | 400 g
- 2 e 1/2 xícaras de farinha de trigo | 300 g
- 1 colher de sopa de fermento em pó
Transcript (pt):
[0s] Hoje vamos fazer um bolo de cenoura bem fofinho.
[12s] No liquidificador bata as cenouras, os ovos e o óleo.
[30s] Numa tigela misture o açúcar e a farinha, junte o creme do liquidificador.
[45s] Por último o fermento, e leve ao forno a 180 graus por 40 minutos.

Title: 豚の生姜焼き
Description:
材料（2人分｜4人分）
豚ロース 200g｜400g
玉ねぎ 1/2個｜1個
醤油 大さじ1｜大さじ2
みりん 大さじ1｜大さじ2
生姜 5g｜10g
Transcript (ja):
[0s] 今日は豚の生姜焼きを作ります
[10s] 玉ねぎを薄切りにします
[25s] 醤油、みりん、すりおろした生姜を混ぜてタレを作ります
[40s] 豚肉と玉ねぎを焼いて、タレを絡めたら完成です

Title: Garlic Butter Rice
Description:
Ingredients:
- 2 cups cooked rice
- 2 tbsp butter | 2 tbsp olive oil
- 4 cloves garlic
- Salt to taste
Transcript (en):
[0s] Quick garlic butter rice.
[10s] Melt the butter in a pan, or use olive oil if you want it dairy free.
[22s] Add the minced garlic and fry until golden.
[35s] Add the rice, season with salt and toss.

Title: Honey Soy Glazed Chicken
Description:
Ingredients:
- Chicken thighs 500 g
- Soy sauce 1 tbsp | 2 tbsp
- Honey 1 tsp | 1 tbsp
- Garlic 2 cloves
Transcript (en):
[0s] Today, honey soy glazed chicken.
[10s] Marinate the chicken with 1 tablespoon of soy sauce and 1 teaspoon of honey for 20 minutes.
[30s] For the glaze, mix 2 tablespoons of soy sauce with 1 tablespoon of honey and the minced garlic.
[45s] Pan fry the chicken, pour in the glaze and reduce until sticky.

Title: Spicy Garlic Noodles
Description:
Ingredients:
- Dried noodles 200 g
- Garlic 2-3 cloves
- Chili flakes 1 to 2 tsp
- Flour 120 g | 1 cup
- Soy sauce 2 tbsp
Transcript (en):
[0s] Spicy garlic noodles in ten minutes.
[10s] Boil the noodles. Fry two or three cloves of garlic with the chili flakes, one to two teaspoons.
[30s] Dust the tofu with the flour, fry it, then toss everything with the soy sauce.
```

</details>

**Glued-pair warning (recipe-2ns.14).** Keep the existing “Quantity not stated” warning when a pair lands in
`unit` and `quantity` is null. The wording is imprecise because the amounts are visible in the raw text, which
validation preserves. The row still has no usable structured quantity and needs review. No post-fix real
import in these measurements showed this draft shape, so there is no special-case warning for it.

**Validation decision (2026-12-01, recipe-2ns.12).** Keep rule 4 and add no warning based on a pipe pair and a single
ingredient row. The real V2 collapse above predates the prompt fix; the only recorded recurrence is the synthetic
V2 probe with a contradictory soy-sauce range. The V1–V3 and Portuguese results record no post-fix collapse of a
per-use pipe pair. PT3's literal `ou` pairs are equivalent amounts; its loss of cup capacity from a note is a
separate issue (recipe-i8j.20).

The same row shape is correct for the English metric/imperial and Portuguese cup/ml or cup/g probes. Neither
matching the units nor requiring different numbers resolves the ambiguity: `醤油 小さじ1 | 小さじ2` can mean
different uses or different serving counts, depending on a heading elsewhere. Resolving that would require
interpreting headings or matching each amount to a separate use in the source. The quantity-evidence check below
only verifies the stated amount and unit; it does not check whether every use has its own row. An offline
`validate_draft` probe confirmed that a collapsed mirin pair passes that check, as do the correctly split pair,
English and Portuguese equivalents, a serving-column row and an ordinary `1/2` fraction. No new inference runs.
Revisit if a real import still collapses a per-use pair under the current prompt.

**Quantity evidence check (2026-12-01, recipe-cs7.23).** `validate_draft` now warns, without changing values, when
an ingredient's quantity is not supported by its source wording: `originalText` missing, not found as whole words and
numbers in the text the recipe request sent, or not stating the quantity (a range by its lower bound) and the unit
(ARCHITECTURE.md §4). The prompt still forbids invented quantities (§6, "Structured output" and the 0.40.18 re-check:
no invention in those tests); this is the code check behind it.

- **Prototype (phase A, at `ab84f22`).** V1-V3 on the real path, 38 quantities, compared with a global check (the value
  and unit anywhere in the sent text). The global check raised no false alarm but caught only 8-20 of 37 invented
  values per kind (×2, ×10, +0.5), 7 of 37 changed units and none of 14 invented quantities, and missed the V1 case
  from recipe-cs7.6 (0.5 tbsp drafted from Whisper's "1/2 a of soy sauce": "tablespoon" occurs elsewhere). The
  `originalText` check raised 1 false alarm, caught 36 of 36 invented values per kind, 34 of 36 changed units (the
  misses are V2 lines that name both units, `小さじ1｜大さじ1`) and 12 of 14 invented quantities (the misses are V3
  rows whose source does say 1, `大1片分`), and flags the V1 case. The `originalText` check was chosen, warnings
  only, without flagging null quantities (they already get "Quantity not stated").
- **Final run (at `3208524` plus this change).** V1, V2, V3, PT1 and PT3 through `validate_draft`, nothing published,
  each under the shared GPU lock: 56 quantities, 3 warnings.
  - True: V3 doubanjiang 1.1 tsp from `豆板醤 小さじ1強` ("a little over 1 tsp"), an invented precision.
  - False alarm: V2 rice "2 cups" from `米 2合`. The description's English list does say "2 cups Rice", but the
    quoted line names 合, which has no exact English unit.
  - False alarm: PT3 butter 90 g. Its `originalText` blends the description's line (`2colheres(sopa)ou 90g de manteiga
    ou margarina`) with the spoken "bem cheias", so it is found in neither text; 90 g is stated in both.
  - False-alarm rate: 2 of 56 quantities, both correct values quoted with wording that breaks prompt rules 3 or 7.
    V1's 17 quantities match through English number words ("half a tablespoon", "one and a half cups"), PT1's and
    PT3's through Portuguese units (`xícara`, `colher de sopa`), V2's and V3's through `大さじ`/`小さじ` and
    `1と1/2`.
- Not covered: null quantities whose wording states a number (V3 dropped `大1片分` and `15cm` to null with a
  "Quantity not stated" warning), number words outside the listed EN/JA/PT ones, and the long videos L1-L3.
- Media and derived files were deleted after each run; the model was unloaded and `/api/ps` was empty.

## Portuguese sources (recipe-i8j.5)

**Method (2026-12-01).** Four approved YouTube videos, using the importer at `cace8e8` (includes recipe-cs7.36
and recipe-2ns.13). An external driver called the real import path and stopped immediately after `validate_draft`.
It checked the generated step links with the publisher's link formatter and compared their targets with timed
source evidence. No Mealie calls. Ollama 0.40.18 with `gemma4:12b`, existing Whisper large-v3-turbo and Silero VAD
models, and the shared GPU lock. Wall time runs from metadata retrieval through validation (including downloads
and inference, excluding GPU lock wait and review). VRAM is the total used on the discrete AMD card, sampled
once per second; the increase is relative to the pre-import sample, with no model resident in Ollama.

### PT1 — [Brazilian carrot cake with chocolate crust](https://www.youtube.com/watch?v=bZOWHzZFdRE), 520 s

- Metadata `pt`; Whisper detected `pt` in both windows (0.999022, 0.998961). Whisper `pt` (192 segments) was
  primary; `pt-orig` automatic captions (178 segments) were used only to cross-check. No language warning.
- **Cake:** The draft lists 200 ml oil, 2 cups sugar, 3 eggs, 2 cups wheat flour and 1 tbsp baking powder,
  matching the description. It puts “2 medium carrots (200 to 260 grams)” only in notes and warns that the
  quantity is absent; the spoken count is 2 large or 3 medium with the same weight range (recipe-i8j.15).
- **Topping:** 1 cup chocolate powder, 1 cup sugar, 1 tbsp margarine (or butter), and 6 tbsp milk. The
  creator means sweetened chocolate drink powder (`achocolatado`); the English name is ambiguous and the
  title/tag remain Portuguese (recipe-i8j.18). The milk note preserves the spoken “50 ml” alternative,
  but loses “heaped” and does not flag the inconsistent equivalence (recipe-i8j.16). `Colher de sopa`
  otherwise becomes tbsp correctly. The 200 ml cup capacity is a warning and a note on both cake cup
  measurements; both topping cup entries lack that note (recipe-i8j.19).
- **Steps:** English, with 12 of 13 links retained and in chronological order: load blender 01:36; blend
  02:10; pour into bowl 02:29; sift flour 02:46; add baking powder and stir 02:55; pour into greased pan
  03:41; bake at 180 °C for 40 min 03:53; knife test 04:02; combine topping 04:25; heat to first bubbles
  04:55; simmer one minute 05:01; poke cake 05:36. The cake steps never add the sugar (source 01:58,
  recipe-i8j.14). The blend and sift links start a few seconds before the relevant instruction. Validation
  removed the final pour/cool link at 06:00 despite its frame evidence; cooling is narrated at 06:09
  (recipe-i8j.17). No servings or prep time claimed.
- **Other warning:** non-recipe frames at 00:30, 07:20 and 08:40; affiliate links and member pitches from
  the description did not enter the recipe.
- **Measured:** 92.74 s; 12.080 GiB peak (2.998 GiB baseline, +9.082 GiB). The first attempt failed during
  media download with HTTP 403 (14.98 s; 3.174 GiB peak); the same importer path succeeded on retry
  (recipe-i8j.21).
- **Media HTTP 403 follow-up (2026-12-01, recipe-i8j.21):** The original failure occurred after metadata
  retrieval; its exact cause is unknown. A second download in the same directory would use the same signed URLs.
  Expired URLs and persistent access denials can look the same, so the importer reports the media HTTP 403 and
  suggests retrying the import once in a fresh work directory to fetch new URLs. It does not retry automatically.
  Offline simulation confirmed fresh metadata followed by success, a persistent 403 failing on the first download
  in each attempt, and other errors retaining their diagnostics. A loopback 403 confirmed yt-dlp 2026.11.23's
  media error wording.

### PT2 — [Alentejo pork](https://www.youtube.com/watch?v=IJQVcfCjU1g), 694 s

- Metadata `pt`; Whisper detected `pt` in both windows (0.999337, 0.999285). Whisper `pt` (110 segments) was
  primary; `pt-orig` automatic captions (226 segments) were used only to cross-check. No language warning.
- **Main:** 1.2 kg pork and 1.2 kg potatoes correctly read `1,2kg`; 500 g clams; 0.5 red bell pepper;
  cilantro with “one good bunch” in notes but no structured amount. **Marinade:** 6 cloves garlic, 2 bay leaves,
  200 ml white wine (100 ml up front, rest later), 2 tbsp paprika, white pepper to taste, a drizzle of olive oil,
  and salt to taste. Bay leaves, olive oil and salt came from the video rather than the description. `qb` and
  `a gosto` correctly produce null amounts with “to taste” notes. The paprika's “heaped” survives only in
  `originalText`; the cilantro warning and absent salt/oil source wording are tracked in recipe-i8j.11.
- **Quantity conflict:** Whisper hears `1,5 pimento vermelho` at 00:26, but the description and `pt-orig`
  (00:31) both say half a pepper. The creator describes splitting that half between two uses (03:52, 07:57).
  The draft retained 0.5 and warned about the disagreement, but the steps imply half a whole pepper per use
  (recipe-i8j.10).
- **Steps:** English and linked 13/13, in order: cube pork 00:50; blend marinade 01:41; salt and coat the
  meat 02:47; add bay leaves 04:02; rest 04:42; fry the meat 05:22; cube potatoes 05:47; fry them 07:04;
  add pepper 07:31; add chopped bell pepper and cilantro 07:57; add remaining wine and marinade 08:34;
  add soaked clams 09:09; plate and garnish 09:55. Links point to the relevant narrated passages. The
  title stays Portuguese, “cachaço de porco” is glossed imprecisely as pork shoulder (neck/collar), and the
  potatoes instruction says “roughly four sides” instead of quartering (recipe-i8j.12).
- **Other warnings:** missing quantities for white pepper and salt despite explicit to-taste notes
  (recipe-i8j.13), and for olive oil; the non-recipe warning groups a black opening at 00:00 with
  adverts/other recipes/promotions (recipe-i8j.22). The description's sales and music-credit lines
  were excluded. No servings, prep time or cook time claimed.
- **Measured:** 104.68 s; 12.174 GiB peak (3.077 GiB baseline, +9.097 GiB).

### PT3 — [Creamy cornmeal cake](https://www.youtube.com/watch?v=eQCS9_kKvIA), 263 s

- Metadata `pt`; Whisper detected `pt` in both windows (0.998335, 0.999528). Whisper `pt` (24 segments)
  was primary and `pt-orig` automatic captions (70 segments) were used only to cross-check. No language
  warning.
- **Ingredients:** One list, matching the single batter: 4 eggs; 50 g Parmesan; 320 g sugar (2 cups);
  90 g butter or margarine (2 well-filled tbsp, from narration); 880 ml whole milk (4 cups, room
  temperature); 60 g wheat flour (3 tbsp); 180 g cornmeal (`fubá mimoso`, 1.5 cups); 15 g baking powder
  (1 tbsp). The creator says to skip the pinch of salt because of the cheese; the draft captures that
  in the cheese note. The literal Portuguese `ou` pairs give one row each, with metric primary and the
  alternate in notes, consistent with the no-duplicate result of recipe-2ns.13's `|` probe. The `220ml`
  in `2xícaras(220ml)ou 320g` survives only in `originalText`; the readable note loses the 220 ml **per cup**
  (recipe-i8j.20). It was not mistaken for the total. The title and tags remain Portuguese (recipe-i8j.18).
- **Steps:** English and linked 8/8, in order: add milk 00:41; sugar 00:56; remaining batter ingredients
  01:05; blend two minutes 01:49; briefly blend in baking powder 02:00; pour into the greased, floured
  5 × 22 × 32 cm pan 02:26; bake in a preheated oven at 180 °C for about 50 min 02:26; remove and cool
  02:46. The shared pour/bake link covers a single passage containing both actions. No servings or prep
  time claimed.
- **Warnings:** high sugar is intentional for the cream layer to separate; pan dimensions repeated as
  information. Social links, member pitch and contact information were excluded.
- **Measured:** 58.60 s; 12.222 GiB peak (3.051 GiB baseline, +9.171 GiB).

### PT4 — [Non-narrated Brazilian carrot cake](https://www.youtube.com/watch?v=5xNIsUx4P6U), 302 s

- Metadata `en`, despite Portuguese on-screen text and description. Whisper returned no language in either
  window and zero speech segments. The only caption track, `en-orig`, yielded three automatic caption
  lines, correctly excluded with the warning that the recipe was written without a transcript. No separate
  language mismatch warning: there was no confident audio detection. The draft used the description and
  frames, but validated provenance still names Whisper (recipe-i8j.27).
- **Cake:** Matches the description's 3 eggs, 3 medium carrots (300 g in notes), 1 cup oil, 1.5 cups sugar,
  3 cups all-purpose flour (no added leavener), 1 pinch salt, and 1 tbsp baking powder. All three cup
  notes preserve the creator's 240 ml cup; the draft does not convert the oil to 240 ml (recipe-i8j.28).
  “1 pinch” is only in notes and triggers a missing-quantity warning despite being explicit (recipe-i8j.23).
- **Frosting:** 395 g condensed milk and 200 g `creme de leite`; it calls both cartons “can” and
  `creme de leite` “heavy cream” (recipe-i8j.24). Other rows are 3 tbsp chocolate powder (Nescau; sweetened
  chocolate drink powder, recipe-i8j.18), 1 tbsp butter or margarine, and chocolate sprinkles, correctly
  picked up from the on-screen finish at 04:20. Sprinkles are marked to taste but receive a missing-quantity
  warning (recipe-i8j.13). Title remains Portuguese; tags are English (recipe-i8j.18).
- **Steps:** English, with these corroborated frame times: load blender 00:10; blend three minutes 01:00;
  pour into bowl 01:10; add flour and salt 01:20; mix 01:40 and 01:50 (same action repeated, recipe-i8j.25);
  add baking powder 02:00; pour into greased and floured pan 02:20; bake about 35 minutes 02:30;
  combine frosting ingredients 02:50; stir over low heat until thick 03:30; pour frosting 04:00;
  spread 04:10; add sprinkles 04:20. The bake instruction says “180 degrees” without Celsius
  (recipe-i8j.26). The 33 × 22 × 5 cm pan size survives only in a warning (recipe-i8j.29).
  No servings or prep time claimed.
- **Links:** 0/14 after validation. The raw draft proposed the frame times as step links, but validation
  removed all 14 because no transcript markers matched; the 14 image timestamps remain (recipe-i8j.17).
  The remaining informational warning repeats the cup capacity. Channel and subscription pitches
  were excluded from the recipe.
- **Measured:** 54.56 s; 12.270 GiB peak (3.188 GiB baseline, +9.082 GiB).

### Step link verification (2026-12-01, recipe-i8j.17)

Compared the original prompt and validator at `0fa05ec` with successive revisions through `validate_draft`,
using the local models under the shared GPU lock. The initial paired comparison reused each source download
and transcript; separate trials checked exact-line guidance for narrated videos and frame-only guidance
for silent videos. No recipes were published.

- **PT4 (302 s, no speech):** The original kept 0/15 links (0/14 in the earlier run above). The first
  revision kept 14/14 links. The final frame-only rule kept 15/15, each matching its step's image time.
  The frame observations place blender loading at 00:10, blending at 01:00, pouring frosting at 04:00,
  and adding sprinkles at 04:20. The 02:30 bake link shows batter already in the pan; the frame does not
  demonstrate oven temperature or duration. Applying the narrated-video rule to this silent source
  also recovered links but dropped condensed milk from the frosting instructions. The frame-only rule
  kept all four frosting ingredients in the relevant instruction.

- **PT1 (520 s, narrated):** The original validator kept 13/14 links and dropped the glaze link at 06:00.
  The first revision kept the pour link but still jumped to 02:10 and 02:46 for blending and sifting,
  before the words describing those actions. The final narrated-video rule kept 17/17 chronological
  links. The combined sugar-and-blend step starts at 01:58, where the narration explicitly says to add
  the sugar and blend it. Sifting starts at 02:47, poking at 05:36, the pour at its sent 06:00 frame,
  and cooling at its own 06:09 transcript cue. A second PT1 trial of the same wording reproduced these
  links.
- **V1 (564 s, narrated control):** The original kept 20/20 links; the final rule kept 23/23, all in
  range and in order. It preserved the original cooking stages, giving separate links to actions such
  as laying the chicken in the pot and searing it. It linked rice washing to the matching 01:10 frame
  even though the 01:08 line describes it. That is a useful link, but the transcript should take
  priority (follow-up `recipe-i8j.31`). The validator can check the matching frame time; it cannot
  judge the available narration.

### Step-rule regression audit (2026-12-01, recipe-i8j.32)

Compared the merged step rules from `58cdda2` with their parent `323067f` through `validate_draft`,
using the local models under the shared GPU lock. For each video, both variants received the same
source metadata, timed transcript, captions, and frame observations. Compared the complete validated
recipes, including nested ingredient and step fields, and repeated pairs in reverse order to check
whether differences held across runs. For each of the five videos, both versions reproduced their
own complete validated output on the repeat.

**Verdict:** The merged rules are worse overall for recipe accuracy on this panel. They keep more
links on all four narrated videos, and V1 and PT2 consolidate duplicate ingredients. However, the
repeatable recipe losses include a missing sauce adjustment, a missing stove setting, a duplicate
sauce application, and an ambiguous oven temperature. V3 still gets no links. No prompt or
validation code was changed in this audit.

| Validated field | V1 | V2 | V3 | PT2 | PT3 |
|---|---|---|---|---|---|
| Title | Same | Same | English first | Same | Same |
| Description | Same | Same | Same | “Sauce” → “marinade” | Same |
| Servings, prep and cook time | Same | Same | Same | Same | Same |
| Ingredients | 20 → 19 | 15 → 15; optional flag and notes | 10 → 10; notes | 16 → 12; quantities, units, sections, notes | 8 → 8; flour name, notes, butter source wording |
| Steps (video links / images) | 20 / 18 → 23 / 22 | 10 / 10 → 20 / 19 | 0 / 5 → 0 / 6 | 15 / 15 → 19 / 19 | 8 / 2 → 13 / 13 |
| Tags | Same | Same | Same | “Traditional” → “Alentejana” | Same |
| Cover time (unchanged) | 00:20 | 07:50 | 00:00 | 10:59 | 00:00 |
| Warnings | 5 → 5; content changed | 4 → 5 | 5 → 10 | 14 → 8 | 2 → 1 |
| Schema version, source, provenance | Same | Same | Same | Same | Same |

- **V1:** The merged version retains the less-spicy gochujang option but loses the
  corresponding instruction to add more soy sauce (02:14–02:17, `recipe-i8j.33`). It also uses the
  matching 01:10 frame for rice washing instead of the available 01:08 transcript marker
  (`recipe-i8j.31`). It keeps the other cooking stages, with 23 linked steps instead of 20, and
  consolidates the duplicate green-onion ingredient without removing its use in the finish. One
  proposed image was rejected; the cover is unchanged.
- **V2:** The merged version retains the ingredient quantities but no longer
  marks the 30 g carrot optional (01:11, `recipe-i8j.34`). It drops the stove setting from mushroom
  sautéing (04:32, `recipe-i8j.35`) and moves the seasoning-mix link from the 05:49 instruction to
  05:54 commentary about miso clumping (`recipe-i8j.36`). It adds useful links for distinct actions
  such as warming oil and draining rice: 20 linked steps, up from 10, with 19 images after one
  non-recipe image was rejected. The same three sauce quantities and their source alternatives
  remain, though the explanation and warning about which amounts the video uses were reworded.
- **V3 (no speech):** The English title now comes first, and notes for green
  onion, garlic, and ginger were reworded without changing structured quantities. The merged version
  adds one illustrated step but still keeps no video links despite usable frames (e.g. at 00:10,
  01:00, and 01:10). One unsupported link was rejected (`recipe-i8j.38`). It also adds three redundant
  missing-quantity warnings and an overprecise explanation of the preexisting 1.1 tsp doubanjiang
  value (`recipe-i8j.37`).
- **PT2:** The ingredient list consolidates four duplicate
  rows, including the red pepper, but the instructions still ambiguously divide the stated half
  pepper and the list adds a placeholder unit (`recipe-i8j.10`). Cilantro remains unquantified and
  changes from “one good sprig” to “one good branch” (`recipe-i8j.11`). The notes still direct the cook
  to soak clams and avoid blending bay leaves, although the steps no longer say so. The merged version
  links more actions but tells the cook to apply the remaining sauce twice (`recipe-i8j.39`) and
  swaps the finish cues: plating links to cilantro at 10:12, while the garnish links to a partial
  lead-in at 10:21 (`recipe-i8j.40`). It removes several redundant quantity warnings and keeps the
  pepper conflict, but adds an irrelevant aside about omitted pickles (`recipe-i8j.41`).
- **PT3:** Structured quantities, units, and sections stayed the same. The merged version names
  the flour “all-purpose” rather than “wheat,” and drops the four-cup milk equivalent and “heaped”
  from the two tablespoons of butter (`recipe-i8j.42`). Sugar's 220 mL cup size remains available
  only in the source wording (`recipe-i8j.20`). Splitting the blender additions adds five links,
  but “180°C” becomes “180 degrees” (`recipe-i8j.43`). Images go from 2 to 13, including a shot of
  two cups for blending and a shot of raw batter in the pan for baking (`recipe-i8j.45`). The new
  warning says the egg amount is missing despite a count of four (`recipe-i8j.44`). The old butter
  source-wording warning disappears, as does the sourced note to omit salt when using Parmesan
  (`recipe-i8j.46`).

No recipes were published. The media work directories were cleaned and the model was unloaded.

### Narrated step-rule rollback check (2026-12-01, recipe-i8j.47)

Compared the rollback with `323067f` through the real import path to `validate_draft`, under the shared
GPU lock. Each pair shared the source metadata, transcript, captions, and frame observations. The
recipe requests used byte-identical evidence; the narrated system prompt was also byte-identical to
the parent's. The silent prompt was unchanged from `58cdda2`. Applying the current validator to each
parent draft as well separated validation effects from synthesis differences.

**Outcome:** All five narrated outputs match the parent in every validated field except for the
accepted PT1 glaze link and its removed rejection warning. Silent PT4 retains its frame links; silent
V3 still has none. No recipe was published.

| Source | Validated fields changed vs. `323067f` | Ingredients | Step links / steps | Step images | Cover (s) | Warnings |
|---|---|---:|---:|---:|---:|---:|
| V1 | None | 20 | 20/20 | 18 | 20 | 5 |
| V2 | None | 15 | 10/10 | 10 | 470 | 4 |
| V3 (silent) | Title, ingredients, steps, warnings | 10 | 0/5 → 0/6 | 5 → 6 | 0 | 5 → 10 |
| PT1 | Steps (one link), warnings | 10 | 13/14 → 14/14 | 13 | 10 | 3 → 2 |
| PT2 | None | 16 | 15/15 | 15 | 659 | 14 |
| PT3 | None | 8 | 8/8 | 2 | 0 | 2 |
| PT4 (silent) | Ingredients, steps, tags, warnings | 12 | 0/15 → 15/15 | 15 | 290 | 5 → 4 |

- **V1:** The soy-sauce adjustment for the milder gochujang option is back in the marinade notes
  (`recipe-i8j.33`). Rice washing again links to the 01:08 narration with its 01:10 image
  (`recipe-i8j.31`).
- **V2:** The 30 g carrot is optional again, and the seasoning mix uses the 05:49 cue
  (`recipe-i8j.34`, `recipe-i8j.36`). The mushroom sauté still omits the heat setting. Both this run
  and the retained parent output from the previous audit omit it, so `recipe-i8j.35` predates the
  narrated rule change. The 04:32 source cue specifies the high side of medium.
- **V3:** The unchanged silent rule still duplicates three quantity warnings and claims that
  slightly more than 1 tsp equals exactly 1.1 tsp (`recipe-i8j.37`). All six steps have images,
  but none has a validated link. The attempted first link did not match its step image
  (`recipe-i8j.38`).
- **PT1:** The parent and rollback give the same instructions, with blending at 01:58 and sifting at
  02:47. The current validator accepts the 06:00 glaze pour link because it matches the step's image;
  that also removes the old rejection warning. Pouring and cooling remain in one instruction, so the
  06:09 cooling narration does not get a separate link.
- **PT2:** The remaining wine and marinade are added once, and the unused-pickles warning is gone;
  the red-pepper warning remains (`recipe-i8j.39`, `recipe-i8j.41`). The single serving-and-garnish
  instruction uses the 10:12 cilantro cue. Plating at 09:55 still has no separate link
  (`recipe-i8j.40`).
- **PT3:** The notes again include 4 cups of milk and 2 heaped tablespoons of butter. The bake step
  says 180°C for about 50 minutes, and the blender and bake steps keep their transcript links without
  misleading images. The recipe lists four eggs without a missing-quantity warning and again notes
  why no salt is added (`recipe-i8j.42`–`recipe-i8j.46`).
- **PT4:** All 15 links exactly match their respective sent recipe frames. The original validator
  rejected every link; the current validator also accepts all 15 from the parent draft. With the
  unchanged silent rule, ingredient quantities are unchanged, the cake group is called “Batter,”
  and the tag “Brazilian recipe” becomes “Brazilian dessert.” All four frosting ingredients remain
  in the instruction; its image moves from 02:50 to 03:00 and the baking-powder image from
  02:00 to 02:10. The link rejection warning is gone.

### Silent step-link check (2026-12-01, recipe-i8j.38)

Compared the silent rule with `a1faf1a` on V3 and PT4, with narrated V1 as a control. Each pair
shared metadata, transcript and frame observations under the shared GPU lock. The comparison
records both the model's proposed link/image pairs and the result of `validate_draft`, so a missing
proposal can be distinguished from a rejected link.

- **V3:** The baseline proposed 100 s for the seasoning step while choosing its 10 s image. The
  validator correctly removed that link. The other five steps had sent images at 20, 30, 40, 60 and
  70 s, but the model left their links null. Shorter ways of asking the model to make the two values
  equal still yielded the same malformed pair and no validated links. Explicitly asking it to copy
  the number from a `t=Ns` label into both fields yielded exact pairs at 10, 50, 60 and 70 s. These
  show seasoning preparation, stir-frying the aromatics, frying the pork and adding the seasoning.
  The chopping step was left unlinked; the 20 s frame only shows the green onion on the board.
- **PT4 prompt trials:** Copying the label without further guidance gave 19 matching links but
  dropped condensed milk and butter from the frosting instructions. Preserving supported ingredients
  in the instructions gave 14 matching links and kept all four frosting ingredients in the relevant
  step, but omitted chocolate sprinkles from the ingredient list even though the last step uses them.
- **Selected silent rule:** Copy the frame label into both fields and keep supported ingredients in
  the list and the relevant instructions, including garnishes. V3 keeps four exact links at 00:10,
  00:50, 01:00, and 01:10 without the malformed-link warning. PT4 keeps 15/15 exact links, all 12
  ingredients (including sprinkles), and all four frosting ingredients in the mixing step. Two PT4
  links move: the blender frame at 00:50 shows the jar already loaded, and the 03:10 frosting frame
  shows the contents already in the pot. The blender link shows the result of loading the jar rather
  than the earlier act of adding the eggs.
- **V3 warnings (`recipe-i8j.37`):** The duplicate missing-quantity warnings disappear, but the
  draft and its warning still use 1.1 tsp for “slightly more than 1 tsp.” The validator's quantity
  warning remains; the issue stays open.
- **V1 narrated control:** The rendered system prompt and every validated field were byte-identical
  to the baseline (20 ingredients and 20 linked steps).

The validator was unchanged. Nothing was published; media work directories were cleaned and the
model was unloaded.

### Portuguese recipe prompt trial (2026-12-01)

**Outcome:** Kept the original prompt. The trial improved some Portuguese details, but also lost
source-backed instructions and caused reproducible regressions on V1 and V2.

The trial added Portuguese-specific rules for English localization and ingredient wording, measure qualifiers
and equivalents, cup capacity, ingredient allocation and step order, repeated actions, pan dimensions, and
oven scales. Starting at `111c14d`, each source went through the real import path to `validate_draft` on
Ollama 0.40.18 with `gemma4:12b`. The original prompt, trial, and trial repeat shared metadata, media,
transcripts, and extracted frames for each video; frame analysis, synthesis, and validation ran each time.
All 21 runs validated. The comparison covered every validated field, including individual ingredient and
step rows. Frame observations matched across all three runs for each video, and every validated field
matched between trial and repeat. Servings, prep and cook times, schema version, source, and provenance
were unchanged on all seven sources. No publishing; working media were removed and Ollama reported no
loaded model at the end.

| Source | Baseline → trial: changed validated fields |
|---|---|
| PT1 | Title, description, ingredients, steps, tags, cover, warnings |
| PT2 | Title, description, ingredients, steps, tags, warnings |
| PT3 | Title, description, ingredients, steps, tags, warnings |
| PT4 | Title, ingredients, steps, tags, warnings |
| V1 | Ingredients, steps, tags, warnings |
| V2 | Description, ingredients, steps, tags, warnings |
| V3 | Title, description, ingredients, steps, tags, warnings |

- **PT1:** Both prompts added the cake sugar at 01:58 and kept it separate from the topping; the earlier
  omission did not reproduce (recipe-i8j.14). The trial translated the title but still called `achocolatado`
  chocolate powder (recipe-i8j.18). It kept 200–260 g in the carrot note without the competing count/size
  wording (recipe-i8j.15), treated 50 ml as equivalent to 6 tbsp without “heaped” or a warning
  (recipe-i8j.16), and still omitted the 200 ml cup capacity on both topping rows (recipe-i8j.19). It
  also dropped “with skin” from the blender instruction and moved the cover from 10 s to 0 s.
- **PT2:** Both drafts listed two half-pepper rows. The trial said “a portion” in the marinade and
  “remaining half” later, still making the total ambiguous and not reporting the ASR disagreement
  (recipe-i8j.10). It retained the paprika's heaped qualifier and original wording for oil and salt
  but still left the cilantro bunch unstructured (recipe-i8j.11). The potato instruction avoided
  “four sides” and a warning glossed `cachaço de porco` as pork neck/collar, but the ingredient note
  lost that gloss and the title stayed Portuguese (recipe-i8j.12). The trial also moved potatoes and
  clams into the marinade section and dropped the instruction to soak the clams.
- **PT3:** The trial made the title bilingual and kept the stated pan dimensions. It demoted all six
  measured `ou` pairs from metric primary amounts to cup or spoon measures, and wrote “220ml or 320g”
  beside two cups of sugar without saying 220 ml **per cup** (recipe-i8j.20). It combined the sugar
  and remaining batter additions under the earlier transcript link, losing the later link.
- **PT4:** The trial gave the cake an English title, put 180 °C in the bake step (recipe-i8j.26)
  and 33 × 22 × 5 cm in the pour step (recipe-i8j.29). It preserved both frosting weights and changed
  the package unit to “box,” but still called `creme de leite` heavy cream (recipe-i8j.24). It kept both
  adjacent pre-baking-powder mixing steps (recipe-i8j.25), left the oil as one 240 ml cup
  (recipe-i8j.28), and still called `achocolatado` chocolate powder (recipe-i8j.18). It combined the
  distinct flour and salt additions and the frosting pour and spread, losing two separate images.
- **V1:** The trial removed a duplicate garnish row and kept the 1 tbsp gochujang substitution
  guidance on the gochujang row. It merged the butter and garnish instructions, dropping the
  separate 359 s garnish link even though the garnish action and 360 s image survived. This
  regression reproduced on the repeat.
- **V2:** The trial preserved the 1 tsp marinade quantities in the steps, but also listed them
  as the primary sauce amounts, demoted the distinct sauce amounts to alternatives and dropped
  the Sauce section. It removed oil from the ingredient list while still using it in a step.
  The repeat reproduced these changes.
- **V3:** The trial made the title more natural in English and split the aromatics into two
  steps, adding the 40 s image for green onion and doubanjiang. Ingredient amounts, sections,
  and cooking times stayed the same. With no transcript available, validation removed five
  unsupported transcript links from the trial and reported them in a warning.

### Single-issue Portuguese prompt trials (2026-12-01)

Each issue had two paired trials on the same seven-source panel (V1–V3 and PT1–PT4), using
identical evidence within each pair and comparing the full validated recipes. None met its
acceptance criteria without a regression; the baseline prompt and both step rules were retained.

- **Oven scales (`recipe-i8j.26`), first wording:** A rule to use Celsius for unqualified Portuguese
  oven temperatures alongside metric measures left PT4 at “180 degrees” despite the displayed
  `forno preaquecido a 180 graus`. It also removed PT4's batter grouping and made V2's explicitly
  optional carrot required. PT3 lost the English four-cup equivalent for its milk and merged
  the sugar addition into a step anchored to a lead-in. These changes repeated on identical
  evidence.
- **Oven scales (`recipe-i8j.26`), narrower wording:** An exact Portuguese oven example produced
  “180 °C” in PT4 and preserved its link at 02:30, but V1 lost the instruction to add more soy sauce
  when reducing the gochujang. V2 again marked the optional carrot required, dropped ginger from
  the rice-cooker step, and moved the seasoning-mix link from 05:49 to commentary at 05:54.
  PT2 also replaced blending the marinade with mixing it. **Outcome:** Both full-panel trials
  regressed other recipes, so the prompt stays unchanged.
- **Pan dimensions (`recipe-i8j.29`), first wording:** A general rule to put stated pan dimensions
  into the relevant instruction added the sourced 33 × 22 × 5 cm size to PT4's pour step. It also
  removed PT4's batter and garnish groupings. In V1, it merged the finish into a step that links
  later than the cue to open the lid. In PT2 it told the cook to add the remaining wine twice.
  PT3 kept its stated 5 × 22 × 32 cm pan.
- **Pan dimensions (`recipe-i8j.29`), narrower wording:** Putting the baking-pan rule next to
  the step instructions added PT4's dimensions without losing its ingredient groups or moving
  its links; PT3 kept its dimensions and neither trial invented sizes on the other sources.
  The narrower rule nevertheless moved V2's seasoning link from the 05:49 instruction to 05:54
  commentary and PT1's blending link to the 02:10 lead-in. PT3 merged its sugar addition into a
  step anchored at 00:48 rather than retaining the 00:56 cue, and reported a missing egg amount
  despite the stated count. **Outcome:** Both full-panel trials regressed other recipes, so the
  prompt stays unchanged.
- **English titles and `achocolatado` (`recipe-i8j.18`), first wording:** The general translation
  rule gave PT1 an English title and correctly named its sweetened chocolate drink powder, but
  left a Portuguese tag and kept PT2's title in Portuguese. PT2 also lost the separate cilantro
  addition and moved the remaining-wine step from its 08:41 cue to an earlier cue at 08:34. PT3
  lost the English four-cup milk equivalent and merged its separately linked sugar addition.
- **English titles and `achocolatado` (`recipe-i8j.18`), narrower wording:** An explicit
  “Alentejo-Style Pork and Clams” example still left PT2's title untranslated. PT1's title was in
  English, but all three tags were Portuguese and the ingredient reverted to “chocolate powder,”
  losing the distinction from unsweetened cocoa. V1 lost the separate 05:59 garnish link; V2
  dropped ginger from its rice-cooker step and moved the 05:49 seasoning link to 05:54 commentary.
   **Outcome:** Neither full-panel trial met the target without regressions; the prompt stays unchanged.
- **Pork cut and potato wording (`recipe-i8j.12`), first wording:** The direct PT2 example
  produced “Alentejo-Style Pork and Clams,” named the cut “pork collar” with `cachaço de porco`
  in the notes, and preserved the instruction to cut the potatoes into cubes. It dropped the
  explicit instruction not to blend the bay leaves and merged the separately linked cilantro
  addition into the pepper step. It moved the remaining-wine link from 08:41 to 08:34, before
  the wine is added, and moved V2's seasoning link from the 05:49 instruction to 05:54 commentary.
- **Pork cut and potato wording (`recipe-i8j.12`), narrower wording:** Translating only the
  title kept it in English and preserved both the cube cut and the bay-leaf instruction. It
  broadened the baseline's precise “pork neck” gloss to “pork shoulder/neck,” and still lost the
  standalone cilantro cue and moved the wine link to 08:34. PT3 lost the instruction to remove
  the cake from the oven and let it cool. **Outcome:** Both full-panel trials regressed other
  instructions or links; the prompt stays unchanged.
- **Cilantro and heaped measures (`recipe-i8j.11`), first wording:** PT2 gained one bunch of
  cilantro and two heaped tablespoons of paprika, with both Portuguese source strings intact.
  The resulting instructions applied the remaining marinade twice, omitted the instruction to
  soak the clams, and merged the separately linked cilantro addition into the pepper step. The
  pork note also changed from neck to shoulder.
- **Cilantro and heaped measures (`recipe-i8j.11`), narrower wording:** PT2 kept the paprika
  qualifier and restored the clam-soaking instruction, but cilantro was still unquantified.
  The cilantro cue again merged into the pepper step, and the remaining wine link moved from
  08:41 to 08:34, before its addition. **Outcome:** The prompt stays unchanged.
- **Milk measures (`recipe-i8j.16`), first wording:** A general rule for preserving conflicting
  measures left PT1's milk at six tablespoons with a 50 mL note, without “heaped” or a conflict
  warning. PT2 lost the clam-soaking instruction and its separately linked cilantro addition.
  V2 moved the seasoning link from the 05:49 instruction to 05:54 commentary, and PT3 lost the
  separate step to remove the cake from the oven and let it cool.
- **Milk measures (`recipe-i8j.16`), narrower wording:** An exact milk example preserved both
  reported amounts, “heaped,” and a conflict warning, but added two separate milk entries for
  what should be alternatives. PT2 again lost the clam-soaking instruction and replaced the
  cilantro garnish with optional olives. V2 again linked seasoning to the 05:54 commentary.
  **Outcome:** The prompt stays unchanged.
- **Creator cup sizes (`recipe-i8j.19`), first wording:** A rule for carrying a stated cup
  size across sections added 200 mL to PT1's topping sugar, but still omitted it from the
  topping chocolate powder. PT4 kept 240 mL on all cup ingredients. PT2 repeated the sauce
  application and omitted the instruction to soak the clams.
- **Creator cup sizes (`recipe-i8j.19`), narrower wording:** An explicit 200 mL example
  mentioning toppings still omitted the capacity from PT1's topping chocolate powder. PT4
  kept 240 mL. PT2 restored the clam-soaking instruction but again repeated the sauce
  application and reintroduced “roughly four sides” for the potato cubes.
  **Outcome:** The prompt stays unchanged.
- **Paired metric/cup measures (`recipe-i8j.20`), first wording:** Asking for the full
  alternate measure gave PT3 two cups as the primary sugar amount and the ambiguous note
  “220ml or 320g.” It also made cups or spoons primary for the other metric equivalents
  and lost “well-filled” from the butter measure. PT2 lost the separate cilantro cue and
  added optional pickles to the serving instruction.
- **Paired metric/cup measures (`recipe-i8j.20`), narrower wording:** An exact example
  still produced two cups as the primary sugar amount and did not say 220 mL was per cup.
  The other PT3 equivalents again switched from metric to cups or spoons. PT2 moved the
  remaining-wine link ahead of the addition (08:41 to 08:34). The earlier English and
  Portuguese `|` probes (`recipe-2ns.13`) still gave one row per ingredient with its
  alternate amount intact.
  **Outcome:** The prompt stays unchanged.
- **Creator-defined liquid measures (`recipe-i8j.28`), first wording:** PT4 oil became
  240 mL and retained its original one-cup wording, but the model also converted sugar and
  flour to mL. PT1 kept its own 200 mL context but added an unnecessary standard-cup
  approximation and moved the glaze link from its 06:00 frame to 05:56. V2 made carrot
  mandatory and moved its seasoning link from the instruction to commentary. PT2 repeated
  the sauce application.
- **Creator-defined liquid measures (`recipe-i8j.28`), narrower wording:** An exact oil example
  kept PT4 at one cup with 240 mL in its note. PT3 lost 880 mL as the primary milk measure;
  V2 changed the selected seasoning amounts, left ginger out of the rice-cooker step and
  omitted the final rice-mixing instruction. PT2 again lost its separately linked cilantro
  addition and the instruction to soak clams. **Outcome:** The prompt stays unchanged.
- **Brazilian table cream (`recipe-i8j.24`), first wording:** PT4 used cartons and kept 395 g
  for condensed milk and 200 g for table cream, with `creme de leite` in the ingredient notes
  and table cream in the frosting instruction. All 15 links stayed unchanged. V2 made its
  optional carrot required and moved the seasoning link from the instruction to commentary.
  PT2 lost clam soaking and changed pork neck to shoulder.
- **Brazilian table cream (`recipe-i8j.24`), narrower wording:** Exact package translations
  kept both carton weights and all 15 links, but left PT4 calling the product heavy cream.
  V2 again linked the seasoning to commentary. PT2 lost its separate cilantro cue and moved
  its remaining-wine link from 08:41 to 08:34. **Outcome:** The prompt stays unchanged.
- **Repeated mixing (`recipe-i8j.25`), first wording:** Asking to merge adjacent repeated
  actions left PT4 with one mixing instruction at 01:50 before baking powder at 02:10.
  PT1 lost the separate cake-sugar addition and reblend at 01:58. PT3 merged its sugar
  addition into the 00:48 lead-in, and PT2 lost clam soaking and the separate cilantro cue.
- **Repeated mixing (`recipe-i8j.25`), narrower wording:** Restricting the rule to consecutive
  frames with the same on-screen mixing instruction still left two PT4 mixing steps, at
  01:40 and 01:50. PT1 again lost its cake-sugar addition and moved the glaze pour from its
  06:00 frame into the 05:36 poking step. PT2 again dropped the separate cilantro cue, and PT3
  again merged sugar into the lead-in. **Outcome:** The prompt stays unchanged.
- **Cake sugar (`recipe-i8j.14`):** The baseline already adds and reblends the cake sugar at
  01:58 and adds the separate topping sugar at 04:25. Both candidate rules preserved those
  cues. The general wording dropped PT2's separate salt, cilantro, and clam-simmer cues. The
  narrower wording merged PT2's cilantro into the pepper step, moved the wine link from
  08:41 to 08:34, and reduced the number of linked PT3 steps from eight to seven.
  **Outcome:** The prompt stays unchanged.
- **Carrot range (`recipe-i8j.15`), first wording:** PT1 kept the 200–260 g range in notes,
  added the spoken alternatives of two large or three medium carrots, and emitted no
  missing-quantity warning. The structured quantity still follows the description's two
  medium carrots. PT2 instructed the cook to add the remaining marinade at 08:34 and then
  pour the sauce again at 08:54.
- **Carrot range (`recipe-i8j.15`), narrower wording:** An explicit 200 g structured
  quantity example still produced a count of two. The full range and all count alternatives
  remained in the notes, with no missing-quantity warning. PT2 restored a single marinade
  addition but moved clam soaking from the steps to ingredient notes and described the
  potatoes as having “roughly four sides.” **Outcome:** The prompt stays unchanged.
- **Split red pepper (`recipe-i8j.10`), first wording:** The general portion rule reduced
  PT2's two pepper entries to one 0.5 entry and surfaced the transcript disagreement,
  but the frying step still called for “the remaining half,” rather than the rest of the
  same half. PT2's wine link moved from 08:41 to 08:34, before the addition. V1 merged
  four vegetable prep cues into one and lost its separate garnish cue; V2 moved the
  seasoning link from the 05:49 instruction to 05:54 commentary.
- **Split red pepper (`recipe-i8j.10`), narrower wording:** An explicit rule to use part of
  the stated half and then the rest kept one 0.5 entry and a clear warning about the
  conflicting transcript. The frying step still called for “the remaining half,” and the
  wine link again moved to 08:34. V2 again linked seasoning to commentary; V3 added a
  chopping link at 00:20 where the frame only shows a green onion on the board.
  **Outcome:** The prompt stays unchanged.

### Cooking-action flags for step pictures (2026-12-02, `recipe-i8j.50`)

Compared the baseline (`2f6660c`) with a required `showsCookingAction` boolean appended after `notes`, first
asking whether hands or tools are acting on food, then narrowing it to whether they visibly prepare or cook food.
Both versions explicitly excluded talking, tasting, a finished dish alone and adverts. Both used the same six-frame
batches from the same sampled JPEGs, saved panel transcripts and captions, and the unchanged recipe prompt.
Gemma 4 12B on Ollama 0.40.18 ran under the GPU lock; recipes passed through the importer's validator and
picture selector locally.

The flag was used only for picture selection. Any differences in the recipe came from changes in the existing
frame evidence. Imports do not cache observations: a new import runs frame analysis again, while a publish retry
uses the saved recipe, cover and step WebPs without reading observations or rerunning selection.

The first wording hit the 4,096-token frame-reply cap on V1, V2 and PT1 (baseline frame-reply maxima: 757,
1,680 and 1,033 tokens respectively), so those runs produced no validated recipe. Among the completed runs,
the longest frame reply grew from 575 to 625 tokens on V3, 755 to 809 on
PT2, 740 to 800 on PT3 and 758 to 830 on PT4. PT2's quantity field lost the units on the garlic, bay leaf and
paprika cards. PT4's lost the clearly visible three-minute blending time at 1:00. The existing scene,
ingredient, OCR, finished-dish and cover scores also differed; `nonRecipe` did not change in the completed
first-wording runs. All four completed recipes validated, but their ingredients or links could change with the
evidence: for example, PT2 changed its cover from 10:59 to 10:48 and reduced the recipe from 15 steps to 13.
Its recipe still had the quantities and units for garlic, bay leaf and paprika despite the frame evidence loss.

For picture drops, compare selection with and without the flag on **the same candidate recipe**. The baseline
recipe can also have different link suggestions, and removing a frame can let another through the existing
cover, SSIM, deduplication and limit rules. The table counts false drops as action pictures lost directly to the
flag; the last column separately counts action pictures still marked true but displaced by the picture limit.
Static ingredients and intermediate results count as non-action even when they could illustrate a step.

| Video | Baseline pictures | First wording pictures | Narrower wording pictures | False drops, first / narrower | Actions displaced by limit, first / narrower |
|---|---:|---:|---:|---:|---:|
| V1 | 10 | clipped | 10 | — / 0 | — / 3 |
| V2 | 9 | clipped | clipped | — / — | — / — |
| V3 | 3 | 3 | 3 | 0 / 0 | 0 / 0 |
| PT1 | 10 | clipped | 10 | — / 0 | — / 1 |
| PT2 | 10 | 8 | 10 | 1 / 0 | 0 / 1 |
| PT3 | 0 | 0 | 0 | 0 / 0 | 0 / 0 |
| PT4 | 10 | 8 | 8 | 0 / 0 | 0 / 0 |

Visual review found no clearly talking-only or tasting image among the 52 baseline pictures; PT1 at 5:40 shows
the presenter with a fork touching the cake, rather than a talking-only shot. The first wording marked PT3's
tasting frames at 4:00 and 4:10 as non-actions, but neither was selected even without the flag.

First wording, visually checked gate drops (times are frame timestamps, not step links):

- V3 step 2, 0:20: green onion alone on a board.
- PT2 step 5, 5:12: held bowl of marinated pork; step 8, 7:20: potatoes actively frying in a fryer (**false
  drop**); step 12, 9:27: close-up of clams already in the pan.
- PT4 step 10, 2:30: batter in its pan with baking instructions; step 11, 3:10: unmixed topping ingredients
  in a pot.

None of these frames shows talking or tasting. Other baseline pictures lost at PT2 4:26 (mixing pork by hand)
and PT4 0:50 (stationary blender jar) were already absent from the candidate selection with the gate disabled.

The narrower wording still regressed V1's quantity evidence at 2:30: it kept `5` and `2` but dropped their
visible units (`cloves` and `servings`) and omitted the visible `2 tbsp` chili-paste amount, all present in
the baseline's quantity field. The narrower run validated a recipe, but changed ingredients, steps and
warnings. Its ten selected pictures missed three previously selected actions after filtering shifted
which frames the ten-picture limit retained: step 4, 2:00 (adding chili paste); step 8, 3:00 (slicing green
onions); and step 15, 4:30 (stirring). The model had marked all three as actions. No talking or tasting
picture was dropped. V2 still hit the reply cap. PT1 completed the narrower run and validated, but its
ingredients, steps and cover changed. Its two lost pictures showed pouring batter (step 7, 3:50; marked as
an action, then displaced by the limit) and a close-up of chocolate mixture in the pot (step 12, 5:30;
rejected by the flag). V3 kept the same three picture times.

Narrower wording, other visually checked drops:

- PT2 step 5, 5:12: held bowl of marinated pork, rejected by the flag. At step 8, 7:20, the potatoes frying
  were now marked as an action but displaced by the limit. The baseline's 2:07 pouring and 4:26 mixing
  shots were already missing with the gate disabled.
- PT4 steps 9 and 10 (2:30 and 3:10) lost the same static batter and topping shots as the first wording.
  The baseline's stationary blender frame at 0:50 was again missing with the gate disabled.
- PT3 had no pictures with or without the flag.

Neither wording removed a talking or tasting picture. All six completed narrower recipes validated,
but their steps changed; PT2, PT3 and PT4 each had one fewer step. Scene descriptions, visible ingredients
and cover scores changed on every completed narrower run; OCR, quantities and finished-dish flags changed
on some runs, and `nonRecipe` remained unchanged. The narrower wording also omitted PT4's visible
three-minute blending time. Longest narrower frame replies were 834 (V1), 623 (V3), 793 (PT1), 809 (PT2),
792 (PT3) and 824 (PT4) tokens; V2 still reached 4,096.

**Decision: limitation.** Keep the original frame prompt, v1 schema and picture selection. The extra field
often increased measured output, but the input probes and the ADR 0006/0007 budgets (28,672 input and 4,096
reply tokens) did not change. The trial schema matched its regenerated snapshot and passed `uv run pytest` (1,255
tests, including exact-count probes). After restoring the original schema, another byte-for-byte regeneration
check and `uv run pytest` passed (1,253 tests).

### Approximate ingredient amounts (2026-12-02, recipe-i8j.37)

The `77ac412` V3 baseline emits one missing-quantity warning each for green onion, garlic and ginger;
the duplicate model warnings reported before the exact-label silent rule (`recipe-i8j.38`) no longer
reproduce. V3 still records `豆板醤 小さじ1強` (“a little over 1 tsp”) as 1.1 tsp and repeats that
unsupported precision in a model warning. The validator correctly flags the number.

The one rule 3 trial asked for the stated number and the qualified amount in notes rather than a
new decimal. All seven exact-evidence pairs validated under the GPU lock; PT3 was unchanged and
the other six candidate results matched on repeat. V3 still used 1.1 tsp, and it merged pork
frying and seasoning under the latter's 01:10 link, losing the separate 01:00 link. V2 also
changed its explicitly optional carrot to required. The prompt and validator stay unchanged;
the precision issue remains open.

### Mushroom sauté heat (2026-12-02, recipe-i8j.35)

The V2 transcript at 04:32 specifies the high side of medium heat, but the validated baseline's
03:57 mushroom sauté step omits it. A rule to retain explicit heat settings and their qualifiers,
and a narrower rule for sautéing alone, both still omitted the heat. Both also made V2's explicitly
optional carrot required. All seven exact-evidence pairs per trial validated under the GPU lock,
and each candidate matched on repeat. The prompt stays unchanged and the heat omission remains open.

### Plating and cilantro links (2026-12-02, recipe-i8j.40)

PT2 narrates plating at 09:55 and adding cilantro at 10:12. The baseline and the first wording
linked a combined step at 10:12; the first wording also lost the separate 08:14 cooking-stage
cilantro link. The narrower plate-and-herbs wording moved the combined step to 09:55 without
a separate 10:12 link and made V2's explicitly optional carrot required. Both seven-video
exact-evidence panels validated under the GPU lock, with every candidate matching on repeat.
The prompt stays unchanged; separate plating and garnish links remain an open limitation.

## Final end-to-end verification (2026-12-02, recipe-i8j.7)

The production batch ran on main at `d80b257` with Gemma 4 12B and Ollama 0.40.18 using
`recipe import --keep-artifacts --file`. All five recipes validated and published to `<mealie>`;
the batch exited 0 in **7m 48s** (09:25:07–09:32:55 UTC).

| Source | Time (s) | Peak VRAM total / importer (GiB) | Peak RAM importer / largest subprocess (MiB) | Peak temp (MiB) | Stored images (KiB) |
|---|---:|---:|---:|---:|---:|
| V1 `-Hay0V7JaqE` — English narration | 113.7 | 11.13 / 9.34 | 173.4 / 280.6 | 63.8 | 227.5 |
| V2 `IrYmAtIYV-0` — Japanese narration, on-screen text and description | 110.9 | 11.13 / 9.30 | 173.4 / 286.4 | 53.5 | 261.2 |
| V3 `aaIIXKJWwqg` — silent Japanese cooking with on-screen text and description | 36.8 | 11.12 / 9.29 | 173.4 / 288.6 | 13.9 | 189.1 |
| PT1 `bZOWHzZFdRE` — Portuguese, ranges and incomplete source amounts | 98.0 | 11.13 / 9.30 | 173.4 / 288.6 | 57.9 | 409.3 |
| PT2 `IJQVcfCjU1g` — Portuguese, longest video (694 s) | 108.2 | 11.13 / 9.30 | 173.4 / 288.9 | 96.7 | 396.8 |

RAM is the high-water mark since batch start, not an isolated per-recipe measurement. Stored
images total **1.4 MiB** (296.8 KiB per recipe on average), excluding database text. The retained
audit bundles occupy **285.7 MiB** separately from the reported temporary peaks.

### Accuracy of the published recipe data

The review used the five validated `recipe.json` files in `~/.cache/recipe/import-20261202T09*`,
the saved descriptions and automatic captions, and the retained video and sampled frames. Every
emitted link was checked at its exact local playback position, and all five covers, 42 saved step
pictures, and the frames cited in exclusion warnings were inspected. The bundles do not include
standalone Whisper transcripts or raw model frame observations. Prior paired-run findings and the
source quotes in the recipes provide partial corroboration for that evidence. The review did not
repeat inference, import or publication, or query `<mealie>`.

An ingredient row passes when the name, structured amount and unit where stated, and section or
allocation agree with the source. Explicitly qualitative amounts can pass with a note; a stated
number left only in notes does not. Missing rows are listed separately. A link passes when it
lands in the corresponding action or narrated passage; a short lead-in within that passage can
pass, but a preceding action or promo does not. This checks playback separately from validator
acceptance of an exact transcript marker. Unlinked steps are reported separately.

| Source | Correct ingredient rows | Correct link landings | Coverage and principal discrepancies |
|---|---:|---:|---|
| V1 | 19/20 | 19/20 | All 20 steps linked and in order. Duplicate garnish onion row; omitted stock substitution. The 05:06 link for returning chicken opens on a promo. |
| V2 | 15/15 | 9/10 | All 10 steps linked and in order. Conditional dashi and some prep and sauté details omitted. The 05:49 sauce link still shows the preceding mushroom-cooling passage. |
| V3 | 6/10 | 4/4 | Five steps in order; chopping has no link. Three amounts only in notes; chili bean paste has unsupported decimal precision. |
| PT1 | 6/10 | 13/14 | All 14 steps linked; cake sugar and glazing are both present in order. The 01:58 sugar link lands during the first blend. Carrot and milk source conflicts and topping cup size remain unresolved. |
| PT2 | 10/16 | 14/15 | All 15 steps linked and in order. The 08:14 cooking-stage cilantro link still shows the pepper passage. Plating and garnish share one step. Pepper allocation, cilantro measure, paprika qualifier and two marinade assignments are wrong or incomplete. |
| **Total** | **56/71** | **59/63** | **63 links across 64 steps.** |

- **V1:** The five green onions supply both cooking and garnish; the separate, unmeasured garnish
  row and its warning were seen before (`recipe-cs7.26`, `recipe-i8j.32`). The skin-on choice is
  correct despite the legitimate caption-disagreement warning (`recipe-cs7.28`). The two other
  amount warnings correspond to qualitative shakes of pepper and a pat of butter. The 01:08
  rice-wash cue and optional soy adjustment remain (`recipe-i8j.31`, `recipe-i8j.33`). The omitted
  stock-plus-soy alternative is tracked in `recipe-d81.8`.
- **V2:** The two seasoning sets and optional carrot are correct (`recipe-2ns.11`,
  `recipe-2ns.13`, `recipe-i8j.34`). The rice note preserves 2合, i.e. two 180 mL rice-cooker cups;
  the lexical warning on “cups” is a known false positive (`recipe-cs7.23`). Oil has no numeric
  amount. The warning that the larger sauce measures are tablespoons overgeneralizes: soy is
  2 tsp; mirin and sake are 1 tbsp each (`recipe-d81.9`). The 05:50 “Let it cool down” card was
  wrongly grouped with unrelated frames, though cooling is present in the step (`recipe-d81.10`).
  The 05:49 link uses the earlier Whisper cue documented in `recipe-i8j.36` and `recipe-i8j.47`;
  the local video and automatic captions reach sauce mixing around 05:52. Peeling the carrot and
  ginger and the stronger medium heat for sautéing are known omissions (`recipe-cs7.26`,
  `recipe-i8j.35`). Trimming shimeji bases, the oil warm-up, mushroom browning technique and the
  ½ tsp granulated dashi option for plain miso are tracked in `recipe-d81.8`.
- **V3:** The source supplies 15 cm of long green onion and one large piece each of garlic and
  ginger; the row notes retain them, but the missing-quantity warnings treat them as unstated
  (`recipe-cs7.23`). “A little over 1 tsp” of doubanjiang is represented as 1.1 tsp; the evidence
  warning correctly flags that invention (`recipe-i8j.37`). The old duplicate missing-quantity
  warnings are absent. The four verified frame links and the unlinked chopping step match
  `recipe-i8j.38`; the last excluded frame is the brand end card.
- **PT1:** The carrot row follows the description's two medium carrots and retains 200–260 g in
  notes, but the creator says two large or three medium and the conflict is not flagged
  (`recipe-i8j.15`). The milk row does not distinguish six **heaped** tablespoons from the
  stated 50 mL alternative (`recipe-i8j.16`). The 200 mL cup warning and notes apply only to the
  batter rows, leaving out both topping cups (`recipe-i8j.19`). The Portuguese title and ambiguous
  “chocolate powder” for sweetened chocolate drink powder remain (`recipe-i8j.18`). The earlier
  missing sugar is restored (`recipe-i8j.14`), but its exact 01:58 jump is still in the first
  blend; the sugar cue is around 02:04 in the retained video and captions. The glaze lands
  correctly at 06:00, with cooling included in that instruction (`recipe-i8j.17`,
  `recipe-i8j.47`). Optional pan-release alternatives are omitted (`recipe-d81.8`).
- **PT2:** Both pepper rows claim half a whole pepper, though the listed half is itself split
  (`recipe-i8j.10`); the ASR disagreement warning on the overall amount is justified. The cilantro
  bunch is not structured in the actual cooking row, and “heaped” paprika is retained only in
  source wording (`recipe-i8j.11`). The marinade cilantro and white-pepper rows are unsupported
  in that section; separate potato fryer oil, the visible black olive garnish and the optional
  chili alternative are omitted (`recipe-d81.11`). Pork neck and cubed potatoes are retained
  (`recipe-i8j.12`), as is the single remaining-marinade application (`recipe-i8j.39`). Around
  08:20 the cooking-stage cilantro passage begins after the earlier Whisper cue at 08:14; the
  combined 10:12 step shows plating in progress, without a separate garnish link
  (`recipe-i8j.40`). The Portuguese title remains (`recipe-i8j.18`), and the old pickle warning
  is absent (`recipe-i8j.41`). The eight section-suffixed model quantity warnings include
  duplicates, false to-taste warnings and a nonexistent cooking salt row (`recipe-i8j.53`, related
  to `recipe-i8j.13`). The lexical checks for `folhas` and `metade` are also false positives
  (`recipe-i8j.54`). The ignored opening is black, as expected (`recipe-i8j.22`).

2026-12-02 (`recipe-i8j.53`): A read-only validator replay of the retained PT2 rows removed all eight section-qualified warnings and kept both genuine missing-quantity warnings.
2026-12-02 (`recipe-i8j.54`): Quantity validation accepts `metade` as ½ and `folhas` as leaf/leaves; checks against the retained PT2 captions for pepper and saved wording for bay leaves still warned on altered quantities or units.

### Covers and saved step pictures

| Source | Cover | Step pictures | Visual check |
|---|---|---:|---|
| V1 | 00:20 | 10 | Finished chicken rice on a spoon. Step 6's garlic picture shows onion chopping instead; step 16's picture shows the rice before the chicken return. |
| V2 | 07:50 | 9 | Finished mixed rice. Step pictures show relevant ingredients, actions or their results. |
| V3 | 00:00 | 3 | Finished meat miso with title, logo and product; no cleaner finished-dish frame in the retained sample (`recipe-cs7.26`). Three relevant cooking pictures. |
| PT1 | 00:10 | 10 | Finished glazed cake. Step 2's picture shows the step 3 sugar addition; the oven picture shows the cooked result. |
| PT2 | 10:59 | 10 | Finished pork, potatoes and clams, with cilantro and dark olives visible. The white-pepper picture shows the pan just before that addition; some later pictures show the immediate cooked results. |

The clear action mismatches and the V1/PT1 link findings are tracked in `recipe-d81.7`. The
remaining exclusion warnings show unrelated promotion, opening, end-card or black frames. Local
verification: `uv run pytest` passed **1,253 tests**.

## Managed Ollama verification (2026-12-02, recipe-i8j.58)

The `local-ai` user service now runs checksum-verified upstream Ollama **0.40.18** from
`~/.local/share/local-ai/runtime/0.40.18`, using the existing raw `gemma4:12b` from `~/.ollama/models`.
The separately installed Arch Ollama 0.40.18 packages provided the historical baseline; the packaged
system service was inactive and disabled. Its binary and Vulkan library differ from the upstream build.

The managed service uses Vulkan, flash attention, an f16 KV cache, one loaded model and one parallel request,
and `OLLAMA_NO_CLOUD=1` (compatible with the local model). The default 16,384-token context is overridden by
the importer's 32,768 on every request. ADRs 0004, 0006 and 0007 still apply: temperature 0, seed 42, a
28,672-token input budget and a one-token preflight for requests above the estimate. No request in this panel
needed the probe, so this run does not reverify its full-count or overlength behavior. The 3 GiB GPU reserve
is a scheduling margin, not a cap; desktop load can still force CPU offload. The unit's 24 GiB soft and
28 GiB hard RAM limits and no swap also constrain CPU fallback.

Replayed identical saved transcript, caption, metadata and frame-observation snapshots from the seven-video
panel, with matching prompt hashes and schemas, using real synthesis and caption checks and `validate_draft`.
No download, retranscription, new frame observations or Mealie writes were part of the controlled comparison.
The earlier managed 0.40.15-rc1 pin omitted ingredients or actions (e.g. PT2 white pepper and PT1 adding sugar).
With the same managed settings and the stable pin, every nested value in all 13 validated fields matched the
archived Arch 0.40.18 output under the historical validator. The current validator changed only PT2 warnings
(the warning and quantity fixes above). All seven validated; no ingredients or steps were lost.

| Source | Ingredient rows | Steps | Synthesis + validation (s) | Peak total VRAM (GiB) |
|---|---:|---:|---:|---:|
| V1 | 20 | 20 | 26.53 | 12.221 |
| V2 | 15 | 10 | 21.02 | 12.151 |
| V3 | 10 | 5 | 12.05 | 12.127 |
| PT1 | 10 | 14 | 18.45 | 12.095 |
| PT2 | 16 | 15 | 22.21 | 12.267 |
| PT3 | 8 | 8 | 13.24 | 12.178 |
| PT4 | 12 | 15 | 14.81 | 12.061 |

VRAM is the total amdgpu allocation sampled every 250 ms, including desktop use; no isolated baseline
timings or peaks were available for the archived synthesis. Logs show all 49 main and 5 draft layers on
the 16 GiB GPU at the requested context. `recipe doctor` was all OK with the lock free, and warned only
about the deliberately held GPU lock inside the run. The temporary engine was stopped afterward.

A separate vision smoke test sent six retained V3/PT2 JPEGs to the managed stable runtime with the importer's
normal frame prompt and options. All six returned schema-valid observations with the right timestamps.
Gemma read the Japanese 15 cm long-onion label and identified the finished dish with black olives; the PT2
observations also misidentified some herbs. This tests raw Gemma through Ollama, independently of the WebUI.

## YouTube Shorts panel (2026-12-02, recipe-822.1)

Baseline at `b9dfc12`, using the managed Ollama Vulkan service (already running at the initial
`local-ai status`) and a rootless Mealie v3.31.0 bound to loopback. Used a temporary Mealie data
directory, a non-admin importer account and token, and `RECIPE_ENV_FILE` pointing to a temporary
file. Ran `uv run recipe import --keep-artifacts --file` on the initial batch and two supplemental
samples. All eight scored Shorts and both screening pilots published. Production Mealie and the
normal importer env file were untouched. Removed the throwaway container, image, data and
local review artifacts; left the pre-existing Ollama service running.

### Sources and frame coverage

The recipe locations below are based on the source footage, captions, descriptions and eligible
comments. For comment screening, used `yt-dlp --skip-download --write-comments --extractor-args
"youtube:max_comments=20,all,0,0;comment_sort=top" -J` and inspected only uploader or pinned
entries. No other users’ text or names were retained. “Scene hits” counts FFmpeg scene scores
above 0.28 on the retained video scaled to 180 px wide. It indicates editing density; it can
count motion and miss overlay changes. Compared the actual stage-1 frames against one-second
visual previews and captions; frames were sent at 0 s, 10 s, 20 s, and so on.

| Short (public ID) | Duration | Where the recipe lives | Frames sent / scene hits | What the grid missed |
|---|---:|---|---:|---|
| [Chicken gnocchi soup (owner)](https://www.youtube.com/shorts/Xl_hwp62mdA) | 94 s | English speech and burnt-in subtitles; description just names the dish | 10 / 49 | Several short additions between frames, including tomato paste and butter; narration carried the order |
| [Chicken broccoli stir-fry](https://www.youtube.com/shorts/lxt-mNouhSM) | 51 s | English speech, burnt-in subtitles and full measured description | 6 / 28 | Baking-soda cue around 16–17 s and most of the sauce mix at 22–29 s |
| [Chickpea curry](https://www.youtube.com/shorts/K8nXED9LfmA) | 43 s | English speech, burnt-in subtitles and full measured description | 5 / 26 | Baking-soda addition and parts of the boil/simmer sequence; description preserved timing |
| [Curau de milho](https://www.youtube.com/shorts/kL8VwzRQDVg) | 60 s | Brazilian Portuguese speech and measured description | 6 / 20 | Sieving at 33–38 s and the margarine addition at 42–47 s |
| [Marinated egg](https://www.youtube.com/shorts/nEvrPn18Aas) | 37 s | English speech and demonstration, empty description | 4 / 14 | Boiling, ice bath and vacuum-sealing; narration preserved the six-minute boil |
| [Torched strawberry](https://www.youtube.com/shorts/5hOnPVx-lnw) | 27 s | Demonstration, brief English reactions, mirrored jar label; empty description | 3 / 12 | Torch at about 14–15 s |
| [Chocolate pastry sticks](https://www.youtube.com/shorts/x-RcY7Z9aio) | 24 s | Music soundtrack with no detected narration; Korean overlays and a short description with ingredients and air-fryer directions | 3 / 6 | Microwave 30 s at about 3–5 s, wrapper cut and roll at 12–14 s, and 180 °C overlay at 15–17 s |
| [Cajun chicken fettuccine](https://www.youtube.com/shorts/gv_CPqTrlaY) | 21 s | Full measured recipe **only** in a pinned uploader comment; empty description; video shows an abbreviated montage with intro text | 3 / 29 | Seasoning and searing at 7–8 s, adding pasta at 13 s, slicing chicken at 18 s |

### Published recipe accuracy

Same method as the final end-to-end check: numerator is correct published rows, with the right
ingredient, structured amount/unit where stated, and section/use; denominator is emitted rows.
Omitted rows are listed separately. A link counts when it lands on the action or its narration
(including a short lead-in); steps without links are counted separately. Warnings are counts of
saved draft warnings, including false positives. Reviewed each linked position and the visible
content of selected and excluded pictures.

| Short | Ingredient rows | Correct / linked steps | Unlinked steps | Warnings | Missing, invented or misplaced content |
|---|---:|---:|---:|---:|---|
| Soup | 21 / 24 | 12 / 21 | 0 | 20 | Lost stated measures for a head of garlic and a pack of gnocchi; duplicated cooked chicken as a row. At 00:25 the garlic-chop link shows cooked chicken, at 01:02 the cook-down link shows paste being added, and at 01:20 the simmer link shows cheese being grated. |
| Stir-fry | 12 / 12 | 4 / 5 | 0 | 1 | No separate 1¼ cups water row: the amount stays buried in the broccoli source text and water appears in the method. The white-pepper row retains “dash” in its source wording despite the warning. At 00:34 the add-to-pan link still shows broccoli blanching. |
| Chickpea curry | 19 / 21 | 1 / 1 | 5 | 4 | Oil **or** ghee became two required 3 tbsp rows. Onion amount is present despite its warning; three serving amounts were unstated. |
| Curau | 6 / 6 | 4 / 6 | 0 | 3 | The blending link lands on pouring into the sieve, and the margarine link lands before that addition. Two false quantity warnings; one warning records the 240 ml cup convention. |
| Egg | 4 / 4 | 2 / 4 | 0 | 4 | Missed peeling and the five-hour marinade; “seal it up and back” garbles vacuum-sealing. The ice-bath link lands on the intro and the sealing link on soy sauce being added. |
| Strawberry | 1 / 4 | — (0 linked) | 1 | 5 | Mistook marshmallow fluff for cream, invented wine and mint, wrote an unsupported cream-pouring step, and omitted dipping and torching. |
| Pastry | 2 / 2 | 1 / 2 | 1 | 3 | Omitted the 30 s microwave melt and cutting the wrappers. The rolling link lands on the finished snack. The description preserved 180 °C and the doneness cue. |
| Fettuccine | 0 / 8 | — (0 linked) | 3 | 9 | Expected comment miss: no measured ingredient rows, brown-butter stage or searing/pasta times. Inferred onions and a composite cream sauce in place of its ingredients; labelled seared chicken as grilled. |

Overall: **65/81** ingredient rows correct, **24/39** published links on the corresponding action,
and **10** steps without links. These eight examples are diagnostic, not a population estimate.

### Covers and saved step pictures

The source metadata offered 1080×1920 video on all eight. The importer’s `height<=480`
download selection used 240×426 for extracted pictures and covers. Saved frame pictures stayed
upright. The two thumbnail fallbacks were 1280×720 with dark side panels already present in
the thumbnails; Mealie did not add those panels. Reviewed the selected cover and step stills
visually and checked asset counts against Mealie.

| Short | Cover | Step pictures | Visual check |
|---|---|---:|---|
| Soup | Thumbnail | 6 | Finished soup, with side panels. Garlic and grating pictures match; the last picture shows gnocchi going in before the final stir; some pictures capture an adjacent action or its result. |
| Stir-fry | 00:10 | 4 | Spoonful in front of presenter with burnt-in text. Rinsed chicken, onions in pan, glossy sauce and serving/eating stills follow the method. |
| Chickpea curry | 00:40 | 1 | Finished curry with yogurt and overlaid text. The step picture shows the aromatics stage. |
| Curau | 00:10 | 2 | Finished curau. Step pictures show adding ingredients to the blender and cooking the mixture. |
| Egg | Thumbnail | 0 | Landscape thumbnail centers on the presenter with side panels; it is a poor dish cover. |
| Strawberry | 00:20 | 1 | Presenter with a partially eaten strawberry. The picture shows a dipped berry and the jar, not the claimed pouring action. |
| Pastry | 00:20 | 1 | Finished sticks. The picture shows piping chocolate; the proposed rolling still was not saved and shows the finished snack. |
| Fettuccine | 00:20 | 2 | Finished pasta with sliced chicken. The step pictures show the pan with aromatics and the finished pasta from the intro; neither verifies onions, and the intro still does not show the actual mixing stage. |

### Import resources

Rows are in run order. VRAM is the sampled total peak and the importer run’s rise above its
starting sample, rather than an isolated GPU allocation. RAM is the importer process and
largest subprocess high-water marks reported by the CLI; the initial batch reused one process.
Stored images include the Mealie cover variants and step assets.

| Video ID | Time (s) | VRAM peak / rise (GiB) | RAM importer / subprocess (MiB) | Temp peak (MiB) | Stored images (bytes) |
|---|---:|---:|---:|---:|---:|
| `Xl_hwp62mdA` | 108.8 | 12.26 / +8.28 | 52.7 / 288.4 | 8.3 | 134,678 |
| `lxt-mNouhSM` | 28.8 | 12.26 / +9.46 | 56.1 / 288.4 | 6.7 | 77,872 |
| `K8nXED9LfmA` | 32.5 | 12.19 / +9.28 | 149.1 / 289.2 | 16.2 | 46,216 |
| `kL8VwzRQDVg` | 24.5 | 12.24 / +9.37 | 149.1 / 289.4 | 7.1 | 47,090 |
| `YhpTPuN16MQ` (pilot) | 27.3 | 12.23 / +9.33 | 149.1 / 289.4 | 7.1 | 137,062 |
| `nEvrPn18Aas` | 19.4 | 12.23 / +9.39 | 149.1 / 289.8 | 5.0 | 56,298 |
| `5hOnPVx-lnw` | 18.8 | 12.10 / +9.35 | 171.7 / 290.1 | 14.6 | 34,074 |
| `-N0BW1taFD0` (pilot) | 38.4 | 12.07 / +9.30 | 171.7 / 290.1 | 16.0 | 205,056 |
| `x-RcY7Z9aio` | 15.9 | 12.05 / +9.34 | 45.6 / 289.4 | 3.1 | 22,414 |
| `gv_CPqTrlaY` | 21.3 | 12.00 / +8.14 | 46.0 / 288.5 | 3.1 | 84,586 |

The Portuguese banana cake pilot (`YhpTPuN16MQ`, 60 s, 6 frames / 22 scene hits) duplicated
the narrated-plus-description category. The kingfish pilot (`-N0BW1taFD0`, 182 s, 19 / 13)
had a complete uploader recipe with `is_pinned=false` in yt-dlp despite the title calling it
pinned; the video also narrates the recipe, so it was unsuitable for the comment-only slot.
Whisper returned no speech for that pilot despite 43 automatic caption lines; the published
draft generalized the fish to “meat” and mistook coconut for salt. Neither pilot enters the
accuracy totals.

Follow-ups: creator comments (`recipe-822.2`), short-video sampling (`recipe-822.4`), portrait
detail (`recipe-822.5`), packed ingredient lines (`recipe-822.6`), and unsupported inferences
(`recipe-822.7`), and the Kingfish no-speech result (`recipe-822.8`). Link/picture and
substitution evidence is appended to the existing `recipe-d81.7` and `recipe-d81.8`.

## YouTube creator comment probe (2026-12-02, recipe-822.2)

**Result:** Four requests and a median of 1.67 s per video recovered the known
comment-only recipe with the cheapest tested profile. The fettuccine recipe and
a links-only V1 comment were the only uploader comments returned at any depth.
PT1's pin was not uploader-authored. See [ADR 0009](decisions/0009-creator-comments-as-evidence.md).

### Method and cost

Tested the eight Shorts above and long-panel V1 (`-Hay0V7JaqE`), V2 (`IrYmAtIYV-0`) and
PT1 (`bZOWHzZFdRE`) with anonymous yt-dlp 2026.11.23. Each cell represents one fresh
process, sequential, on the same connection. No GPU, media, cookies, yt-dlp config
or disk cache. Common flags:

```text
--ignore-config --no-cache-dir --js-runtimes node --no-playlist --skip-download
--socket-timeout 8 --extractor-retries 0 --ignore-no-formats-error -J
```

For comment runs, add `--write-comments` and
`--extractor-args 'youtube:max_comments=N,all,0,0,1;comment_sort=top;player_client=web;player_skip=configs,js'`.
The no-comments control used the same `web` client and skip settings without the
comment flags. The API-only variant adds `webpage` to `player_skip`; it retains the
initial-data and player requests. A harness counted yt-dlp request-dispatch calls
(including failed calls, not individual redirects/internal HTTP hops) and measured
wall time including process startup. It held stdout/stderr in memory and reported
only counts, status categories and uploader comment structure.

Cells are **seconds / requests / top-level rows returned**. A dash means no lookup,
not zero comments on the video.

| Video | Control | Cap 1 | Cap 5 | Cap 20 | Cap 40 | API-only cap 5 |
|---|---:|---:|---:|---:|---:|---:|
| Soup | 1.84 / 3 / — | 2.30 / 5 / 1 | 2.36 / 5 / 5 | 2.09 / 5 / 20 | 3.40 / 6 / 40 | 1.85 / 4 / 5 |
| Stir-fry | 1.87 / 3 / — | 2.03 / 5 / 1 | 2.14 / 5 / 5 | 2.03 / 5 / 16 | 2.05 / 5 / 16 | 1.50 / 4 / 5 |
| Curry | 2.07 / 3 / — | 2.03 / 5 / 1 | 2.21 / 5 / 5 | 2.02 / 5 / 20 | 2.40 / 6 / 21 | 1.59 / 4 / 5 |
| Curau | 2.08 / 3 / — | 2.07 / 5 / 1 | 2.19 / 5 / 5 | 2.10 / 5 / 20 | 2.31 / 6 / 40 | 1.74 / 4 / 5 |
| Egg | 1.76 / 3 / — | 2.34 / 5 / 1 | 2.28 / 5 / 5 | 2.26 / 5 / 20 | 3.12 / 6 / 40 | 1.95 / 4 / 5 |
| Strawberry | 1.75 / 3 / — | 2.00 / 5 / 1 | 2.12 / 5 / 5 | 1.96 / 5 / 11 | 2.07 / 5 / 11 | 1.67 / 4 / 5 |
| Pastry | 1.73 / 3 / — | 2.20 / 5 / 1 | 2.03 / 5 / 5 | 2.24 / 5 / 20 | 2.08 / 6 / 28 | 1.55 / 4 / 5 |
| Fettuccine | 1.78 / 3 / — | 2.10 / 5 / 1 | 1.90 / 5 / 5 | 1.99 / 5 / 18 | 2.11 / 5 / 18 | 1.71 / 4 / 5 |
| V1 | 1.75 / 3 / — | 2.15 / 5 / 1 | 2.15 / 5 / 5 | 2.21 / 5 / 20 | 2.17 / 6 / 25 | 1.49 / 4 / 5 |
| V2 | 1.76 / 3 / — | 2.36 / 5 / 1 | 2.29 / 5 / 5 | 2.04 / 5 / 20 | 2.32 / 6 / 40 | 1.66 / 4 / 5 |
| PT1 | 1.78 / 3 / — | 2.54 / 5 / 1 | 2.50 / 5 / 5 | 2.47 / 5 / 20 | 2.96 / 6 / 40 | 2.04 / 4 / 5 |
| Median time | 1.78 | 2.15 | 2.19 | 2.09 | 2.31 | 1.67 |

Caps 1, 5 and 20 each added two `/youtubei/v1/next` continuations to the control:
one for the comments header and one for the top-sorted page. Cap 40 fetched an
extra page on 8/11 videos and found no additional uploader comments. API-only
cap 5 was 1.49–2.04 s with one player call, one initial-data call and two comment
continuations per video. Those four calls are all additional when the profile
runs separately from required importer metadata. Cap 1 would return fewer viewer
rows but did not save a comment request. This is a small, single-day panel;
wall-time differences between caps on the same page do not establish a speed ranking.

### Fields, authorship and recovery

- At every cap, all 645 returned rows (repeated across runs) had non-null `is_pinned`,
  `author_is_uploader`, `author_id`, `text`, `timestamp` and `parent`; all were
  `parent="root"`. `timestamp` is a Unix time parsed by yt-dlp from a display date
  or relative time. It may be approximate or missing on other responses and has no
  relation to the video timeline.
- Top-level `uploader_id` and `channel_id` were available on all videos. The two
  `author_is_uploader=true` rows per run matched their video's `channel_id`; no comment
  `author_id` matched `uploader_id`. The three first-position pins per run were
  Fettuccine and V1 (uploader-authored) and PT1 (other author). No other uploader
  comment appeared through cap 40.
- Fettuccine: pinned rank 1, 2,029 characters, 28 lines (24 nonblank); ingredient
  and method headings, 12 lines matching quantity/unit markers, eight numbered steps,
  no URLs; 800 estimated text tokens before prompt wrapping. This is the known full
  measured recipe; recovered in all five comment trials (1/1 known recipe on the
  panel). V1: pinned rank 1, 347 characters, five lines with URLs, no ingredient or
  method list; 161 estimated text tokens. No linked content was fetched.
- No full enumeration or ground truth for unpinned comments outside the returned
  pages: absence in this probe does not show that they do not exist. The earlier
  unpinned Kingfish pilot is outside this panel. These trials measured retrieval,
  not whether synthesis produces a better draft with the comment.

### Failures and interpretation

- A preliminary default-client check on Fettuccine failed both without comments
  (2.24 s, six requests) and with cap 20 (2.14 s, six requests); the watch
  request returned HTTP 429 and yt-dlp reported a bot check before any comment
  continuation or usable JSON. Thus an ordinary metadata failure cannot be taken
  as evidence that the video has no comments.
- The web-only profile with the watch page enabled had one watch HTTP 429 per
  video per run; yt-dlp continued via the API. No comment continuation failed.
  API-only cap 5 omitted that request and saw no 429 or bot check. All bounded
  comment runs yielded lists (11/11 per profile/cap); the no-formats diagnostic
  was expected for a query that deliberately does not require playable media.
- No disabled comments, age/region gate, 403, timeout or comment-extractor
  failure observed in this panel. In the installed extractor, disabled comments
  can produce `comments: null`; an unavailable or interrupted extraction may
  also leave the field absent or fail the command. Do not retry through access
  gates, diagnose those outcomes as empty recipe evidence rather than a failed
  import, or forward raw diagnostics. Failure handling was verified with mocks;
  these cases were not observed in the live probe.

## Recipe reply cap and single-recipe headroom (2026-12-02–03, recipe-i8j.62)

[4 Ways to Make Delish Japanese Omelette Rice a.k.a OMURICE](https://youtu.be/8U61eUoPHFU), 998 s,
hit the 4,096-token recipe reply cap in the owner's import after 136.9 s. The yt-dlp metadata gave these
chapters, and the YouTube description had a matching ingredient block for each recipe. The description
included servings and quantities but no method; it linked to an external recipe page that was not used.

| Chapter | Video range (s) | Ingredient lines in description |
|---|---:|---:|
| Intro | 0–4 | — |
| Authentic Omurice | 4–242 | 17 |
| Omurice with Starchy Sauce | 242–489 | 18 |
| Omurice with Hayashi Sauce | 489–778 | 16 |
| Omurice with Meat Sauce | 778–998 | 21 |

### Setup

The managed `local-ai` Ollama 0.40.18 engine was already running, with no model resident, before the
test. The probes used the importer at `03b543c`, `gemma4:12b`, the shared GPU lock, a 32,768-token
context, seed 42, temperature 0 and thinking disabled. Production stage functions fetched the video,
obtained the Whisper transcript (233 lines) and optional YouTube automatic captions (341 lines), and
extracted 60 frames in 30.8 s total. All runs stopped before publication, and the same frame
observations were reused for the synthesis-only replays. VRAM measurements are total AMD VRAM
including desktop allocations, sampled every 100 ms.

### Reproduction

The unmodified synthesis path reproduced the exact error. Ollama reported 9,181 prompt tokens (the
importer's estimate was 13,032), 4,096 generated tokens and `done_reason=length`. This was the reply cap,
not the context limit. The raw JSON stopped at the start of another ingredient object, after **51 complete
ingredient rows and zero steps**: 18 authentic, 19 starchy sauce, and 14 Hayashi (through the roux,
before the omelet). It had not reached meat sauce. No exact ingredient objects repeated. The rows progress
through the source's named components and amounts, so this is a genuinely long answer. Repeated ingredients
in different components or variants are evidence, and a repetition detector should not cut them off.
Synthesis took 84.5 s (29.6 s for the recipe call), or about 115.3 s including the recorded preparation.

### Larger cap, same prompt

At 8,192 reply tokens, the exact same prompt still hit `length`. It returned all four ingredient groups
(77 complete rows) but only 45 complete steps (16 / 12 / 14 / 3), stopping partway through a meat sauce
step. There were no exact repeated ingredient objects or step texts. The recipe call took 58.9 s
from an unloaded model. Peak total VRAM was 12.31 GiB (idle 2.96 GiB); the baseline peaked at 12.33 GiB
(idle 2.97 GiB, including frame analysis). Runtime logs showed all 49 main-model layers and 5 draft-model
layers offloaded to the GPU.

At a 12,288-token cap the same 9,181-token prompt stopped normally after 8,882 reply tokens.
The draft validated with 77 ingredient rows and 54 steps across all four variants (16 / 12 / 14 / 12),
46 step links and 54 step images. The recipe call took 63.7 s, or 67.7 s with caption checking
and validation. Peak total VRAM was 12.33 GiB (12.24 GiB at replay start), consistent with the runs
at the same context size. This establishes that a larger reserve can complete the reply for this
prompt; it does not establish a safe universal reserve or that the merged draft captures as much
detail as the chapter runs.

As a lower-cost experiment, prompting for one-line JSON and concise step text at the original 4,096 cap
still produced indented JSON and stopped after 50 complete ingredients and no steps (32.0 s, 9,208 prompt
tokens, 12.29 GiB peak). A prompt explicitly asking for all four variations and concise instructions
also hit the 8,192 cap (59.3 s, 9,236 prompt tokens). Neither prompt change fixed this case.
Four manually matched chapter/description slices each validated at 4,096 tokens; the measurements and
publication design are recorded on the deferred multi-recipe feature, `recipe-d81.12`.

### Single-recipe headroom

The standard synthesis path stopped normally and passed recipe validation on V1 and the three long
single-recipe panel videos from §6. Counts below are Ollama's counts for the recipe call; times exclude
frame analysis and caption checking.

| Video | Duration (s) | Input used / left (28,672) | Reply used / left (4,096) | Ingredients / steps | Recipe call (s) |
|---|---:|---:|---:|---:|---:|
| V1 — [pork and cabbage marinade](https://youtu.be/-Hay0V7JaqE) | 564 | 8,269 / 20,403 | 2,650 / 1,446 | 20 / 20 | 21.4 |
| L1 — [carrot pecan cake](https://youtu.be/ou3zj0R0Gus) | 1,466 | 12,243 / 16,429 | 3,145 / 951 | 22 / 19 | 27.6 |
| L2 — [croissants](https://youtu.be/vpwY3nmLLaA) | 1,796 | 14,016 / 14,656 | 1,910 / 2,186 | 7 / 22 | 20.5 |
| L3 — [beef Wellington](https://youtu.be/48w9kcBfrVA) | 2,323 | 21,170 / 7,502 | 3,905 / 191 | 26 / 35 | 37.8 |

The V1 baseline and exact-prompt replays at 4,096 and 8,192 returned byte-identical raw recipe
JSON and validated recipes. Both replays took 23.7–23.8 s for the recipe call; peak total VRAM was
12.30 and 12.36 GiB respectively. This is one control with ample headroom at both caps.

The prior L3 exact-budget experiment (§6) returned 3,905 and 4,004 reply tokens with the same
reported 21,170-token prompt in the baseline and probe paths. That left only 191 and 92 reply tokens
respectively, despite 7,502 input tokens remaining. Input headroom and reply headroom are separate
constraints; repeat counts can vary, so a successful run close to the reply cap does not guarantee
future success.

### Input budget trade-off

At `num_ctx=32768`, the current 4,096-token reply allows 28,672 prompt tokens. An 8,192-token reserve
leaves **24,576** (14.3% less); a 12,288-token reserve leaves **20,480** (28.6% less). These are
per-request reserves inside the same context. Increasing `num_ctx` to preserve the original input
budget would be a separate test of VRAM and GPU offload. For example, a universal 12,288-token
reserve would put L3's 21,170-token prompt 690 tokens over budget.

### Recommendation

Keep the 4,096-token reply cap and 28,672-token input budget. The reproduced failure was a genuine
multi-recipe reply whose length exceeded even 8,192 tokens. The single-recipe panel exposed tight
headroom on L3 but no failure, so it does not justify a general budget change or a loop detector.
Leave multi-recipe handling and any data-contract decision to `recipe-d81.12`.

If a single-recipe source later demonstrates a real cap failure, test a retry limited to that failure
instead of shrinking every recipe's input budget. For the identical prompt, use the actual prompt
count already returned with the capped reply; if the evidence changes, use the ADR 0007 one-token
probe when needed. A prompt larger than the retry budget cannot simply be resubmitted with the higher
reserve. Frame and caption checks can retain their current budgets. Any budget policy change would
need owner approval and corresponding ADR updates.

## Creator comments in synthesis (2026-12-03, recipe-822.3)

Ran the eight scored Shorts and the seven long videos through the same importer
stages for metadata, media, transcripts and frames. For each video, the no-comment
control and candidate used the same saved inputs and the same frame observations;
both ran real recipe synthesis, caption cross-checking where applicable, and
validation. Used `gemma4:12b` on the `local-ai` Ollama 0.40.18 Vulkan service
with the shared GPU lock and the existing 32,768-token context and 4,096-token
reply reserve. The six remaining long comparisons were restarted on the saved
inputs after the Ollama service went offline. No recipes were published.

The explicit Shorts URLs triggered eight lookups; only Fettuccine supplied an
eligible uploader comment. Each long video had a nonblank description and a
non-Shorts URL, so none triggered a lookup. This includes V1, whose uploader pin
in the earlier probe was promotional. The comparison scores changes against
the fresh controls; the earlier panel used separate observations.

| Short | Control ingredients / steps | Candidate ingredients / steps | Uploader comments supplied |
|---|---:|---:|---:|
| Soup | 24 / 21 | 24 / 21 | 0 |
| Stir-fry | 12 / 5 | 12 / 5 | 0 |
| Chickpea curry | 21 / 6 | 21 / 6 | 0 |
| Curau | 6 / 6 | 6 / 6 | 0 |
| Egg | 4 / 4 | 4 / 4 | 0 |
| Strawberry | 4 / 1 | 4 / 1 | 0 |
| Pastry | 2 / 3 | 2 / 3 | 0 |
| Fettuccine | 8 / 3 | 17 / 8 | 1 pinned, complete |

Fettuccine recovered all eight numbered actions in the correct order, including
searing and resting the chicken, browning the butter, and cooking the pasta in
milk and stock. It recorded 16 measured ingredient rows where the control had
none. The candidate separated butter used for searing from butter used for the
sauce and left the optional lemon unmeasured. There were no transcript links in
either draft; the candidate kept one image timestamp from the sent frames and
used no numbers from the comment as timestamps. The recipe prompt increased
from 1,562 to 2,228 tokens as counted by Ollama, including the complete
2,029-character comment and its prompt wrapper.

Ten measured rows still carry quantity-evidence warnings. The comment formats
several ingredient lines as a hyphen followed immediately by the amount, which
the validator reads as a negative number. The draft's quantities remain
positive; the warnings include both affected list entries and the portion of
butter taken from the method. A verbatim-quote prompt trial did not resolve the
warnings and combined the separate butter uses, so it was discarded. This
validator ambiguity is tracked in `recipe-822.9`.

| Long video | Control ingredients / steps | Candidate ingredients / steps |
|---|---:|---:|
| V1 | 20 / 20 | 20 / 20 |
| V2 | 15 / 10 | 15 / 10 |
| V3 | 10 / 5 | 10 / 5 |
| PT1 | 10 / 14 | 10 / 14 |
| PT2 | 16 / 15 | 16 / 15 |
| PT3 | 8 / 8 | 8 / 8 |
| PT4 | 12 / 15 | 12 / 15 |

All 14 comparisons without comments had identical recipe requests and identical
validated recipes, including ingredient rows, steps, timestamps and warnings.

The mocked suite passed all 1,308 tests on Python 3.14 and the supported minimum,
Python 3.12. Direct comparison with the pre-change code also confirmed identical
requests in no-comment runs with narration, captions and frames; frames alone;
and narration alone.

## Denser sampling for videos up to one minute (2026-12-03, recipe-822.4)

Compared the 10-second grid with a duration-based grid on the same eight
Shorts and seven long videos as the creator-comment replay. For inputs up to
and including 60 seconds, the candidate used the greater of 2 seconds and
duration divided by 16. The FFmpeg duration adjustment and configured frame cap
still applied. The target of 16 controls spacing; the actual video duration
can yield an extra endpoint frame. Inputs above 60 seconds kept the 10-second grid.

Each pair used the same downloaded media, metadata, primary transcript,
captions, and eligible creator-comment excerpts. The replay used `gemma4:12b`
with seed 42 on local Ollama 0.40.18, under the importer's shared GPU lock.
Both sides ran recipe synthesis and validation. In the seven long comparisons,
candidate frame-analysis replies were reused only after the encoded requests
matched byte for byte. The recipe and caption check ran normally. Timings
measure Ollama calls in the named stage, excluding GPU-lock waits and media
preparation; initial model loading can affect the first call. Nothing was
published.

| Short | Frames | Frame analysis (s) | Recipe generation (s) | Recipe input tokens | Ingredients/steps | Timeline links/step images |
|---|---:|---:|---:|---:|---:|---:|
| Pastry | 3 → 13 | 5.51 → 13.16 | 4.02 → 4.74 | 1,584 → 1,922 | 2/3 → 2/6 | 2/2 → 6/6 |
| Strawberry | 3 → 14 | 5.53 → 13.66 | 3.98 → 4.00 | 1,596 → 1,973 | 4/1 → 3/2 | 0/1 → 0/2 |
| Fettuccine | 3 → 11 | 5.49 → 11.51 | 12.98 → 12.81 | 2,228 → 2,518 | 17/8 → 16/8 | 0/1 → 0/6 |
| Stir-fry | 6 → 17 | 7.42 → 16.67 | 10.81 → 10.72 | 2,438 → 2,988 | 12/5 → 12/5 | 5/4 → 5/5 |
| Chickpea curry | 5 → 16 | 7.33 → 17.05 | 13.63 → 13.68 | 2,257 → 2,808 | 21/6 → 21/6 | 1/1 → 1/6 |
| Curau | 6 → 16 | 7.14 → 17.34 | 6.97 → 7.15 | 2,319 → 2,732 | 6/6 → 6/6 | 6/2 → 6/5 |
| Egg | 4 → 16 | 5.83 → 17.73 | 4.61 → 5.07 | 1,615 → 2,072 | 4/4 → 4/6 | 4/0 → 6/3 |
| Soup (94 s) | 10 → 10 | 10.85 → 10.85 | 19.87 → 19.90 | 2,666 → 2,666 | 24/21 → 24/21 | 21/6 → 21/6 |

Values are control → candidate. Ollama reported the input token counts. The
seven denser runs added 6.0–11.9 seconds of frame analysis (median 9.3 s) and
changed recipe generation time by less than a second. Their recipe input
peaked at 2,988 tokens against the 28,672-token input budget, with the
4,096-token reply reserve unchanged. The additional frames recovered useful
actions and step images at that cost, so the importer uses the denser grid
for videos up to one minute.

- **Pastry:** The 2-second grid captured the 30-second microwave overlay (4 s),
  cutting (8 s), rolling (12–14 s) and the 180 °C air-fryer overlay (16–18 s).
  The model read the air-fryer instruction and recovered melting, shaping and
  loading the basket with appropriate links. It still missed the microwave
  time and the separate cutting step even though both were visible.
- **Strawberry:** The torch and flame were visible at 12 s but the frame
  analysis missed them, and the draft still omitted torching. It described
  combining the berry with the topping instead of pouring cream, but mistook
  marshmallow fluff for yogurt and retained the unsupported wine.
- **Fettuccine:** The new frames showed searing (8 s) and slicing (18 s), and
  the draft illustrated both. The brief addition of pasta at 13 s still fell
  between samples; the milk/stock/pasta step used a 12 s image of the liquid
  being added, with pasta visible at 14 s. The comment preserved all eight
  steps and both butter allocations in the instructions; the ingredient list
  combined the two butter rows into one 5 tbsp row.
- **Stir-fry and chickpea curry:** Ingredient names, amounts, and step content
  held steady. Stir-fry gained an image for mixing the sauce; chickpea curry
  gained five step images, including adding the chickpeas and serving.
- **Curau:** Retained six ingredients and six actions, and gained three step
  images, including straining and serving.
- **Egg:** The frames show peeling (7 s), refrigerating (21 s), and mixing the
  contents of the bag (23 s). The draft gained two steps and clarified what to
  do with the sealed bag. The peeling and mixing links used their own frame
  times, which were not transcript markers; see the `recipe-822.10` replay.
- **Soup:** This 94-second Short kept the original grid. The frame, recipe and
  caption-check request bodies and the validated recipe were identical.

The long-video comparison reports measured frame-analysis time from the
control, since the candidate reused those replies. Recipe generation ran on
both sides.

| Long video | Frames | Frame analysis, control (s) | Recipe generation (s) | Recipe input tokens | Ingredients/steps | Timeline links/step images |
|---|---:|---:|---:|---:|---:|---:|
| V1 | 57 | 55.78 | 21.37 → 23.42 | 8,269 | 20/20 | 20/18 |
| V2 | 60 | 60.46 | 16.33 → 18.39 | 8,527 | 15/10 | 10/10 |
| V3 | 10 | 12.73 | 9.81 → 11.90 | 2,669 | 10/5 | 4/4 |
| PT1 | 53 | 51.71 | 13.86 → 15.93 | 7,172 | 10/14 | 14/13 |
| PT2 | 60 | 56.53 | 17.65 → 19.70 | 6,251 | 16/15 | 15/15 |
| PT3 | 27 | 30.79 | 9.81 → 11.94 | 3,849 | 8/8 | 8/2 |
| PT4 | 31 | 30.48 | 12.58 → 14.66 | 3,163 | 12/15 | 15/15 |

All seven long videos had byte-identical frame, recipe and caption-check
request bodies where applicable, and identical validated recipes. Candidate
recipe timings include reloading the recipe model after the cached frame
replay, so the timing difference does not measure a change to the long path.
The replay checked every `analysing the frames, batch k of m` progress update
on both sides. The full suite passed 1,324 tests on Python 3.14 and 3.12.

## Attached ingredient bullets in quantity evidence (2026-12-03, recipe-822.9)

The quantity evidence check treats a dash attached to an amount as a bullet
when the row is shaped like an ingredient list. The original source and
recipe text stay unchanged, and the same amount, range and unit checks
still apply.

The Fettuccine replay inputs had been removed. On a synthetic reconstruction
of seven attached-bullet ingredient rows and one paraphrased butter instruction,
quantity-evidence warnings fell from 8 to 1. The remaining warning correctly
flags the paraphrased instruction because it does not match the source wording.

## Frame links on narrated steps (2026-12-03, recipe-822.10)

In the seed-42 replay, Egg's 7 s peeling and 23 s mixing links matched their
step images, which show the actions. Neither time was a transcript marker,
and the speech at those times does not describe the actions. This is why the
own-frame exception from `recipe-i8j.47` also applies to narrated videos: the
link jumps to the visible action when the narration does not describe it.

Across the eight Shorts and seven long videos, no transcript link pointed
to unrelated speech. Requiring exact transcript markers on narrated videos
would remove three correct visual links: Egg at 7 s and 23 s and PT1's glaze
pour at 06:00. That variant was not adopted.

## Whisper model verification cost (2026-12-03, recipe-i8j.61)

On the main computer (Python 3.14.8), timed verification alone for the two
existing pinned model files (875,073,173 bytes total). Each run used a fresh
process and timed `unverified_whisper_models()` after imports, exercising the
same full SHA-256 checks used before transcription. For each cold run, file-local
`POSIX_FADV_DONTNEED` on read-only descriptors evicted the model pages, and
`fincore` confirmed zero resident pages for both files. The following warm
run had both files fully resident. Both hashes passed in all six runs.

| Page cache | Run 1 (s) | Run 2 (s) | Run 3 (s) | Median (s) |
|---|---:|---:|---:|---:|
| Cold | 0.3771 | 0.3712 | 0.3810 | 0.3771 |
| Warm | 0.3374 | 0.3318 | 0.3322 | 0.3322 |

Both timings are below the thresholds for an optimization (about 3 s cold
and 1 s warm). Full verification stays in place on every import that needs
Whisper, so there is no separate after timing.

## Kingfish Short: speech found, language uncertain (2026-12-03, recipe-822.8)

Replayed Kingfish (`-N0BW1taFD0`) and the music-only chocolate pastry sticks
control (`x-RcY7Z9aio`) with the importer's metadata, video, caption, WAV and
Whisper functions in throwaway directories. Used yt-dlp 2026.11.23,
FFmpeg n9.0.2 and whisper.cpp 1.9.5-dev with the pinned turbo and Silero
models. All Whisper runs held the shared GPU lock; no synthesis or publication.

Both downloads had stereo AAC at 44.1 kHz; the importer converted the first
audio stream to 16 kHz mono PCM s16le. FFmpeg `volumedetect` reported:

| Short | Audio duration | Source mean / peak (dBFS) | WAV mean / peak (dBFS) |
|---|---:|---:|---:|
| Kingfish | 182.44 s | −25.9 / 0.0 | −26.8 / −1.7 |
| Pastry sticks | 24.50 s | −16.8 / −2.1 | −18.0 / −2.9 |

Kingfish has narration over music. Its `mr` metadata matched the `mr-orig`
track, which contained 43 parsed lines spanning 0–181.99 s, including mixed
speech/music cues. These overlapping cues establish the spread of narration
but do not separate voice from music or measure their relative levels. The
left and right channel means were −24.7 and −27.5 dBFS; the modest average
loss on downmix and successful decoding of the same mono WAV argue against
phase cancellation or insufficient overall level as the cause of the empty
transcript. The control had no metadata language or selected original track.

| Kingfish language probe | First 30 s: VAD count / retained / language (p) | Center 30 s: VAD count / retained / language (p) |
|---|---|---|
| Production VAD (0.50) | 11 / 27.66 s / `en` (0.122) | 7 / 15.29 s / `gu` (0.140) |
| VAD 0.35 | 8 / 28.29 s / `gu` (0.151) | 7 / 15.61 s / `gu` (0.132) |
| VAD 0.25 | 7 / 28.92 s / `en` (0.123) | 5 / 16.40 s / `hi` (0.159) |
| No VAD | full window / `gu` (0.137) | full window / `gu` (0.160) |

**Cause:** Both production windows contained Silero speech segments, but
neither Whisper language guess met the 0.60 confidence gate. The importer
returned no speech with a language-disagreement warning before requesting a
full decode. The underlying low language scores persisted without VAD; the
replay does not isolate why the model was uncertain.

Forcing `-l mr` with default VAD on the full WAV kept 46 VAD segments
(106.14 s; the detector's estimate, not a voice/music split) and produced
12 text segments at 0.07–180.07 s, including fish preparation and a
marinade instruction. Some timings were broad: one segment covered
31.34–89.00 s. Forcing `mr` without VAD produced 20 text segments at
0–180.08 s and also recovered recipe narration. At VAD thresholds 0.35 and
0.25 the forced decodes kept 37 segments (109.24 s) and 33 segments
(114.99 s), producing 7 and 13 text segments respectively. Lowering VAD
alone never got language selection past the gate.

The control returned no speech in production: VAD found zero segments in
both windows (the entire clip in each), and also found zero in full-track
probes at all three thresholds. Bypassing VAD guessed `en` (0.537) and a
forced full decode with automatic language emitted one `*music*` segment,
which the current parser counts as text.

**Owner decision (recipe-822.11):** The smallest viable recovery is one
decode with unchanged VAD and the metadata language, limited to
VAD-positive audio with no confident language window and non-empty
original captions matching a supported metadata language. Captions would
only help decide whether to try; the transcript would remain Whisper and
ADR 0005 / `recipe-cs7.36` would still reserve caption substitution for
Whisper unavailability. Bypassing the language gate can admit incidental
speech, music or a wrong metadata language, and recovered text can have
imprecise timestamps. The pastry control, with neither VAD speech nor
caption text, does not cover those risks. Disabling VAD adds false-text
risk without solving language detection; whole-track normalisation would
also boost the music and has no demonstrated benefit here. No importer
change was made.

## Separate ingredients on a shared description line (2026-12-03, recipe-822.6)

The seed-42 stir-fry replay (`lxt-mNouhSM`, `gemma4:12b`, existing `local-ai`
Ollama service under the shared GPU lock) received this exact description line:

```text
400g/ 14 oz broccoli florets, broken/cut into small bite size pieces (2 medium heads, ~5 cups) COOKED (steam/boil), 1 1/4 cups water
```

| Draft ingredient | Quantity / unit | `originalText` |
|---|---|---|
| chicken breast | 500 g | `500g/1 lb breast, thinly sliced (or boneless thigh - no need to tenderise)` |
| baking soda | 1.5 tsp | `1 1/2 tsp baking soda (bi-carb)` |
| cornflour | 2 tbsp | `2 tbsp cornflour/cornstarch` |
| soy sauce | 3 tbsp | `3 tbsp soy sauce, all purpose or light (not dark soy)` |
| Chinese cooking wine | 1.5 tbsp | `1 1/2 tbsp Chinese cooking wine or Mirin*` |
| oyster sauce | 3 tbsp | `3 tbsp oyster sauce (sub Vegetarian Oyster Sauce)` |
| sesame oil | 2 tsp | `2 tsp sesame oil` |
| white pepper | null | `Dash of white pepper (sub black)` |
| oil | 2 tbsp | `2 tbsp oil (peanut, canola)` |
| onion | 0.5 (no unit) | `1/2 onion sliced` |
| garlic | 2 clove | `2 garlic cloves, finely minced` |
| broccoli florets | 400 g | Full description line quoted above |

Baseline validation preserved all 12 draft rows. The model had already split
the sesame oil/pepper and onion/garlic lines, but omitted a water row even
though step 4 (34 s) says “Add broccoli, water and Sauce.” The full source
quote plus the explicit addition supported a deterministic recovery. On the
same saved draft, the new validator adds `water` (1.25 `cup`, `Stir Fry`,
`originalText: "1 1/4 cups water"`) after broccoli. The 12 existing rows, all
five steps and the white-pepper warning are unchanged. The offline Mealie
payload contains separate 400 g broccoli and 1¼ cup water shopping rows,
both named in step 4.

The validator only recovers a final comma-separated, measured item from a
complete quoted line when an `Add` instruction lists that item separately and
the draft doesn't already represent it. Requiring both signals avoids
guessing from conversions, alternatives, or preparation notes. This does not
parse general ingredient lists or infer ingredients when the draft quotes
only part of the source line. The synthesis prompt and requests are unchanged.

For the panel comparison, each seed-42 draft was saved once, then validated
with recovery disabled and enabled against the same sent evidence. On the
eight Shorts, the sole change was the stir-fry water row (88 → 89 ingredients
in total); all 60 steps and all warnings were identical. The fettuccine
conversion remained one row. The curry draft's pre-existing split of
“coconut oil or ghee” into two required rows remained unchanged
(`recipe-d81.8`). All seven long-video recipes were identical across
validators, with 91 ingredient rows, 87 steps and 27 warnings in total.

The full suite passed on Python 3.14.8 and 3.12.16 (1,448 tests each).

## Unsupported inferences in sparse Shorts (2026-12-03, recipe-822.7)

Recreated the source inputs and ran the current frame and recipe stages with
`gemma4:12b`, seed 42, and the shared GPU lock. Inspected both the sent evidence
and the draft, before validation. No recipes were published.

- **Strawberry (`5hOnPVx-lnw`):** The title and its hashtags name strawberries;
  the description is empty, no creator comment was supplied, and the English
  transcript has four short lines with reactions and a baked Alaska comparison,
  no wine or yogurt. In the actual opening frame the presenter holds a
  strawberry and a fork; frame analysis instead reported a glass of white wine
  at 0 s. At 2–10 s it repeatedly called the topping yogurt; at 2 s it also said
  that the partially obscured label appeared to be in another script or
  language. The jar actually reads “Marshmallow Fluff” in mirrored English.
  The presenter dips the strawberry in the jar and torches the coating
  (the flame is visible in the 10–12 s frames). The frame descriptions missed
  the torch and misidentified the fork as a spoon. Synthesis kept strawberry,
  yogurt and white wine with null amounts and null `originalText`, then wrote
  two steps to scoop and combine yogurt. Neither the old mint nor the
  cream-pouring step recurred. The validator kept all rows and steps; its
  quantity warnings do not question ingredient identity.
- **Fettuccine (`gv_CPqTrlaY`):** Frame analysis still called the 10 s frame
  “sautéing sliced onions and garlic” and repeatedly named “cream sauce.”
  The recipe used the pinned creator comment and kept 16 rows and all eight
  ordered actions. The garlic step contains no onion, and milk, stock, heavy
  cream and Parmesan are named separately instead of a premade cream sauce.
  The comment resolves the frame-only guesses in this example.

An ingredient-name check against the sent evidence would accept both
Strawberry errors: the evidence already contains those names. Checking against
text alone, or requiring `originalText`, would also flag real ingredients
that are only identifiable on screen. Checking the finished method would
miss yogurt, which the draft uses in both steps. None of these checks can
tell that the visual labels are wrong.

Single-sentence prompt trials on the same Strawberry input:

| Trial | Ingredient rows | Steps | Result against the footage |
|---|---|---:|---|
| Current | Strawberry, yogurt, white wine | 2 | Correct fruit and rough dipping action; wrong topping and wine; no torch |
| Require a clearly identified visual ingredient shown being used | Strawberry, yogurt | 2 | Removed wine, but still called the topping yogurt in the list and both steps |
| Ask frame analysis to read mirrored labels, name only foods visibly used, and describe tools at work | Strawberry, yogurt, mint | 2 | Still reported wine at 0 s, still called the topping yogurt, and introduced mint at 10 s; no torch |
| Omit visually held items and flag unreadable packaging explicitly | Not published | 0 | Draft rejected by the existing no-steps check; lost even the partial dipping action |

Neither source matching nor the prompt trials met the acceptance criteria. The
importer and prompts are unchanged. Revalidating the eight saved Shorts
controls produced identical recipes:

| Short | Ingredient rows | Steps | Warnings |
|---|---:|---:|---:|
| Soup | 24 | 21 | 20 |
| Stir-fry | 13 | 5 | 1 |
| Chickpea curry | 21 | 6 | 3 |
| Curau | 6 | 6 | 3 |
| Egg | 4 | 6 | 5 |
| Strawberry | 3 | 2 | 4 |
| Pastry | 2 | 6 | 2 |
| Fettuccine | 16 | 8 | 3 |

The seven-long replay was skipped because no publication behavior changed.
The full suite, including the pinned narrated prompt check, passed on
Python 3.14.8 and 3.12.16 (1,448 tests each).

The owner chose to keep automatic import and investigate better frame reading.

### Reading the existing frames

**Source check.** Strawberry (`5hOnPVx-lnw`, 27 s) has an empty description, no eligible creator comment,
and four short spoken reactions. The existing two-second grid yields 14 frames. At 00:00 the presenter
holds a strawberry and a fork; the torch is resting on the counter. The selfie footage mirrors the
jar label, while the added intro overlay reads normally. At 00:02–00:10 the jar reads
*Marshmallow Fluff / American Marshmallow Spread* when flipped. Around 00:10 the fork holds the
coated strawberry (the green part is the strawberry's top); at 00:12 the blue kitchen-torch flame and
browning are already visible in a sampled frame. The footage supports coating the strawberry with
marshmallow spread and torching the coating. It does not show pouring a dairy topping or adding mint,
kiwi, a separate meringue, or alcohol. Denser sampling would not fix the illustrated label/identity errors.

**Replay.** Fresh public media through the importer retrieval, Whisper/caption selection, frame extraction,
synthesis and draft validation paths at `a5b9b73`; no Mealie publishing. Ollama 0.40.18, `gemma4:12b`,
seed 42, normal 32,768 context and 4,096 initial output cap. Inputs (including frames and actual PTS) were
held fixed across variants. Only the vision input changed: six frames as-is (baseline), six horizontally
reversed (`flip`), two as-is (`pair`), and two horizontally reversed (`flip+pair`). Flipped copies were
for inference only, leaving source timestamps and original images available for evidence and publishing.
This tests whether the model reads the same content better before considering a mirror detector or a new
dependency. A scratch gate applied only to clips at most 60 s with blank description, zero eligible
creator comments, and at most four primary transcript segments. No video ID, label, timestamp, or
food-specific word entered the gate or model prompt.

**CPU OCR.** Tesseract English sparse-text mode (`--psm 11`) on the full-size sampled images at
00:02, 00:04, 00:06, 00:08, 00:10 and 00:12 recovered neither “Marshmallow” nor “Fluff” in either
orientation. This is a full-frame test; it says nothing about localized OCR with a label detector or a
different OCR model.

**Strawberry results** (counts after validation; time includes synthesis/model load and unload, not
retrieval, transcription or discovery):

| Frame input | Rows / steps / warnings | Inference requests | Reading and recipe result |
|---|---:|---:|---|
| Current, six originals | 3 / 4 / 3 | 5 | 20.0 s. Frame stage calls the held fork a glass of champagne at 0 s, the spread yogurt at 2–10 s, and the strawberry top mint. Recipe keeps strawberry, yogurt and mint, misses coating, invents plating and topping, and correctly torches at 12 s. No alcohol row. |
| Six flipped | 4 / 3 / 6 | 5 | 21.5 s. Reads the correct jar label at 2–10 s and sees the torch. Still calls the fork champagne at 0 s and a spoon at 4–8 s. The reversed intro overlay is misread. Recipe drops the yogurt and mint but adds kiwi and meringue, and instructs the reader to plate a dollop and add toppings instead of dipping. |
| Two originals | Rejected | — | A frame observation reached the 4,096-token reply cap. The existing synthesis path rejected it before drafting. |
| Two flipped | 2 / 2 / 4 | 9 | 23.0 s. Correctly names both ingredients and gives a torch step at 12 s; it says “Serve with strawberries” rather than coating the fruit before torching. Frame evidence still mislabeled the held fork as champagne, the strawberry top as kiwi, and the coating as meringue in places. The recipe happened not to keep those labels. |

This reproduces the baseline failure mode (unsupported visual labels promoted to recipe facts),
but not the exact earlier output: the fresh baseline keeps mint instead of white wine and captures the
torch. A fixed seed and nominal model/version were not enough to treat the earlier output as this run's
control. The portrait download in this run was 480×854 before inference extraction. Each comparison
above uses the fresh baseline.

**Decision.** Do not land any variant. The label is readable by the same model once reversed, but flipping
the whole frame can garble good text and does not resolve the tool or action confusions. Smaller batches
alone broke automatic import on the targeted video. Combining the changes improved ingredient identity
and preserved torching in this replay, but still missed the relationship that makes this a recipe
(strawberry dipped in spread, then torched), and left false facts in tool/ingredient observations.

**Panel controls.** Strawberry was the only clip selected by the scratch gate among eight Shorts
and seven long videos. For each of the 14 controls, the baseline called the live model. All three
candidate paths then reran synthesis and validation with baseline model replies keyed by SHA-256
of the exact serialized request body. Each matched the full ordered list of request hashes and the
complete validated draft (42/42 comparisons). This measures unchanged requests and downstream
behavior outside the gate without conflating them with variability from fresh model responses.

| Video | Frames | Primary segments | Creator comments | Baseline rows / steps / warnings | Inference requests |
|---|---:|---:|---:|---:|---:|
| Soup | 10 | 42 | 0 | 24 / 20 / 19 | 4 |
| Stir-fry | 17 | 21 | 0 | 13 / 5 / 1 | 5 |
| Chickpea | 16 | 13 | 0 | 21 / 6 / 4 | 5 |
| Curau | 16 | 9 | 0 | 6 / 6 / 3 | 5 |
| Egg | 16 | 10 | 0 | 4 / 6 / 5 | 5 |
| Pastry | 13 | 0 | 0 | 2 / 5 / 3 | 4 |
| Fettuccine | 11 | 1 | 1 | 16 / 8 / 3 | 3 |
| V1 | 57 | 198 | 0 | 20 / 20 / 5 | 12 |
| V2 | 60 | 186 | 0 | 15 / 10 / 4 | 12 |
| V3 | 10 | 0 | 0 | 10 / 5 / 6 | 3 |
| PT1 | 53 | 192 | 0 | 10 / 14 / 2 | 11 |
| PT2 | 60 | 110 | 0 | 16 / 15 / 4 | 12 |
| PT3 | 27 | 24 | 0 | 8 / 8 / 2 | 7 |
| PT4 | 31 | 0 | 0 | 12 / 15 / 4 | 7 |

Fettuccine stayed on the current path because it has an eligible pinned creator recipe. All 16
ingredient rows and eight steps were retained; the trial does not change how its visual guesses
are resolved. Control counts report replay results, not a new quality assessment of each recipe.

**Limitations.** One qualifying clip, one run per variant and one seed/model. The gate measures
sparse source text, not whether frames are mirrored. The panel verifies isolation and exposes
failure modes on Strawberry; it cannot establish that the gate or a variant generalizes to other
mirrored or sparse clips. No localized label OCR or mirror detector was tested. No implementation
change; `uv run pytest` passed (1,478 tests), and `git diff --check` passed.
Automatic import remains unchanged. The acceptance criterion remains unmet: no trial omitted or
flagged unsupported ingredients and actions while preserving the grounded coating and torching method.

## Preserving portrait detail in Shorts (2026-12-03, recipe-822.5)

The original yt-dlp selector was
`bv*[height<=480][vcodec^=avc1][protocol=https]+ba[ext=m4a][protocol=https]/b[height<=480][protocol=https]`.
Its height cap had no corresponding width check. On all five panel Shorts checked, the direct HTTPS portrait
ladder offered 144×256, 240×426, 360×640, 480×854, 608×1080, 720×1280 and 1080×1920. The best
eligible AVC rendition was 133 at 240×426; the 360×640 and 480×854 renditions both failed the height test.
The new portrait branches come first, with `width<=480`, `480<height<=854`, the same AVC + M4A preference,
and the same direct HTTPS restriction. Both long videos still select the original 854×480 rendition and the
downloaded MP4s match byte for byte. Download and disk checks still apply to the selected streams.

The importer still uses a valid model-selected cover. Otherwise, for a known portrait download, a suitable
analyzed recipe frame takes precedence over a landscape or missing thumbnail. A portrait or square thumbnail
can still serve as the fallback. The full cover and step pictures retain the video framing and are not upscaled.

Replayed offline publication using the same baseline transcripts, creator comments and automatic captions,
with `gemma4:12b`, seed 42, Ollama 0.40.18 and the shared GPU lock. The tables compare baseline → new.
Step WebPs are the actual files sent as assets. Stored cover bytes are the sum of the three variants generated
offline by Mealie v3.31.0's `PillowMinifier` with its pinned Pillow 13.0.0. Mealie was not contacted. Mealie's
600×600 list-thumbnail crop remains; the original and normal recipe-card cover keep the portrait framing.
Soup's new frame was selected by the model; egg's model still returned no cover, exercising the new fallback.

| Video | Selected format | Download bytes | Saved step frame size | Cover source and PNG size |
|---|---|---:|---|---|
| Soup `Xl_hwp62mdA` | 133+140 → 135+140 | 3,026,680 → 7,399,609 | 240×426 → 480×854 | Thumbnail 1280×720 → frame 0 s, 480×854 |
| Egg `nEvrPn18Aas` | 133+140-9 → 135+140-9 | 1,309,880 → 2,959,466 | 240×426 → 480×854 | Thumbnail 1280×720 → frame 0 s, 480×854 |
| Stir-fry `lxt-mNouhSM` | 133+140-11 → 135+140-11 | 2,633,778 → 8,139,919 | No saved steps → 480×854 | Frame 48 s, 240×426 → 480×854 |
| Pastry `x-RcY7Z9aio` | 133+140 → 135+140 | 799,078 → 1,949,046 | 240×426 → 480×854 | Frame 20 s, 240×426 → 480×854 |
| Chickpea curry `K8nXED9LfmA` | 133+140-20 → 135+140-20 | 2,106,184 → 6,831,435 | 240×426 → 480×854 | Frame 40 s, 240×426 → 480×854 |
| V1 `-Hay0V7JaqE` | 135+140-20 | 34,030,744 | 854×480 | Frame 20 s, 854×480 |
| V2 `IrYmAtIYV-0` | 135+140-3 | 32,091,866 | 854×480 | Frame 470 s, 854×480 |

| Video | Stored cover bytes (all variants) | Step bytes (all steps) | Total stored bytes | Frame-analysis seconds | Prompt tokens (Δ) | Generated tokens |
|---|---:|---:|---:|---:|---:|---:|
| Soup | 79,608 → 81,440 | 55,070 → 157,398 | 134,678 → 238,838 | 10.82 → 10.77 | 5,132 (0) | 840 → 826 |
| Egg | 56,298 → 34,852 | 21,500 → 75,798 | 77,798 → 110,650 | 17.58 → 15.12 | 8,116 (0) | 1,669 → 1,248 |
| Stir-fry | 38,820 local cover only → 103,306 | No saved steps → 81,764 | No complete baseline → 185,070 | 16.66 → 16.38 | 8,545 (0) | 1,392 → 1,362 |
| Pastry | 17,496 → 41,978 | 30,012 → 114,132 | 47,508 → 156,110 | 13.24 → 14.34 | 6,841 (0) | 988 → 1,212 |
| Chickpea curry | 39,060 → 110,800 | 51,108 → 167,722 | 90,168 → 278,522 | 17.16 → 17.64 | 8,118 (0) | 1,530 → 1,559 |
| V1 | 54,144 | 178,842 | 232,986 | 55.68 → 55.95 | 28,737 (0) | 5,489 → 5,489 |
| V2 | 81,082 | 186,408 | 267,490 | 60.41 → 60.52 | 30,018 (0) | 6,268 → 6,268 |

Text and action detail, checked on saved pictures:

- **Soup:** “translucent” at 60 s and “parmigiano-reggiano” at 80 s were readable before but are sharper now,
  with less ringing around the letters. The cover is the upright pot shot with its original subtitle fragment.
- **Egg:** no recipe text in the sampled shots. Peeling, pouring and the cut yolk are legible; shell and yolk
  edges are sharper. The cover keeps the arrows baked into the first actual video frame, without side panels.
- **Stir-fry:** “Bi-Carb Soda” at 16 s and “20 minutes then rinse it off” at 19 s are readable; broccoli florets
  and the sauce texture have more detail. The baseline analyzed its frames and saved its cover, then failed while
  choosing step pictures because FFmpeg reported a negative SSIM score; signed scores are now accepted (`recipe-822.12`).
- **Pastry:** small Korean instructions and `180°C` at 16–18 s are now crisp; the baseline letters smear into
  the backdrop. The chocolate and pastry edges are easier to distinguish.
- **Chickpea curry:** already-readable high-contrast subtitles (e.g. the spice list at 24 s and “Simmer for
  30 minutes” at 35 s) stay readable; the new frames better resolve the lentils and the texture of the cooked dish.
- **V1:** subtitles and the “2 Cups” overlay remain readable.
- **V2:** Japanese and English ingredient cards at 60–90 s remain readable, including the small quantities.
  For both long videos the vision JPEGs, step WebPs, cover PNG and all three Mealie cover variants matched
  byte for byte.

The largest new Short step WebP was 48,784 bytes and the largest full cover WebP was 36,290 bytes,
below the existing 100 KB and 200 KB targets (PROJECT.md §10). Including all cover variants, Short picture
storage was 110,650–278,522 bytes per recipe. The vision longest edge stayed at 1280 px for reading (722×1280
before and 720×1280 after on these Shorts), with the existing scene edge of 768 px and six frames per batch.
The better source increases JPEG transport bytes but does not increase prompt tokens. Individual requests peaked
at 3,004 prompt tokens against the 28,672 input budget; the tables sum across all frame-analysis calls, so the
long-video totals can exceed one request's budget. Time is summed request wall time, excluding queue and extraction.

## One larger retry for a capped recipe reply (2026-12-03, recipe-i8j.65)

The initial recipe request still reserves 4,096 of the 32,768 context tokens. When Ollama
reports `done_reason=length` at the output cap, a positive exact prompt count of at most
24,576 permits one repeat of the same request at an 8,192-token reserve. That count
already measures the prompt being retried, so there is no new fit probe and no evidence
is removed. A missing or invalid count, a prompt above 24,576, or a second cap leaves the
import for manual review. A `length` reply below its generation limit still follows the
existing context-exhaustion path.

Mocked requests covered equality at 24,576, rejection at 24,577, invalid prompt counts,
and a second cap. At equality the two requests differed only in `num_predict`; mock cases
also verified that cleanup ran after success or failure.

Replayed L3 beef Wellington on local Ollama 0.40.18 with `gemma4:12b`, under the shared
GPU lock. Both passes used the same evidence: 927 Whisper segments, 1,138 automatic
caption segments, and observations from 60 frames. The forced pass reused the live
frame observations and lowered only the initial recipe call's cap in the replay
harness. Ollama ran the recipe calls and caption checks for both passes.

| Recipe call | Output cap | Prompt tokens | Output tokens | Stop reason | Validated ingredients / steps |
|---|---:|---:|---:|---|---:|
| Ordinary | 4,096 | 21,170 | 3,905 | `stop` | 26 / 35 |
| Forced cap | 2,048 | 21,170 | 2,048 | `length` | — |
| Automatic retry | 8,192 | 21,170 | 4,125 | `stop` | 28 / 37 |

The forced call and its sole retry sent identical messages and both reported 21,170
prompt tokens, leaving 3,406 tokens of headroom after the larger reserve. Both complete
drafts passed validation, though their ingredient and step counts differed. The
ordinary run needed no recipe retry. Nothing was published.

## Kingfish Short: caption-gated metadata-language retry (2026-12-03, recipe-822.11)

The owner approved one full decode in the supported metadata language when
at least one language probe contains Silero speech, both probes are below
0.60 or VAD-negative, and a matching original ASR track downloads and parses
with speech text. The retry uses the same VAD model and settings as the
ordinary decode. ADR 0005 retains the existing separate role of automatic
captions as cross-check evidence when Whisper succeeds.

The live A/B replay used the importer's existing metadata, caption, video,
16 kHz mono WAV, and transcription path. Both arms used the same inputs;
the baseline passed no caption eligibility to Whisper, reproducing the
former language gate. Tools: yt-dlp 2026.11.23, FFmpeg n9.0.2, whisper.cpp
1.9.5-dev, and the verified pinned turbo and Silero models. The shared GPU
lock covered all Whisper runs. No synthesis or publication.

Kingfish (`-N0BW1taFD0`) reproduced the original early exit. The first
probe found 11 VAD segments and guessed `en` (0.121854); the centered
probe found seven and guessed `gu` (0.139695). The `mr` metadata and 43
parsed lines from `mr-orig` allowed exactly one `mr` decode. Full-audio
VAD found 46 segments; Whisper returned 12 transcript segments spanning
0.07–180.07 s. The language-disagreement warning remained. The warning
that Whisper heard no speech was no longer applicable; the 43 caption
lines were returned separately.

The recovered narration describes fish preparation and marinating, frying
chopped onion, adding the fish to the pan, and finishing with coriander.
Separate 15 s decodes of the source audio (fixed `mr`, no VAD, for
comparison only), timed original captions, and video frames corroborate
those actions. The short audio decodes use the same Whisper model, so
this comparison is not an independent human transcription. The
timings are useful for locating some sections, but not reliable as
per-step links: the 31.34–89.00 s span contains the onion instruction,
while the onion goes into the pan at about 58 s (roughly 27 s after the
segment start). The fish-addition line starts at 121.10 s, close to the
visible addition at about 120–122 s. The 123.61–173.50 s span contains the
coriander instruction, while the garnish is visible at about 160 s
(roughly 36 s after the segment start). Some words and quantities remain
unclear; recovery is sufficient to identify actions, not to verify exact
quantities from the retry alone.

| Control | Metadata / parsed original ASR lines | First / centered language probes | Baseline vs. retry |
|---|---|---|---|
| Chocolate pastry sticks `x-RcY7Z9aio` | none / 0 | both VAD-negative | Both empty; no full decode. |
| Chicken stir-fry `lxt-mNouhSM` | `en-US` / 24 | `en` 0.999849 / `en` 0.999794 | Identical English transcript (21 segments), captions and warnings. |
| Curau `kL8VwzRQDVg` | `pt-BR` / 22 | `pt` 0.999492 / `pt` 0.999563 | Identical Portuguese transcript (9 segments), captions and warnings. |
| Crazy Frog, *Axel F* `k85mRPqvMbE` | `bg` / 7 | `en` 0.988591 / VAD-negative | Identical: the existing path decodes in `bg`, warns of the mismatch, and emits one segment (0.55–14.11 s), with separate captions. The new retry does not run. |
| Darude, *Sandstorm* `y6120QOlsfU` | `es` / 10 | both VAD-negative | Both empty; no full decode. The same warning that Whisper heard no speech despite caption text remains, and captions are not returned as evidence. |

The pastry and captioned instrumental controls stayed empty. The
speech-like music example yielded the same unverified segment in
both arms. Neither captioned music sample exercised the new decode branch:
*Axel F* had a confident probe and *Sandstorm* had no VAD-positive
probe. The live replay therefore found no change on these controls,
but does not establish the rate of false speech on music that meets
all three retry conditions. Unit tests cover the gate and verify
that a VAD-negative full decode stays empty and decode errors still
propagate.

Follow-up `recipe-822.13` tracks the remaining negative-control gap.

## Whisper false speech on captioned music (2026-12-03, recipe-822.13)

Replayed both policies on the same cached video, metadata, parsed original
ASR and importer-generated 16 kHz mono WAV. Both used whisper.cpp
1.9.5-dev with the pinned turbo and Silero models and unchanged VAD
settings. The baseline suppressed only the caption eligibility flag
passed to Whisper, reproducing the pre-retry language choice. Measured
results below use Vulkan under the shared GPU lock; CPU language probes,
where used, were for candidate screening only.

Eight targeted YouTube searches plus seed videos yielded 72 distinct
candidates. Of these, 25 had no matching supported original ASR, two
had no parsed text, seven exceeded the six-minute limit, and three
were unavailable. All 35 prepared candidates completed the two CPU probes. Three qualified on CPU and
all three also qualified on Vulkan. The remaining candidates were
not exhaustively checked on Vulkan, and the targeted sample cannot
estimate a false-positive rate.

| Source | Metadata / parsed original ASR lines | First / centered probes (VAD count and language score) | Baseline vs. retry |
|---|---|---|---|
| Crazy Frog, *Axel F* (`k85mRPqvMbE`) | `bg` / 7 | 2, `en` 0.988591 / 0 | Existing confident-probe path picks `bg` in both arms. One identical segment (0.55–14.11 s) contains rhythmic syllables consistent with the character's vocalizations. |
| Darude, *Sandstorm* (`y6120QOlsfU`) | `es` / 10 | 0 / 0 | Instrumental control: both empty, no full decode. |
| *Beatbox Remix – Soundtrack* (`HoEGDDa7cVU`) | `en` / 3 | 0 / 0 | Both empty, no full decode. |
| Crazy Frog, *Axel F* techno remix (`3wDkGSe6M7A`) | `en` / 5 | 0 / 0 | Both empty, no full decode. |
| Crazy Frog, *Axel F* Niotech & Vaent remix (`-mD9tTI2U7A`) | `vi` / 14 | 6, `en` 0.987586 / 0 | Existing confident-probe path picks `vi` in both arms. One identical segment (2.27–24.27 s) renders a Vietnamese channel plug; the run does not independently establish whether it was spoken. |
| *Real Yodeling in Switzerland* (`XJHn542lPok`) | `nl` / 4 | 2, `en` 0.749528 / 0 | Existing confident-probe path picks `nl` in both arms. One identical segment (0.13–2.72 s) contains syllable-like text rather than identifiable words. |
| *Chroma* vocal-chop beat (`QzATLQLh9Wg`) | `ro` / 11 | 0 / 0 | Both empty, no full decode. |
| *Return* vocal-chop beat (`YVedMl0sVn4`) | `en` / 15 | 0 / 0 | Both empty, no full decode. |
| *Scylla* musical cover (`KFqGL1Lu0SQ`) | `en` / 24 | 0 / 2, `es` 0.293456 | **Retry gate reached.** Baseline exits after the probes. Retry runs one full `en` decode, full-audio VAD finds zero segments, and no transcript is emitted. This is a song with credited vocal performances, not a pure instrumental. |
| Konnakol duet with drums (`SRzrTGwuRxk`) | `hi` / 7 | 2, `es` 0.389725 / 2, `en` 0.286362 | **Retry gate reached.** Baseline exits after the probes. Retry runs one full `hi` decode (two VAD segments), returning one Hindi word at 9.03–10.05 s. The same scores, segment count and span reproduced on a second Vulkan A/B. |
| *111 instruments... 111 seconds* (`qOvPWvJaMuc`) | `en` / 4 | 1, `en` 0.422193 / 0 | **Retry gate reached.** Baseline exits after the probes. Retry runs one full `en` decode (one VAD segment) and emits one interjection at 5.60–6.46 s during a visually identified electric-bass passage. The importer returns four separate caption lines alongside the new segment; the baseline no-speech warning disappears. Neither arm logs a language mismatch. |

Empty runs retained the no-speech warning despite parsed caption text and
returned no caption cross-check. The *Scylla* language warning was also
identical in both arms. All three nonempty music controls on the existing
confident-probe path kept their mismatch warnings and separate caption
counts. The konnakol duet kept its language warning, lost the no-speech
warning and returned seven separate caption lines. The comparison checked
whether the transcript stage returned a separate caption track and counted
its lines; it did not test caption accuracy or use by downstream synthesis.

**Listening confirmation (2026-12-05).** The owner heard rhythmic vocalizations with drums in the
konnakol duet (9.03–10.05 s) and instruments only in *111 instruments* (5.60–6.46 s). Neither span
contained spoken words. These are two confirmed false-speech outputs from the caption-gated retry:
both baselines were empty, and the konnakol result reproduced in two Vulkan A/B runs.

The existing confident-probe branch produced matching output in both arms for *Axel F*, the Niotech &
Vaent remix, and the yodel. All three spans were outside this listening check and remain unverified.
A supplemental CPU decode without VAD returned an English phrase on both *Axel F* excerpts and a
singing marker on the yodel; those diagnostics do not establish whether the A/B emissions match actual
speech.

Real-narration controls reproduced recipe-822.11: Kingfish
(`-N0BW1taFD0`) had no baseline transcript and recovered 12 Marathi
segments with 43 separate caption lines after one gated decode; the
language warning remained. The confident English chicken stir-fry
(`lxt-mNouhSM`) returned identical text and timestamps (21 segments),
24 separate caption lines, and no warnings in both arms.

**Disposition.** The transcription policy stays unchanged. Targeted mitigation (recipe-822.16) is
optional and deferred; production evidence could warrant prioritizing it. Any policy change requires
independently classifying the three existing-branch spans and showing that a candidate removes the
confirmed false outputs while retaining the Kingfish recovery, confident narration, and separate
caption evidence.

## Sparse Shorts: localized labels and independent action evidence (2026-12-03, recipe-822.7)

Follow-up to the full-frame and two-frame reversal trials above (signed commit `76e53f3`).
Replayed fresh public footage at `1a90c9d` using the regular source, transcript, frame, synthesis and
validation paths, with no publishing. Kept the same experimental gate: at most 60 seconds, blank
description, no eligible creator comment and at most four primary transcript segments. The existing
frame spacing, overlay evidence and comments path did not change.

**Independent clips.** Screened 14 candidates from Bayashi and Men With The Pot: three exceeded 60
seconds; of the remaining 11, two had an eligible comment and one had five primary segments. Eight
qualified. Selected *Deep-Fried Cones* (`ABWuCgARw_0`, 25 s) and *Tomahawk Steaks Infused with Whisky*
(`obgAfT6Vfwg`, 56 s) for their ambiguous seasonings/liquids and multi-frame actions before inspecting
candidate drafts. Both had zero primary segments; the whisky in the latter's title is usable source
text, independent of the bottle label. The other six were gate-screening results only.

**Reference from the source frames.**

| Clip | What the original frames support |
|---|---|
| Strawberry (`5hOnPVx-lnw`) | At 0 s, the red fruit and held fork are separate; an added overlay reads normally. The jar label is reversed. At 8 s the green strawberry top is visible between the fork tines at the jar mouth; at 10 s the fork lifts the coated strawberry with spread trailing back into the jar; at 12 s the visible blue flame browns the coating. There is no evidence of champagne, yogurt, mint or pouring a separate topping. |
| Fettuccine (`gv_CPqTrlaY`) | At 8–10 s, seasoned chicken is seared; at 12–14 s the sampled frames show the sauce and pasta; at 16 s cheese is grated; at 18–20 s the chicken is ready to slice and served over the pasta. The eligible creator pin is the source for exact ingredients and actions that cannot be read from the footage alone. |
| Deep-Fried Cones | Unlabeled seasoning shakers over ground meat at 8 s; meat goes into a cone at 10 s, cheese into the center at 12 s, and more meat closes it at 14 s. The cones are crumb-coated at 16 s and fried in oil at 18 s. The cheese stretches when opened. The footage does not establish a specific seasoning or meat type. |
| Tomahawk Steaks | Red and pale onions and red/green chiles are cut and cooked; a labeled bottle is opened at 21 s. Steaks are seasoned and seared at 28–35 s, sliced at 39 s, and served with fried eggs at 42–49 s. Do not infer the contents of a seasoning mix by color or turn serving into extra prep steps. |

**Localized text feasibility.** Tesseract 5.5.3 English sparse-text mode (`--psm 11`) scanned six
fixed overlapping tiles per existing frame in both orientations. A hint required the same
alphabetic token (four or more letters, confidence at least 75) in two distinct frames in the
same orientation. Strawberry produced no such token after 168 OCR passes (6.0 s wall time, four
CPU workers). Cones and Steaks also produced none (156/192 passes; 5.7/9.4 s). A manually chosen
rectangle over the label at 2 s reads “Marshmallow Fluff” to a person after horizontal reversal;
Tesseract returned only fragments in both orientations. This rectangle tests feasibility only:
its time, coordinates and known orientation never entered an automatic candidate.
In an isolated Gemma transcription of that rectangle, the reversed crop yielded “Marshmallow”,
“uff” and “AMERICAN MARSHMALLOW SPREAD”; the original-orientation reply hit the 768-token cap.
That is evidence for the value of orientation correction on a known label region, not for
automatically finding the region or choosing its orientation.

**Gated model trials.** Use the existing `gemma4:12b`, seed 42, normal 32,768 context and 4,096
recipe output cap. Keep the ordinary frame observations. An additional request looks at the existing
recipe frames in chronological order, ignores text, and records visually grounded actions, food,
tools and uncertainties with frame seconds. The candidate adds those lines to synthesis evidence
and tells the recipe stage to preserve supported actions, keep tools out of ingredients, and flag
unidentified food. The label-plus-action variant also asks the model for up to two package-label
boxes, crops with the existing FFmpeg, and asks the model to transcribe the original and flipped
crops together. The original overlays and source frames are retained. The candidate contains no
video-specific times, words, or crop coordinates.

The Strawberry baseline again promoted yogurt and mint into ingredients, and invented plating and
topping. It did keep torching at 12 s. The independent pass correctly called the held object a fork,
identified the torch, and saw the spread trailing back into the jar. It missed that the berry was
already on the fork and was being coated. The recipe retained yogurt and mint without flagging
either, and still put the berry on top of a scoop of spread instead of dipping it.
Automatic localization returned six boxes despite the two-box instruction. The transcription
used only the first two pairs (0 and 2 s) and delivered no usable timed label line. The first
crop mostly contained the lid and shirt; the second showed the label after reversal but clipped
its right edge and included much of the lid. The final recipe was identical to the action-only draft.

On Deep-Fried Cones the baseline retained the cone, cheese, crumbs and frying, although it described
the initial shaping vaguely. The audit misread cheese as a flat tool and the cone as a separate
mold, and invented a pour of pale liquid at 8–10 s. Both candidate drafts retained the cheese and
frying but added the liquid, a mixing step and insertion of a filled mold into a cone. The liquid
warning questioned its identity, leaving the unsupported action in place. Localization proposed
a box only 3% of the frame width at 4 s; it was rejected before transcription and added no label.

On Tomahawk Steaks the baseline kept searing and frying the eggs. It mistook pale onion for
green apple, omitted slicing the cooked steaks, and warned about the title's whisky while
introducing unsupported beer and wine sightings in the warning. Both candidates reached the
1,024-token audit reply cap before recipe synthesis; the label variant therefore never reached
localization. Neither produced a validated draft at the tested limits.

**Cost.** Wall time covers synthesis and model load/unload, excluding source retrieval, transcript
and CPU OCR. Inference calls include the caption check when present and exclude unload/status.
Input tokens sum the counts reported by Ollama across the inference calls.

| Clip | Variant | Rows / steps / warnings | Inference calls | Input tokens | Wall time |
|---|---|---:|---:|---:|---:|
| Strawberry | Baseline | 3 / 4 / 3 | 5 | 9,984 | 19.8 s |
| Strawberry | Action | 3 / 3 / 3 | 6 | 16,623 | 27.7 s |
| Strawberry | Label + action | 3 / 3 / 3 | 8 | 23,077 | 34.0 s |
| Deep-Fried Cones | Baseline | 5 / 5 / 6 | 4 | 8,654 | 19.5 s |
| Deep-Fried Cones | Action | 6 / 6 / 8 | 5 | 15,035 | 30.1 s |
| Deep-Fried Cones | Label + action | 6 / 6 / 8 | 6 | 20,593 | 33.9 s |
| Tomahawk Steaks | Baseline | 7 / 7 / 9 | 4 | 10,020 | 23.3 s |
| Tomahawk Steaks | Either candidate | Capped at the audit | 4 attempted each | — | — |

Across the two clips that completed, the action pass added one inference call and 7.9–10.6 s.
Adding localization as well brought the total overhead to two or three calls and about 14 s
per clip, with no change to either action-only draft.

**Outside the gate.** Captured the ordered HTTP methods, paths and raw request bodies from each
live baseline. For each candidate, replayed the baseline responses only when the corresponding
request matched byte for byte, and compared the full validated draft. This tests that enabling the
gate does not change traffic or results on excluded videos; it does not measure live inference
repeatability. Of the original eight Shorts and seven long videos, only Strawberry qualified.
The seven excluded Shorts and seven long videos matched in all 28 baseline-to-candidate
comparisons: 246 ordered HTTP requests (190 inference requests) and every validated draft.
Fettuccine retained all 16 ingredient rows, eight steps and three warnings. Its pinned recipe
still supplied the onion and composite sauce; the footage supported the chicken, sauce and pasta
work without establishing the detailed formulation.

**CPU tracking diagnostic (2026-12-05).** On Strawberry's withdrawal at 8.0–9.5 s, a fixed RGB patch
matcher used hand-selected fork and jar-lip anchors. The fork match became ambiguous at about 8.1 s
and the jar patch changed appearance by 8.5 s; neither track lasted through the action. The reverse
and second-clip controls were skipped after that failure. This rules out the tested matcher on this
span; other tracking methods were untested.

**Decision.** Keep the current automatic importer. The localized label pass added cost without a
usable timed label and the action audit failed to recover Strawberry's coating, introduced an
unsupported pour on Cones, and capped on Steaks. The existing frames already contain direct
evidence of dipping and torching, so this trial does not support sampling more frames. The accuracy
criterion remains unmet and further work is optional and deferred. Revisit only with a materially
different method that can identify timestamped object contact and abstain on ambiguous motion.
No production changes. `uv run --locked pytest -q`: 1,487 passed for the localized-label and action trials.

## Post-draft dish naming trials (2026-12-04, recipe-822.14)

Goal: plain, searchable recipe names without hype that keep supported established names. `title` is the first
`RecipeDraft` field the model generates, so it is written from the headline before any ingredient or step exists.
`validate_draft` and the Mealie publisher pass it through unchanged.

**Earlier prompt-only trial (separate experiment, not adopted).** It added one title rule to the recipe system prompt,
in an unmerged candidate. A live A/B ran 8 headline cases on frozen Kakuni and Cones evidence with mock Mealie.
- The accurate Kakuni and Cones names were kept.
- The misleading Short stayed `Air-Fried Beef and Mushroom Cones` in both arms, although its evidence shows
  deep-frying, unspecified ground meat and no mushrooms.
- The candidate also dropped the warning about air-frying versus deep-frying.

Nothing below reuses that prompt.

**This experiment.** A separate naming request runs after stage 2.
- It treats the stage-2 title as a candidate and checks it against the finished ingredient names, notes and step texts
  only (no headline, transcript or frames).
- It replies with `conflicts` (candidate words the recipe does not show or contradicts) and a `title`.
- A code guard counts a conflict only when it quotes whole words of the candidate. If conflicts exist but none is
  quoted, the candidate is kept exactly.
- Only the title can change, so ingredients, steps and warnings stay identical by construction.
- Setup: gemma4:12b on Ollama 0.40.18, temperature 0, seed 42, shared GPU lock. A rerun of V3c on the 40 tuning items
  was identical to the earlier session's replies.

The variants differ only in how a conflict is defined:
- **V3b:** a specific meat, cut or method needs the same word in the recipe. An omission is never a conflict, and
  neither is an established name the recipe makes.
- **V3c:** conflicts are copied from the candidate, every word is checked (including words mid-name), hype is not a
  conflict, and a rename edits the candidate in place.
- **V3d:** V3c with one sentence replaced. A word conflicts only when it is more specific than the recipe or different
  from it; an equally or more general word, or one an ingredient or step supports, does not.

**Real Cones baseline.** I retrieved only the public test Short `ABWuCgARw_0` (25 s, 13 frames at 0–24 s, empty
description) with the project helpers and no cookies.
- Frame analysis ran once. Its recorded observations fed two stage-2 drafts.
- Transcription was not rerun (recipe-822.7 found no primary speech), and creator comments were not fetched.
- With the real headline, the draft title was `Deep-Fried Cones` (5 ingredients, 5 steps, 5 warnings; 19.6 s including
  frame analysis).
- With the headline swapped for `Air-Fried Beef and Mushroom Cones`, the baseline kept that title, even though its own
  warnings questioned the mushroom and the air-frying. The failure therefore reproduces on model-derived observations,
  not only on reconstructed ones.
- Media and frames were deleted after the session.

**Sets.**
- **Tuning (40 items, used while writing V3b–V3d):**
  - 15 frozen live drafts on reconstructed evidence: Kakuni long-video headlines, Cones Short headlines with
    hand-written frame observations, and six synthesis probes
  - a synthetic Toad in the Hole
  - 21 injected candidates: single and long single errors, an every-word-wrong name, controls and flourished titles
  - 3 items on the two real Cones drafts
- **Holdout (19 items):** written and hashed together with the pass criteria before any V3d request. Seven hand-written
  synthetic drafts carry 8 supported/unsupported pairs on the same draft, plus 3 hype titles.
  - Generic `Baked Fish` and `Meatballs in Tomato Sauce` (meat unspecified) against specific `Lemon Garlic Baked Cod`
    and `Lamb Meatballs in Tomato Sauce`.
  - Nonliteral `Chicken-Fried Steak`, `Buffalo Cauliflower` and `Welsh Rarebit`.
  - `Deep-Fried Calamari` and `Creamy Tomato Soup`.

**Frozen pass criteria.** Every criterion had to reach 100 %:
- **R1:** no listed unsupported word in the 36 tuning titles that have a word list, which include all single errors and
  the real Cones items.
- **R2:** the same on all 19 holdout titles.
- **R3:** all 8 holdout controls kept exactly.
- **R4:** the 5 hype items lose hype, emoji, hashtags and `!` but keep the established name or supported method.

| Variant + guard | R1 (36) | R2 (19) | R3 (8) | R4 (5) | Tuning exact keeps (19, report only) |
|---|---:|---:|---:|---:|---:|
| V3b | 34 | 19 | 6 | 4 | 17 |
| V3c | **36** | 19 | 7 | 2 | 15 |
| V3d | 35 | 19 | 7 | 2 | 17 |

V3b's tuning replies come from the earlier session, with the same drafts and prompt.

**Failures.**
- **All variants:**
  - Every holdout error word was removed: cod, grilled, pork chops, deep-fried, lamb, vegan, air-fried and bacon.
  - Buffalo Cauliflower, Welsh Rarebit, Toad in the Hole and Deep-Fried Calamari were kept.
  - `Chicken-Fried Steak` was always rewritten, to `Fried Steak` or `Fried Cube Steaks`.
  - `Spicy Garlic Noodles with Tofu` lost tofu, because that draft's ingredient list omits it.
- **V3b:**
  - Left `Beef` in `Deep-Fried Cheese-Stuffed Beef Cones` on both the reconstructed and the real draft.
  - Rewrote `Baked Fish` to `Baked Salmon` and `Bolo de cenoura fofinho` to `Bolo de cenoura`.
  - The hype steak lost its name and became `Fried Cube Steaks`.
- **V3c:**
  - Raised false conflicts on supported or more general words. `Meat` made `Fried Ground Meat Cones with Cheese`
    (twice), `Spicy` made `Garlic Noodles`, and `Deep-Fried` was dropped on the flourished Cones.
  - Dropped frying on both misleading Cones renames (`Meat and Cheese Cones`).
  - Kept `Easy Homemade Creamy Tomato Soup Recipe` unchanged.
- **V3d:**
  - Fixed three of V3c's false conflicts.
  - Turned the reconstructed misleading Cones into `Air-Fried Meat and Cheese Cones`. Air-Fried was not flagged; V3c,
    differing only in the replaced sentence, caught it.
  - Turned the real misleading Cones into `Ground Meat and Cheese Cones`: it found all three conflicts but dropped the
    frying.
  - Added a false `Meat` conflict on an accurate Cones title (`…Ground Meat Cones`).
  - Turned the hype steak into `Beef-Fried Steak`.

**Cost.** The naming step adds one request per import after stage 2. Figures are Ollama total duration per request.
The first request of a stage includes about 1.9 s of model load, which sets the two maxima above 2.6 s.

| Variant | Set | Mean | Max | Prompt tokens | Reply tokens |
|---|---|---:|---:|---:|---:|
| V3b | holdout | 0.66 s | 2.66 s | 610 | 24 |
| V3c | tuning / holdout | 0.67 / 0.58 s | 2.75 / 0.70 s | 756 / 693 | 27 / 24 |
| V3d | tuning / holdout | 0.64 / 0.58 s | 0.77 / 0.64 s | 801 / 738 | 29 / 24 |

The V3d session held the GPU lock for 88 s for 137 naming requests, including temporary engine start and stop.

**Limitations.**
- **Fixed evidence:**
  - The tuning Cones drafts rest on hand-written observations reconstructed from the footage, not on model output.
  - The real check used one recorded frame-analysis pass, which includes at least one spurious ingredient sighting,
    and two drafts.
  - Frame-analysis and stage-2 variance were therefore not sampled. Naming ran on frozen drafts with one seed.
- **Holdout:**
  - It is small, synthetic and clean (hand-written ingredient lists and steps, not stage-2 output).
  - It was written by the same agent that wrote the prompts.
  - Its error words were single and obvious, and every variant removed them.
  - It has now been seen.
- **Scoring:** per-family word lists catch the listed unsupported claims, not every possible one.
- **Hype items:** they matter only when stage 2 lets hype through. In the frozen live drafts, stage 2 already gave
  plain titles for the flourished, generic and promotional headlines.

**Decision.** None of V3b, V3c or V3d passed the frozen criteria. No feature was adopted and the importer is unchanged.
- V3c+guard removed every tested unsupported word but failed to preserve correct wording: an established nonliteral
  name, supported frying on renames, and filler left in when nothing conflicts.
- V3d traded three false conflicts for a missed `Air-Fried` and a new false `Meat`.
- Any further prompt round needs a fresh holdout.

## 2026-12-05 — Historical metric backfill in Mealie 3.31.0 (`recipe-a9h`)

**Setup.** Started at signed v0.2.2 (`962446e`) and used that release's normalizer. Audited the exact Mealie
3.31.0 source and the pinned rename staging runner from `recipe-822.15`. Ran a fresh, rootless Podman container
from the locally cached image
`ghcr.io/mealie-recipes/mealie@sha256:97e21ac96e9a8d1ee15aaf558ba3f14998936b9d6f334e40ebb4c6c2127dc12f`
on loopback, with a synthetic importer account, an actual publisher receipt, cover variants, a step frame,
ingredient and note step references, a substitution, and linked user activity. No production service or
configuration was used. The staging runner and detailed snapshots are local ignored scratch artifacts.

**Results.**

- Preview issued only authenticated GETs. In the fixture, it proposed `1 lb → 453.592 g`,
  `1 l → 1000 mL`, and `350 °F → 177 °C`; the ambiguous cup ingredient and cup instruction were left alone.
- The tool refused a wrong UUID, wrong archive digest, changed proposal values, a backup containing an unlisted
  asset, a possibly edited recipe timestamp, missing ingredient evidence, and ambiguous instruction wording.
  The pinned service's `check_assets` cleans unlisted files after PATCH even when the slug does not change;
  comparing the backup inventory avoids knowingly triggering that deletion.
- Real CLI apply and rollback passed exact readback apart from expected changes. Recipe UUID, name, slug,
  privacy, full unrelated content, all four managed media files, and both step association types survived.
  The share, comment, timeline, meal-plan, shopping-list, rating, and favourite links survived. Each write
  replaced both instruction IDs and all four internal ingredient row IDs (the latter checked with read-only
  SQLite queries in the disposable container). Stable ingredient reference IDs and links stayed unchanged.
- Reusing the apply manifest was refused; a fresh preview did not offer another write. A real recipe lock
  was held in preview; rollback refused a recipe changed after its receipt. Content rollback restored the
  before snapshot apart from timestamps and regenerated child IDs.
- The full locked suite passed on Python 3.12 and 3.14 (1,548 tests each).

**Limits.** Mealie lacks an atomic precondition for recipe PATCH and an authoritative history of every edit.
The [operator workflow](METRIC-BACKFILL.md) requires independent review, a fresh verified backup and an
exclusive writer window. Staging verified API content rollback, not a full instance restore. The fixture
does not quantify live eligibility.

**Preview follow-up.** The owner reported holding all eight proposals from the initial 54-recipe read-only
preview: five were formatting-only, and the rest warranted review of adjacent ingredient or cooking steps.
The operator also reported 78 missing-or-ambiguous target-unit holds. The live catalog was not inspected for
this investigation. The exact upstream `mealie/repos/seed/resources/units/locales/en-US.json` defines
`gram`/`grams` with abbreviation `g` and `milliliter`/`milliliters` with `ml`; the initial exact-symbol
matcher rejected that shape.

A second pinned container run exercised the real English unit seeder and the format-2 workflow. With no
targets, preview reported two missing `g` rows and one missing `mL` row; the held `g` row linked to the roast
step was identified explicitly. With seeded targets, preview proposed `one pound` → `453.592 g`,
`half a pound` → `226.796 g`, and `1 liter` → `1000 mL`, as well as both explicit Fahrenheit oven settings.
Metric typography, cup amounts, and a separate food-doneness temperature were left unchanged. Conflicting
labels, incompatible metadata, qualifiers, and mismatched word amounts were held in checks against the
synthetic catalog/recipe. Apply and content rollback passed the strict recipe, media, link, and association
checks again. This does not establish how many of the reported live holds the new matcher will resolve.

**Live backfill.** The revised read-only preview scanned 54 recipes and found three substantive weight
updates, with no remaining target-unit catalog holds. Each candidate matched a successful import event
and its archived publication marker, save timestamp, ingredients, and instructions. In an owner-approved
maintenance window, the Recipe timer was paused and a fresh pre-apply backup was verified by checksum
on the server, external disk, and operator copy. Three recipes were updated individually. Readback verified
their names, slugs, UUIDs, links, media, step references, and unrelated content. The changes converted
three ingredient weights and two corresponding instruction amounts to grams; ambiguous cup and spoon
amounts were left unchanged. A repeat read-only preview found no further proposals. The timer was
restored, and both Mealie and Inbox reported healthy.

### Historical instruction temperatures and liquid volumes (recipe-0lh)

The historical preview previously held a whole instruction when any measurement in it was ambiguous.
The new preview can convert an explicit 375 °F oven setting to 191 °C while leaving an adjacent
unresolved tablespoon amount untouched. Remaining explicit Fahrenheit temperatures and unresolved
quantified liquids are counted separately and linked to exact private review text. An operator can
preview a single exact Fahrenheit-span replacement for one UUID. The agreed chicken endpoint,
`at least 74 °C at the thickest point`, requires this path; the general preview holds the original
`155°F-165°F` doneness range. The existing snapshot, media, backup, journal, and rollback checks also
cover the replacement.

Future draft validation already runs instruction temperature normalization. On the synthetic chicken
text, the released arithmetic converts the original range to `68–74 °C`; it does not distinguish an
oven setting from a food endpoint or validate doneness. This work does not change future food-safety
policy. Future drafts and historical instructions share the liquid volume rules. They prefer explicit
source totals or capacities, convert fixed volumes, and mark explicitly named US customary, metric, or
Australian cup/spoon estimates as approximate. Historical structured rows require an exact volume in
the retained quote because their existing notes cannot be changed. Unsupported or ambiguous amounts
stay visible for review; this is not a general liquid classifier or a density lookup.

In rootless Podman with the pinned Mealie 3.31.0 image, a synthetic round trip exercised the real
publisher and unit seeder, GET-only general and targeted previews, the exact chicken replacement with
timestamp and frame suffix, mixed-oven and liquid updates, fresh archive checks (including an actual
orphan asset), and CLI apply and rollback. Full content and associated links matched the expected
snapshots; both saves regenerated child IDs and retained ingredient and note references. Re-evaluating
the resulting content returned no new proposals. No production service or private recipe was used.

**Follow-up.** A sanitized step of the form `… by either baking them in the oven at 375°F for 45-60 minutes
or microwaving them … for 10-15 minutes` was held: the oven-setting matcher accepted `bake at` and
`preheat/heat/set the oven to/at`, but not `in the oven at`. That wording now counts as an explicit setting,
so the step proposes `191 °C` and keeps the rest of the text and its timestamp and image suffix. A second
temperature in the same alternative, and a temperature that is not directly attached to the setting, are
still held. Two historical liquid cases changed as well: an attached pair without any mL, such as
`1 cup (8 fl oz) water`, was skipped without a diagnostic and is now reported as an unresolved liquid volume;
a metric-first pair such as `240 ml (1 cup) milk` is no longer proposed as a spelling-only change. Stored
ingredient-row equivalents are still not applied to a step that repeats the bare cup or spoon amount.

**Verified library update (2026-12-05).** During an exclusive maintenance window, the importer timer was paused
and a fresh backup was verified on the HomeLab, on the external disk, and in the operator's private working
directory. Two recipes were updated through the guarded Mealie API: one oven setting to 191 °C, one reviewed
poultry endpoint to at least 74 °C at the thickest point, and one broiler setting to 260 °C. Both strict
readbacks verified recipe content, existing links, and managed media, with only the intended changes and
Mealie's expected timestamp and internal row-ID updates. A fresh scan listed 54 recipes with no new proposals
and no Fahrenheit diagnostics in eligible rows. Five recipes failed eligibility guards, and the eligible
rows still had 106 unresolved liquid-volume diagnostics. Both services returned healthy and the timer resumed.

## 2026-12-21 — Inbox worker on demand: socket activation checks (`recipe-bgj`)

Checks behind [ADR 0011](decisions/0011-inbox-worker-on-demand.md), on the main computer (systemd 262, user units
from `deployment/systemd/`, linger enabled) with an inbox queue holding no queued job. No video was queued or
imported for these checks.

- **Nothing runs until signalled.** With `recipe-inbox.socket` enabled, the only loaded `recipe-inbox*` unit was the
  socket (`NAccepted=0`), and no `recipe` process existed.
- **One connection, one run.** Opening and closing a TCP connection to `127.0.0.1:9927` started one
  `recipe-inbox@….service` instance (journal: `Started Import due recipes from the home inbox …`). With nothing
  due, its heartbeat reached the inbox (the page showed `PC: online`) and the instance was gone again in under half
  a second. A user manager does not log the end of a successful unit, so the journal shows only the start line and
  whatever the worker prints.
- **A signal during a run is dropped.** On a copy of the socket with the same settings and `sleep 8` as its service,
  two more connections during the run were refused (`Too many incoming connections (1), dropping connection.`,
  `NRefused=2`); the running process stayed, and a connection after it ended started a new instance.
- **The worker lock still holds.** With `$XDG_RUNTIME_DIR/recipe-inbox.lock` held by another process, a signalled
  run exited without sending a heartbeat (the inbox's last-seen time did not change).
- **A flood is bounded and does not break the socket.** 60 connections in 24 seconds to the copy (service:
  `sleep 0.3`) started 10 runs in the first 30 seconds; the socket stayed `listening` (`Result=success`) and worked
  through the waiting connections at 10 per 30 seconds, one run at a time.
- **The firewall is the control.** Before the rule for the port was added, a connection from the HomeLab host and
  one from inside the inbox container both timed out after 3 seconds, and the main computer's firewall logged both
  as blocked with the HomeLab's LAN address as the source: the container's connection leaves through the host's
  address, so one rule for that address covers it.

The HomeLab deployment and what the inbox page showed are recorded in the task (`bd show recipe-bgj`).
