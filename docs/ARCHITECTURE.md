# Architecture

This document describes the importer, Mealie deployment and optional home import inbox.
Requirements: [PROJECT.md](PROJECT.md). Decisions:
[0001 Beads sync](decisions/0001-beads-sync-strategy.md), [0002 Python](decisions/0002-implementation-language.md),
[0003 custom extractor + Mealie as publishing target](decisions/0003-custom-extractor-mealie-as-publishing-target.md),
[0004 model and inference settings](decisions/0004-model-and-inference-settings.md),
[0005 transcript sources and ASR engine](decisions/0005-transcript-sources-and-asr-engine.md),
[0010 home import inbox](decisions/0010-home-import-inbox.md).
Measurements behind this document: [FINDINGS.md](FINDINGS.md).

## 1. Shape

Two machines: the HomeLab runs Mealie and the inbox service in the same Compose project. The main
computer runs the short-lived CLI on demand; a systemd socket unit starts the one-shot `recipe inbox` command when
the inbox signals it ([ADR 0011](decisions/0011-inbox-worker-on-demand.md)).

```text
Main computer (on demand)                               HomeLab (always on)
+-------------------------------------------+          +------------------------------+
| recipe CLI (Python, one import at a time) |          | Mealie v3.31 (Docker Compose)|
|   yt-dlp  -> info.json, captions, 480p    |  HTTP,   |   SQLite + ./data (images)   |
|   FFmpeg  -> frames, cover frame, audio   |  LAN,    |   UI, search, auth, PWA      |
|   whisper.cpp (if no manual subtitles)    |  token   |   WebP variants, markdown    |
|   Ollama @127.0.0.1 (multimodal, JSON)    | -------> |   built-in backup zip        |
|   pydantic validation                     |  bytes   +------------------------------+
|   temp work dir, removed after publish    |  pushed
+-------------------------------------------+

 recipe inbox (one run per signal) -------- HTTP/Bearer ---> Inbox (own SQLite queue)
 recipe-inbox.socket (TCP 9927) <--------- start signal --- Inbox (while a job is due)
 Home browsers ---------------------------- HTTP ----------> Inbox page (no login)
```

The HomeLab connects to the main computer only for the start signal: an empty TCP connection, a few tries, then
it waits for Run now. When the main computer is off, the inbox accepts and holds submissions, and Mealie is
unaffected.

## 2. Responsibilities

| Component | Owns | Does not own |
|---|---|---|
| Mealie (unmodified) | Recipes, images and assets, search, tags/categories, editing, users and auth, hero-image WebP variants, markdown rendering, backup zip | Extraction, AI, scheduling backups |
| HomeLab inbox | Submission page, queue and job status in its own SQLite, Pause flag, worker API, start signal to the PC | Extraction, recipe storage, Mealie credentials |
| `recipe` CLI | Turning one URL into one validated recipe and publishing it; duplicate check; temp files and cleanup; one-shot inbox polling | Persistent storage (no database, no media archive), UI |
| systemd user socket | Listening for the start signal and launching one one-shot worker per signal; nothing runs in between | Queue state, extraction |
| yt-dlp | Metadata, captions, low-res video download | Choosing what to extract |
| FFmpeg | Frames, cover frame, audio extraction, step-image encoding | — |
| Ollama (existing install) | Multimodal inference with schema-constrained output | Validation, publishing, credentials |
| whisper.cpp (system packages `whisper-cpp` + `ggml-vulkan`) | Timestamped speech transcript when no usable manual subtitles exist ([ADR 0005](decisions/0005-transcript-sources-and-asr-engine.md)) | Running concurrently with Ollama |
| Beads | Development tasks only | Anything at runtime |

## 3. Import flow

One import runs sequentially in its own work directory (PROJECT.md §7, §11). Several URLs (`recipe import URL...`
or `--file`) run one after another, each through every step before the next starts; a failed import does not stop
the others, and a summary lists each recipe link or failure (PROJECT.md §13):

1. **Validate input.** Accept only YouTube video URLs; canonicalise to `https://www.youtube.com/watch?v=<id>`.
2. **Duplicate check.** Before any download, list `orgURL = "<canonical URL>"` and keep exact matches only (the
   filter folds case; YouTube IDs do not), each confirmed from its full record. Any match, also one made by hand,
   skips the import with that recipe's link (a batch lists it as skipped). A lookup that fails fails the import:
   it never silently goes ahead. `--force` skips the check and publishes a new recipe next to the existing ones,
   never changing or deleting them; if the result is exactly the recipe and cover of a completed publication, the
   publisher returns that recipe instead of a copy (its publication key), so forced retries stay idempotent.
