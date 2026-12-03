# Changelog

This changelog follows [Keep a Changelog](https://keepachangelog.com/en/1.1.0/).

## [Unreleased]

### Added

- Show import progress on stderr, including live stage timers in terminals, frame batches and GPU lock waits.
- Use up to two uploader comments as recipe evidence for explicit YouTube Shorts links or videos with a blank
  description, and record the supplied comment counts in the recipe's Source note.
- Add `recipe inbox` to process due home inbox jobs on the main computer, with optional Ollama start and stop commands.
- Add systemd user units and setup instructions for polling the inbox automatically, without logging idle polls.

### Changed

- Sample frames more densely on videos up to one minute to catch quick cooking steps and on-screen text.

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

[0.1.0]: https://github.com/hikarisakamoto/recipe-importer/releases/tag/v0.1.0
