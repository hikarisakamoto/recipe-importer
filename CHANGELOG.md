# Changelog

This changelog follows [Keep a Changelog](https://keepachangelog.com/en/1.1.0/).

## [Unreleased]

### Added

- Add a separate script that copies the HomeLab's nightly backups to a private directory on an external disk.
  It verifies each new copy before publishing it, rechecks every kept copy on each run before pruning, and keeps
  the newest 14.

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

[0.2.0]: https://github.com/hikarisakamoto/recipe-importer/releases/tag/v0.2.0
[0.1.0]: https://github.com/hikarisakamoto/recipe-importer/releases/tag/v0.1.0