3. **Metadata.** One `yt-dlp --js-runtimes node --skip-download --write-info-json` call; reuse it with
   `--load-info-json`. Enforce duration and size limits here, before any download, and check that the estimated
   peak of the work directory (twice the download while yt-dlp merges, plus the WAV and 64 MiB for the rest) fits
   `RECIPE_MAX_TEMP_DISK_MB` and the free space. The limits (`RECIPE_MAX_VIDEO_MINUTES`, `RECIPE_MAX_DOWNLOAD_MB`,
   `RECIPE_MAX_FRAMES`, `RECIPE_MAX_TEMP_DISK_MB`) can only be lowered: their defaults are the values the prompt
   budget was measured for (ADR 0006).
4. **Transcript.** Manual subtitles in the spoken language if present (no cross-check then); otherwise whisper.cpp
   (`large-v3-turbo-q8_0`, VAD, language from metadata) on 16 kHz mono audio, giving `{start, end, text}` segments.
   Listed manual subtitles that cannot be downloaded or read (for example HTTP 403, an empty or malformed file), or
   that have no spoken lines (only sound tags such as `[Music]`), count as absent, with a warning naming the cause.
   The matching `<lang>-orig` automatic captions (chosen from the cached metadata; never machine-translated tracks)
   are optional: a failed download or parse only leaves them out. They cross-check Whisper in step 6 only when both
   have speech and the language Whisper used shares their primary subtag (`en`, `en-US`); in another language they
   are left out without a warning. When Whisper hears no speech but the captions have lines, Whisper's empty result
   stands (provenance `none`, no transcript language), with a warning that says so. The captions become the transcript
   (provenance `asr-captions`, with a warning naming the cause) only when Whisper is unavailable: `whisper-cli` is not
   installed, or its models cannot be obtained or verified. Without usable captions the import then fails, naming the
   subtitle failure too when there was one. Any other Whisper failure fails the import. The warnings are also printed
   to stderr.
   ADR 0005.
5. **Video and frames.** Prefer H.264 with original audio. Use the existing 480 px height cap for landscape;
   allow portrait formats up to 480 px wide × 854 px high, the same pixel budget as 854×480. Select only direct
   HTTPS formats and force MP4 demuxing in yt-dlp's FFmpeg merger and in `importer/media.py`, with yt-dlp fixups
   disabled, because FFmpeg format autodetection can follow disguised DASH or HLS manifests to local files.
   Sample frames with an FFmpeg `select` filter (exact timestamps; `fps=1/N` mislabels frames), 1280 px longest
   edge for frames that must be read, 768 px for scene judgement, JPEG q≈80.
6. **Synthesis.** Frames are analysed in small batches (≈ 6, labelled `t=<s>s`) into per-frame observations; then
   Ollama `/api/chat` combines the transcript (markers in seconds, delimited as untrusted data), the description and
   those observations, with the recipe schema as `format` (settings in ADR 0004). No tools are exposed to the model.
   With cross-checking captions, a third request (`importer/prompts/caption-check.txt`) compares the draft's ingredients with
   the transcript and the captions (running text without time markers, cut from the end to fit the input budget) and
   lists contradictions, each with a quote from both sources. Code keeps one as a warning only if it names a draft
   ingredient, its quotes differ in more than notation or spelling, and each quote is non-empty, at most 120
   characters and found as whole words and numbers in the text that was sent (the transcript without markers, the
   captions that fit). Both comparisons ignore case, punctuation and character width, and spacing except inside a
   number or a word. Numbers compare by value, read as `validate_draft` reads amounts (`1½` = `1 1/2` = `1.5`, never
   `12`); a number such as `1,500` (1500 in English, 1.5 in Portuguese) grounds a quote only as written, but two single
   amounts differ only if they have no reading in common. Words that differ only in accents or one vowel (`di`/`de`)
   do not count as different. The check is optional: it is skipped when the draft has no ingredients or no caption
   line fits, and a failed request or an unusable reply only loses the check. The captions never reach the recipe
   request: as evidence there they changed the draft (FINDINGS.md §7).
