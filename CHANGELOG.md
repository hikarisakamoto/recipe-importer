# Changelog

This changelog follows [Keep a Changelog](https://keepachangelog.com/en/1.1.0/).

## [0.5.0] - 2026-12-21

### Added

- `RECIPE_CA_FILE`: a PEM bundle trusted for HTTPS to Mealie and the inbox instead of the built-in list, for a
  reverse proxy with your own certificate authority. It works the same from a shell and from the socket's service;
  until now only the Mealie clients could be pointed at one, through `SSL_CERT_FILE`.
- The inbox can sleep behind a reverse proxy that wakes it ([README](README.md#let-the-inbox-sleep)): the worker
  waits up to 75 seconds for each inbox reply instead of 3, so the request that wakes it does not time out.

### Fixed

- The inbox stops at once on SIGTERM. As the container's PID 1 it ignored the signal and was killed after ten
  seconds.

## [0.4.0] - 2026-12-21

### Changed

- The inbox worker runs on demand instead of every minute
  ([ADR 0011](docs/decisions/0011-inbox-worker-on-demand.md)). The systemd user timer is replaced by a socket unit
  (`recipe-inbox.socket`, TCP 9927) that starts one `recipe inbox` run per connection; nothing of the importer runs
  on the PC in between. The inbox opens that connection while a job is due: at once for a new link, Run now, Retry
  or Resume, then every five minutes, six tries in all, then it waits for Run now. New inbox settings
  `INBOX_WORKER_START` (`<pc-ip>:9927`; unset, the inbox never connects to the PC), `INBOX_WORKER_START_INTERVAL`
  and `INBOX_WORKER_START_TRIES`; the page shows a **Start signal** line. To update: replace the PC's units and add
  one firewall rule ([README](README.md#set-up-the-inbox)), then set the address on the HomeLab
  ([deployment/README.md](deployment/README.md#start-signal)).
- The inbox page shows the PC as `last seen …` instead of `offline, last seen …` between runs.

### Removed

- `deployment/systemd/recipe-inbox.timer` and `recipe-inbox.service`.

## [0.3.2] - 2026-12-11

### Fixed

- A TERM, HUP or INT, or an error, after the nightly backup has started Mealie and the Inbox again (during its
  health check) no longer ends the run without any line in `backup.log`: it logs one error line naming the complete
  archive. The archive and the services were already fine.

## [0.3.1] - 2026-12-11

### Fixed

- The nightly backup no longer leaves Mealie and the Inbox stopped when TERM, HUP or INT ends it (Debian and
  Ubuntu's `sh` skips the cleanup on a signal). After a kill, or a shutdown during the backup, a new
  `backup.sh --recover` cron line starts them at boot. Otherwise the next backup starts them. Runs no longer
  overlap. Update with the steps in [deployment/README.md](deployment/README.md#nightly-backups): the script
  first, then the `@reboot` line.

## [0.3.0] - 2026-12-11

### Added

- File clearly named dishes under a Mealie category when publishing through the CLI or Inbox. Reuse an
  equivalent category when available, preserve recipe tags, and leave ambiguous titles unfiled.
- Add a [read-only preview](docs/CATEGORY-BACKFILL.md) for missing categories on previously imported recipes.

## [0.2.3] - 2026-12-05

### Added

- Add an operator-only [metric backfill workflow](docs/METRIC-BACKFILL.md) with a read-only preview,
  backup checks, verified edits, and guarded rollback for existing Mealie recipes.

### Fixed

- Include mL for liquid quantities in new recipes when the source provides a conversion or identifies
  the measuring convention. Flag unresolved amounts instead of guessing a cup size or density.
- Recognize oven settings within mixed-method instructions and preserve the rest of the step when
  backfilling. Leave ambiguous temperatures and unsupported liquid conversions for review.

## [0.2.2] - 2026-12-05

### Fixed

- Normalize supported temperatures to °C, liquid volumes to mL, and weights to g in new CLI and Inbox imports.
  Keep cup and spoon equivalents when useful and include grams when the recipe evidence supports them. Flag
  ambiguous or conflicting measures for review rather than guessing.

## [0.2.1] - 2026-12-05

### Added

- Add `deployment/backup-copy.sh` to copy completed nightly Mealie backups to a private directory on an external
  disk. It verifies new copies before making them available, rechecks retained copies before pruning, and keeps
  the newest 14 by default. Get the helper from a checkout of the release tag or GitHub's generated source archive.

### Fixed

- Retry a recipe reply that hits Ollama's 4,096-token output cap once with an 8,192-token limit and the same prompt,
  if Ollama's exact prompt count leaves enough context. If the retry cannot fit or also hits the cap, flag the
  import for manual review.
- Recover narration with one full Whisper decode in the supported metadata language when voice activity detection
  finds speech in a probe, neither language probe is confident, and matching original automatic captions contain
  text. The captions remain separate evidence. This recovered Marathi narration in the Kingfish Short, but also
  produced false transcript text on two music clips: a konnakol duet and *111 instruments... 111 seconds*.

## [0.2.0] - 2026-12-03

### Added

- Show import progress on stderr, including live stage timers in terminals, Whisper downloads, frame batches
  and GPU lock waits.
- Use up to two uploader comments as recipe evidence for explicit YouTube Shorts links or videos with a blank
  description, and record the supplied comment counts in the recipe's Source note.
- Add an optional LAN-only home inbox with a web page for submitting links and managing a persistent queue
  even while the import computer is off.
- Add `recipe inbox` to process due home inbox jobs on the main computer, with optional Ollama start and stop commands.
  The queue retries failures and recovers interrupted imports without counting them as failures.
- Add Docker Compose setup for the inbox alongside Mealie and systemd user units for automatic polling
  without logging idle polls.

### Changed

- Sample frames more densely on videos up to one minute to catch quick cooking steps and on-screen text.
- Preserve more detail in portrait videos such as Shorts by allowing downloads up to 480 × 854 pixels. When
  synthesis has no selected cover and the YouTube thumbnail is landscape or missing, prefer a suitable portrait frame.
- Include the inbox database in the HomeLab's nightly backups when the inbox is installed.

### Fixed

- Recover a missing measured ingredient at the end of a shared evidence line when the method explicitly adds it.
- Read a hyphen attached to a quantity at the start of a list item as a list marker when the evidence supports it.
- Accept signed FFmpeg SSIM scores so a dissimilar frame with a negative score does not stop step-picture selection.

## [0.1.0] - 2026-12-02

### Added

- Import YouTube cooking videos into a self-hosted Mealie library, one video or a sequential batch of URLs at a time.
- Extract ingredients and steps with local Ollama inference using video frames, descriptions and transcripts.
  Use manual subtitles when available, with local Whisper transcription and automatic captions as fallbacks.
- Publish a cover, selected step pictures and timestamped video links when available. Skip previously imported
  videos by default.
- Check the setup with `recipe doctor`, retry publication from saved artifacts with `recipe publish`, and
  inspect or clean up retained files with `recipe storage` and `recipe cleanup`.
- Distribute the MIT-licensed CLI, including its prompts and schema snapshots, as a wheel and source archive.

Extraction can miss or misread ingredient amounts, omit details, or choose inaccurate timestamps. See the
[end-to-end accuracy findings](docs/FINDINGS.md#accuracy-of-the-published-recipe-data) for known limitations.

[0.5.0]: https://github.com/hikarisakamoto/recipe-importer/releases/tag/v0.5.0
[0.4.0]: https://github.com/hikarisakamoto/recipe-importer/releases/tag/v0.4.0
[0.3.2]: https://github.com/hikarisakamoto/recipe-importer/releases/tag/v0.3.2
[0.3.1]: https://github.com/hikarisakamoto/recipe-importer/releases/tag/v0.3.1
[0.3.0]: https://github.com/hikarisakamoto/recipe-importer/releases/tag/v0.3.0
[0.2.3]: https://github.com/hikarisakamoto/recipe-importer/releases/tag/v0.2.3
[0.2.2]: https://github.com/hikarisakamoto/recipe-importer/releases/tag/v0.2.2
[0.2.1]: https://github.com/hikarisakamoto/recipe-importer/releases/tag/v0.2.1
[0.2.0]: https://github.com/hikarisakamoto/recipe-importer/releases/tag/v0.2.0
[0.1.0]: https://github.com/hikarisakamoto/recipe-importer/releases/tag/v0.1.0