7. **Validation.** pydantic schema plus rules: timestamps within the video duration, non-empty ingredients and
   steps, unknown quantities `null` with a warning, and a warning for each quantity whose source wording
   (`originalText`) is missing from the text synthesis sent or does not state its number and unit (§4). The prompt
   forbids invented quantities; code does not change them, it only warns.
8. **Cover.** When the model chooses a sent recipe frame with reported on-screen text, synthesis prefers a sent
   finished-dish recipe frame without reported text if it scores at least as high. It picks the highest score,
   breaking ties by earliest timestamp. The chosen frame is taken again from the download at its exact pts
   and its own size (longest edge ≤ 1280 px, never upscaled), as PNG without metadata. Mealie re-encodes it to
   WebP. Without a valid choice, a portrait download uses a suitable analyzed frame in preference to a landscape
   or unavailable YouTube thumbnail, ranking finished dishes first. Otherwise use the YouTube thumbnail when
   available (FINDINGS.md §5 and the portrait detail replay).
   **Step pictures** (PROJECT.md §10): a step's validated `imageTimestampSeconds` frame, unless it is the cover's
   or an earlier step's frame, or shows nearly the same shot as the cover frame or the previous step picture (SSIM
   ≥ 0.4 of 160×90 grayscale copies, measured on V1). At most `RECIPE_MAX_STEP_IMAGES` (default 10), one from each
   of that many equal runs. Each is taken again at its exact pts, longest edge ≤ 960 px (never upscaled), WebP q75
   without metadata: Mealie stores assets as uploaded (9–62 KB on V1, FINDINGS.md §5).
9. **Publish.** Resolve or create units and foods. Create or resume a staging recipe, write and verify its
   contents, cover and step pictures, then set the final name and source together. The step pictures are part of
   the publication key; they are uploaded to the staging recipe after its asset list was emptied, embedded by
   their returned file names, and their stored bytes are compared. A failed publish rolls back when possible
   (deleting the recipe deletes its assets); retrying the same recipe, cover and step pictures resumes a leftover
   stage without duplicating its assets, or returns the completed recipe's URL. `recipe publish` sends the step
   pictures kept next to `recipe.json`, so its retry is the same publication.
10. **Clean up.** Remove the work directory on success. On failure keep only `recipe.json` (and the cover and the
    step pictures `step-<n>.webp`, regular files only) for a bounded retry window so publishing can be retried
    without inference: `recipe publish <recipe.json>` holds the directory's lock, calls the publisher, and removes
    the directory on success. `recipe cleanup` removes retained or crash-abandoned work directories once they are
    older than `RECIPE_RETENTION_DAYS`, skipping held ones.

Every import, failed or not, ends with a resource line on stderr (PROJECT.md §9, §18): wall time, peak VRAM, peak RAM
and peak temp disk. A background thread samples the AMD card's VRAM in use (amdgpu sysfs, all processes, as in
FINDINGS.md §6) and the work directory's allocated size every 0.5 s. RAM is `getrusage` peak RSS of the importer and of
its largest subprocess; Ollama's RAM is not included. `recipe storage` reports the local footprint (work root,
Whisper models), then, read-only, the bytes of the three stored WebP files of each recipe the importer published
(canonical YouTube `orgURL` and `extras.importer`); Mealie's database rows are not measurable through the API.
`recipe doctor` checks, read-only, what an import needs (PROJECT.md §13), one `OK`/`WARN`/`FAIL` line each: the
configuration and limits, yt-dlp with Node.js, FFmpeg, whisper-cli and the pinned models (verified, never
downloaded), Ollama with the configured model (`GET /api/version`, `/api/tags`), the GPU lock file, the work root's
access and free space, the log location, Mealie's version (`GET /api/app/about` without the token: below v3.31.0
fails, a version other than 3.31.x warns) and the token's user (`GET /api/users/self`: without `canOrganize` fails, an
admin warns). It exits 1 if a check fails and writes nothing, not even the log.

### Inbox flow

1. A LAN browser submits a YouTube URL. The inbox canonicalises it and queues one active job per video.
2. While a job is due, the inbox is not paused and no job is running, the inbox opens and closes a TCP
   connection to the PC's `recipe-inbox.socket`: at once for a new link, Run now, Retry or Resume, then every
   five minutes, six tries in all, then it waits for one of those actions. Each connection starts one
   `recipe inbox` run, which reports a heartbeat and Ollama status; the page checks Mealie via unauthenticated
   `GET /api/app/about`.
3. If unpaused and a job is due, the PC checks availability, claims one job, runs the normal import under the
   GPU lock and reports the result. Run now makes queued jobs due; failed attempts back off by one day.
   See [ADR 0010](decisions/0010-home-import-inbox.md) for retry and recovery rules and
   [ADR 0011](decisions/0011-inbox-worker-on-demand.md) for the start signal.

### Inbox page

`GET /` renders status and jobs; `?url=` only pre-fills the paste field. Browser actions use form POSTs
to `/submit`, `/pause`, `/resume`, `/run-now`, and `/jobs/<id>/retry` or `/jobs/<id>/remove`, then redirect to `/`.
POSTs require a 12-hour HMAC token (key stored in SQLite) and a matching Origin, or a matching Referer
only when Origin is absent. The page uses origin-only referrers for form navigation and sends none on external links.
All requests except `GET /healthz` require a single exact `Host` in `INBOX_ALLOWED_HOSTS` or receive an empty `421`.

### Inbox worker API

Worker requests are POSTs with `Authorization: Bearer <token>` (`RECIPE_INBOX_TOKEN` on the PC,
`INBOX_WORKER_TOKEN` on the HomeLab) and an `application/json` object of at most 4 KiB.

| Path | Request | Success |
|---|---|---|
| `/api/worker/heartbeat` | `version` (string), `ollama` (`up` or `down`), optional `problem` (string or null), optional `idle` (boolean, defaults to true) | `200` with `paused` and `due` booleans. An idle heartbeat, sent under the worker lock, immediately requeues any running claim without charging an attempt. Send `idle: false` while working. `due` means a job is due and no job is running, regardless of Pause. |
| `/api/worker/claim` | `{}` | `200` with `id` (integer), `url` (canonical YouTube URL) and `claim_id` (string), or empty `204` if no claim is available |
| `/api/worker/jobs/<id>/result` | `claim_id` and `outcome`: `imported` or `skipped` with `recipe_url` under `MEALIE_BASE_URL/`, or `failed` with `reason` | Empty `204`, including a retry of an accepted report for the same claim |

Empty errors: `400` invalid request, `401` invalid or missing token, `404` unknown path or job, `405`
unsupported method, `408` body timeout, `409` stale claim, `413` body too large, `415` wrong media type,
`503` store unavailable. `GET /healthz` is unauthenticated, read-only and returns an empty `200`.

## 4. Recipe contract

The importer owns a small versioned recipe format (`schemaVersion: 1`), independent of Mealie and of the model,
defined once as pydantic models in `importer/recipe.py`. JSON keys are camelCase only (`cookTimeMinutes`, never
`cook_time_minutes`), JSON types are strict (no `"2"` for `2`; `schemaVersion` is the integer `1`, not `1.0` or `true`),
unknown keys are rejected and unknown values are `null`, never guessed. Examples: `tests/fixtures/recipe/`.

- **`RecipeDraft`** is what the model generates. `draft_json_schema()` turns it into the JSON Schema passed to Ollama's
  `format`, and the reply is validated with the same model. The schema keeps to the constructs that gave 37/37 valid
  runs in Phase 0 (inline objects, `["T", "null"]` types, every key required, `additionalProperties: false`; no
  `$ref`/`$defs`, ranges or patterns), and generation raises if a model change would need anything else. Property
  order is generation order: append new fields, do not reorder. Snapshot: `importer/prompts/recipe.schema.v1.json`,
  checked by a test (regenerate with `uv run python -m importer.recipe > importer/prompts/recipe.schema.v1.json`).
- **`Recipe`** (stored as `recipe.json`) is the draft plus what the importer already knows: `schemaVersion`, `source`
  and `provenance`. The model never generates them; `Recipe.from_draft()` combines the two.

| Field | Type | Rule |
|---|---|---|
| `title` | string | English (PROJECT.md §8) |
| `description` | string or null | |
| `servings`, `prepTimeMinutes`, `cookTimeMinutes` | integer or null | Only when stated or directly derivable |
| `ingredients[]` | `name`; `quantity` number or null; `unit`, `notes`, `section` string or null; `optional` boolean; `originalText` string or null | Range: `quantity` is the lower bound, `originalText` keeps the line as stated and `notes` repeats the range. "To taste" or "as needed": `quantity` and `unit` null with the amount in `notes`. A pinch is a count with unit `pinch`. If no amount is stated, `quantity` and `unit` are null |
| `steps[]` | `instruction` string; `timestampSeconds`, `imageTimestampSeconds` integer or null | Link to a sent transcript marker or to the step's own sent recipe frame; image from a sent frame that shows the step |
| `tags` | strings | |
| `coverImageTimestampSeconds` | integer or null | A frame that was sent, showing the finished dish |
| `warnings` | strings | Shown to the user in Mealie |
| `schemaVersion` | `1` | Importer-owned |
| `source` | `type` `"youtube"`; `videoId` (`[A-Za-z0-9_-]{11}`); `url` = `https://www.youtube.com/watch?v=<videoId>`; `channel` string or null | Importer-owned (yt-dlp metadata) |
| `provenance` | `transcript`: `manual-subtitles`, `whisper`, `asr-captions` or `none` ([ADR 0005](decisions/0005-transcript-sources-and-asr-engine.md)); `transcriptLanguage` string or null | Importer-owned |

Numbers are non-negative. Checks that need context belong to validation, not to the type model.

### Validation

`validate_draft()` turns a schema-valid `RecipeDraft` into the `Recipe`, using what synthesis sent and classified
(`SynthesisResult`: transcript markers, frames, non-recipe frames, the evidence text sent) and the video duration
([ADR 0004](decisions/0004-model-and-inference-settings.md)). A usable recipe is repaired rather than lost; nothing is
retried with another model.

| Rule | On failure |
|---|---|
| Title, at least one ingredient and one step | Reject (`RecipeValidationError`): flag the import for manual review |
| Ingredient without a name, step without text | Dropped, with a warning |
| `timestampSeconds` is within the video and exactly matches either a sent transcript marker or the same step's `imageTimestampSeconds` for a sent recipe frame. Links may share a time but cannot precede the last retained link | `null`, with a warning (no guessed nearest marker, and steps stay in order) |
| `imageTimestampSeconds`, `coverImageTimestampSeconds`: a sent frame within the video, not classified non-recipe | `null`, with a warning (the cover falls back to the thumbnail) |
| Quantity glued into the unit (`15cm`, `大さじ2`, `小さじ1/2`, `1 1/2 cups`, `1½ cups`) | Re-split; `大さじ`/`小さじ` become `tbsp`/`tsp`. A glued range (`2〜3片`, `大さじ1〜2`) gives its lower bound as `quantity` and the range as stated in `notes`. If the glued number contradicts `quantity`, the glued text moves to `notes`. Ambiguous separators (`1.500 g`, `1,500 g`), decimal commas (`1,5 kg`), sizes (`1-inch piece`), and nonfinite amounts (`1/0`, hundreds of digits) stay as stated. The repaired recipe is validated again |
| `quantity` null | Warning "Quantity not stated for <name>", generated in code, unless the notes say "to taste", "as needed" or a single pinch (e.g. "1 pinch"). The model's copies are dropped in either case. A model "Quantity not stated for <name>" whose ingredient has a quantity (a sign of an invented one) becomes "Check the quantity of <name>: the model reported it as not stated."; other model warnings stay as written |
| A non-null `quantity` is stated in its `originalText`, which is found in the text the recipe request sent (title, description, transcript lines without markers, recipe frame observations) | Warning only, values unchanged: "Check the quantity of <name>:" then "no source wording was given for it.", "its source wording "…" is not in the video evidence.", or "<quantity> and/or "<unit>" … not in its source wording "…"." Matching uses the caption check's rules (whole words and numbers, numbers by value: `1½` = `1 1/2` = `1.5`, a range by its lower bound, `1,500`/`1.500` by both readings) plus number words in English, Japanese and Portuguese (`half a`, `one and a half`, `2分の1`, `十二`, `uma xícara e meia`) and unit synonyms (`tbsp`: `tablespoon`, `大さじ`, `colher de sopa`; `clove`: `片`, `dente`; other units as written). Measured in FINDINGS.md, "Phase 1 end-to-end" (recipe-cs7.23) |
| A quoted ingredient line ends with a separate measured ingredient (`400 g broccoli …, 1¼ cups water`) | When the entire line was sent, recover the final item if a step explicitly lists it in an `Add` instruction and it isn't already represented. Keep the existing row and its section, and quote the final item for the new row. Recovery is limited to simple English amounts with common mass or volume units; ambiguous amounts, conversions and alternatives aren't split. |
| Frames classified as non-recipe | Warning listing their times. Their content never reaches synthesis, so it cannot contribute ingredients. Model warnings naming one of those times (`t=150s`, `150s`, `02:30`) are dropped, so the content is reported once |

Warnings keep their order (the model's first, then the generated ones) without repeats (ignoring case, spacing and a
final full stop).

### Mapping to Mealie v3.31

Field rules verified in FINDINGS.md §4. `POST /api/recipes {"name"}` creates a staging recipe under a reserved slug
derived from the validated recipe JSON and cover bytes. The publisher PATCHes the contents with the full private
`settings`, uploads the cover by staging slug, and verifies both before setting the final name, source URL and
publication key in one PATCH by UUID. The source URL is absent during staging so the duplicate check cannot pick
up a partial recipe. A retry in the same local work root is serialized with other publishers using that root and
can recover the stage by slug even if the create reply was lost.

| Contract | Mealie | Rule |
|---|---|---|
| `title` | `name` | Set when finalizing by UUID. If the slug is taken, the publisher tries `<title> (n)` first, then `(n) <title>` so the number survives Mealie's 250-character slug limit. It keeps the full title and returns the slug Mealie actually stored |
| `description` | `description` | |
| `servings` | `recipeServings` | Omitted when null |
| `prepTimeMinutes` | `prepTimeSeconds` | × 60; omitted when null |
| `cookTimeMinutes` | `performTimeSeconds` | × 60 (UI "Cook Time"; `cookTime` was removed in v3.31.0); omitted when null |
| prep + cook | `totalTimeSeconds` | Their sum, only when both are known |
| `source.url` | `orgURL` | Canonical `watch?v=` form; duplicate lookups do not match `youtu.be` |
| `source.videoId` | `extras.youtubeId` | Plus `extras.importer: "recipe-importer"`. Lookups compare case-insensitively: re-check the id exactly |
| `source.channel`, `source.url`, `provenance` | `notes[]` entry titled "Source" | Markdown list: channel (when known), video link, transcript origin, e.g. "whisper.cpp transcript (ja)" |
| `warnings` | `notes[]` entry titled "Import warnings" | One list item per warning; no entry when empty |
| `ingredients[].name` | `food: {"id", "name"}` | Foods must exist: the group's full food list is fetched once per publish and matched in the importer by name, plural name or alias (case-insensitive in any script, a name match wins); missing foods are created, and a 409 (a food of exactly that name appeared meanwhile) fetches the list again. Not `queryFilter`: its `=` folds ASCII case only and cannot quote `"`, and Mealie's names are unique only exactly, so a case variant is created as a duplicate rather than answered with 409 (v3.31 source). Mealie links by `id` but requires the record's `name`. Creating needs the user permission "can organize" |
| `ingredients[].unit` | `unit: {"id", "name"}`, or null | Same as foods, also matching abbreviations; English unit records |
| `ingredients[].quantity` | `quantity` | Null stays null; a range sends its lower bound (range strings → 422). Rounded to 3 decimals, as Mealie stores float quantities (`INGREDIENT_QTY_PRECISION = 3`: 1/3 → 0.333, 1/16 → 0.062); the read-back compares at that precision |
| `ingredients[].notes`, `optional` | `note` | `notes`, prefixed with `optional, ` when `optional` is true (Mealie has no optional flag) |
| `ingredients[].originalText` | `originalText` | |
| `ingredients[].section` | `title` | Set on the first ingredient of each run of consecutive ingredients with the same section. A Mealie section runs until the next title, so a run of `null` sections after a named one gets the title "Other"; ingredients before the first named section stay untitled (`section_titles()`) |
| `steps[].instruction`, `timestampSeconds` | `recipeInstructions[].text` | Instruction, a space, then the timestamp link; no link when null |
| `steps[].imageTimestampSeconds` | recipe asset `Step <n>` (`assets[]`) + `<img src="/api/media/recipes/<id>/assets/<file>" width="100%" alt="Step <n>">` after the step text | Only for the chosen step pictures (§3 step 8). `POST /api/recipes/{staging-slug}/assets` (`name`, `icon=mdi-image`, `extension=webp`, `file`); `<file>` is the `fileName` Mealie returns (a plain name is required, as it goes into HTML); the PATCH sends the exact asset list; `width` because `style` is stripped |
| `coverImageTimestampSeconds` | hero image | The chosen frame (one that was sent), taken again from the download at its exact pts and its own size (longest edge ≤ 1280 px, never upscaled) as PNG without metadata; without one the YouTube thumbnail, otherwise no cover (§3 step 8, FINDINGS.md §5). `PUT /api/recipes/{slug}/image` (slug only; by id → 500); Mealie stores WebP variants (≈ 78 KB for 854×480) |
| `tags` | `tags: [{"name"}]` | Mealie matches an existing tag by name (SQLite `lower()`), then by python-slugify slug, or creates one. The importer computes the same slug for Latin script, accents folded ("Jalapeño" → `jalapeno`, "Straße" → `strasse`), to send tags sharing a slug once and to verify them; tags in other scripts are verified by name only |
| `title` | `recipeCategory: [{"id", "name"}]` or `[{"name"}]` | At staging, file a clearly named dish under one category. Reuse an existing equivalent category by ID and stored name or send the canonical name to Mealie. Verify the category with the rest of the staged and finalized contents; see [category policy and preview](CATEGORY-BACKFILL.md) |
| — | `settings` | Always the complete object, `public: false` (a partial one resets the rest, FINDINGS.md §4) and `showAssets: false` (the only assets are the step pictures, already shown in their steps) |
| `schemaVersion` | — | Stays in `recipe.json` |

### Timestamp links

- When a timed transcript is sent, the synthesis prompt asks for the marker where the step is described,
  or a null link. If no timed transcript is sent, it asks for the exact time of the frame that shows the
  action for both the link and image, or a null link if no frame fits.
  This extends [ADR 0004](decisions/0004-model-and-inference-settings.md)'s exact-marker check to the
  corresponding sent frame marker. Validation checks times, range and order; it does not judge the
  meaning of the narration or invent links from images.
- Built in code by `timestamp_link(video_id, seconds)`, never by the model:
  `[▶ MM:SS](https://www.youtube.com/watch?v=<id>&t=<s>s)`; from one hour on the label is `H:MM:SS`. `t` is always
  whole seconds: 188 → `[▶ 03:08](…&t=188s)`, 3723 → `[▶ 1:02:03](…&t=3723s)`.
- The video id must match `[A-Za-z0-9_-]{11}` before it enters a URL, so it cannot break out of the markdown link.
- Mealie renders the link and opens it in the same tab; clicking any link in a step also marks the step done
  (FINDINGS.md §4).

## 5. Inference policy

- Model: `gemma4:12b` ([ADR 0004](decisions/0004-model-and-inference-settings.md)): ≈ 9.0–9.3 GiB VRAM, ~140 tok/s,
  37/37 schema-valid runs, 12–17 s per recipe request. Fallback candidate `qwen3.5:9b` (recipe-dy1.11).
  `qwen3.8:27b` does not fit in VRAM; `mimo-v2.6` invented ingredients.
- Ollama's default context on this 16 GB card is 4096 tokens: always use one fixed `num_ctx`, because a different
  value reloads the runner. It is 32768 on every request ([ADR 0006](decisions/0006-context-size-for-long-videos.md),
  +0.4 GiB). A request's evidence must fit `num_ctx` minus the 4096-token reply reserve (28,672 tokens). Ollama has
  no tokenize endpoint, so fitting starts with an estimate (ASCII letters and spaces ÷ 3; each digit, punctuation
  mark, newline and other character one token; one more for a letter right after a digit). If the estimate is over
  budget, a one-token probe must return a positive `prompt_eval_count` within budget before the request can proceed
  ([ADR 0007](decisions/0007-exact-prompt-budget-probes.md)). The recipe is checked before frame analysis and with
  the final observations. If necessary, transcript lines are merged into spans of less than 15 s. If neither form
  fits, the import is flagged for manual review. The optional caption check tries all captions first, then at most
  one estimate-selected shorter prefix, which it also probes. A successful final probe and its real request are
  consecutive under the GPU lock. Real replies still check Ollama's prompt count and report a full context.
- One video at a time; ASR and inference never run concurrently. `keep_alive` short during a batch, then unload
  (`keep_alive: 0`).
- GPU offload is verified from the server log and amdgpu sysfs, not `ollama ps` (misreports gemma4 with its draft
  model).

## 6. Security

- Ollama stays on `127.0.0.1`. Mealie's AI providers stay unconfigured.
- Mealie is published on the HomeLab LAN address only (Docker bypasses ufw), `ALLOW_SIGNUP=false`, `HOST_IP=""`,
  default admin changed on first start, pinned version ≥ 3.31.0. No router port forwarding. The main computer has
  one inbound port, for the inbox's start signal (TCP 9927, no data, allowed from the HomeLab only; ADR 0011);
  the importer itself listens on no port. Mealie is plain HTTP on a trusted LAN. Setup, checks and the steps
  after a network change: README.md, "Network and firewall".
- The inbox adds one HTTP port bound only to the HomeLab LAN address. The page has no login; browser POSTs
  require CSRF and Origin checks, and GET never mutates state. It escapes HTML, uses no JavaScript and sets
  restrictive headers and request limits. The worker API requires a separate Bearer token; the inbox holds
  no Mealie credentials. See [ADR 0010](decisions/0010-home-import-inbox.md).
- The importer uses a dedicated non-admin Mealie user with **Can organize group data** (`canOrganize`) to create
  missing units and foods. Its token comes from an env file outside git and is never logged or given to a model.
- Local diagnostics use a rotating XDG state log for operation names, IDs, timings, sizes and outcomes.
  Logs exclude request and recipe bodies, tool output and transcripts, and redact tokens, authorization headers and URLs.
  The CLI opens it around every command that does work (not `doctor`), with the configured token for redaction; a
  log that cannot be written gives one warning and never fails the command.
- The CLI pushes bytes; Mealie never fetches from the LAN (its SSRF protection would refuse anyway).
- Subprocesses run with argument lists (no shell). URLs and paths are validated; cleanup never leaves the managed work
  root.
- Captions, descriptions and on-screen text are untrusted: delimited in prompts, never able to trigger actions.
- `/api/media/*` in Mealie is unauthenticated: acceptable on a trusted LAN only.

## 7. Code layout

A uv project with a few cohesive modules, no layers or interfaces without a second implementation:

```text
importer/        __main__.py (module entry point), cli.py (argparse), config.py (environment and env-file settings),
                 sources.py (yt-dlp), media.py (FFmpeg), transcript.py (captions, ASR),
                 synthesis.py (Ollama), gpu.py (shared GPU lock), recipe.py (contract + validation),
                 mealie.py (client), workdir.py (temp + cleanup)
importer/prompts/ prompt templates (versioned with the schema)
tests/           pytest
deployment/      Mealie compose for the HomeLab
```

## 8. Dependencies and licences

Verified 2026-11-27 against official LICENSE files or package metadata. All permit personal self-hosting.

| Component | Version | Licence | Role |
|---|---|---|---|
| Mealie | v3.31.0 | AGPL-3.0 | Recipe library (used unmodified) |
| Docker Engine / Compose | 29.x / 5.x | Apache-2.0 | HomeLab runtime |
| Podman | 6.1.4 | Apache-2.0 | Local test runtime only |
| Ollama (+ bundled llama.cpp, ggml) | 0.40.18 | MIT | Local inference |
| Gemma 4 12B weights | gemma4:12b Q4_K_M | Apache-2.0 | Multimodal model |
| yt-dlp (+ bundled yt-dlp-ejs) | 2026.11.23 | Unlicense | Source retrieval |
| Node.js | 26.12 | MIT | JavaScript runtime for yt-dlp |
| FFmpeg (Arch build) | 9.0.2 | GPL-3.0 (LGPL-2.1+ upstream, GPL build options) | Media processing |
| whisper.cpp (`whisper-cpp` + `ggml`/`ggml-vulkan` packages) | 1.9.5 / 0.26.0 | MIT | Speech transcription |
| Whisper large-v3-turbo weights / Silero VAD | q8_0 / v6.2.0 | MIT / MIT | Transcription models |
| Python | 3.14 | PSF-2.0 | Importer runtime |
| uv | 0.13.10 | MIT or Apache-2.0 | Project and environment management |
| pydantic | 2.x | MIT | Contract and validation |
| httpx (+ certifi) | 0.29.x | BSD-3-Clause (certifi MPL-2.0) | HTTP client |
| pytest | — | MIT | Tests |
| Pillow (only if needed) | 13.x | MIT-CMU (HPND) | Image fallback |
| Beads `bd` (+ embedded Dolt) | 1.3.4 | MIT (Dolt Apache-2.0) | Development task tracking only |
| OpenCode | 2.4.2 | MIT | Optional development agent / UI |

## 9. Open questions (tracked in Beads)

- HomeLab inventory, deployment and backups: recipe-xxq.5, recipe-evb.6, recipe-i8j.4.
- Off-machine durability for git and Beads: recipe-xxq.11.
