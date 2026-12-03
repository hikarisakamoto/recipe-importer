# 0003 — Custom extractor on the main computer; Mealie as a passive publishing target

- Status: Accepted
- Date: 2026-11-27
- Task: recipe-evb.2

## Context

PROJECT.md §6 asks whether existing software can eliminate custom code. Mealie (v3.31.0, 2026-11-13) has a native
video import (since v3.13.0) reachable through `POST /api/recipes/create/url` and the "Import with AI" workflow
(`/api/recipes/create/ai`). Its AI providers are configured per group in the database (no `OPENAI_*` environment
variables since v3.19.0) and work with any OpenAI-compatible endpoint, including Ollama.

What the native import does, per source review of v3.31.0 (verified by an independent check):

- yt-dlp downloads audio only (32 kbps mono MP3) plus subtitles requested only in en/fr/es/de/it.
- The subtitle parser drops all cue timings; transcription returns plain text. The model sees title, description and an
  untimed transcript.
- No video frames are used. The cover is the yt-dlp thumbnail. Steps have no images or timestamps. Ingredients are
  stored as unparsed text lines.
- An audio provider must be configured even when subtitles exist. On failure, `/create/ai` silently falls back to
  reading the page HTML.
- The Mealie image ships no JavaScript runtime for yt-dlp (YouTube now requires one) and pins yt-dlp to Mealie's
  release cycle (open issue #9051: degraded extraction, HTTP 429 on subtitles).
- Mealie on the HomeLab would need Ollama on the main computer to listen on the LAN. Ollama has no authentication.

## Decision

1. Do **not** use Mealie's native video import or AI providers. Leave Mealie's AI providers unconfigured.
2. Extraction runs on the main computer in the `recipe` CLI: yt-dlp (with `--js-runtimes node`) for metadata and
   `<lang>-orig`/manual captions, FFmpeg for frames, local ASR fallback, and Ollama on `127.0.0.1` for multimodal
   synthesis into our own versioned recipe schema.
3. Mealie is the passive publishing target and the library. The CLI pushes finished data and image **bytes** over the
   LAN with an API token. Mealie owns storage, search, UI, auth, the WebP variants of the hero image, and markdown
   rendering of timestamped links in steps.

## Requirements the native import cannot meet

| Requirement (PROJECT.md §1, §7, §8) | Native import |
|---|---|
| Step timestamps and timestamped links | Impossible: timings stripped before the model call |
| Finished-dish picture chosen from frames; step pictures | Impossible: no frames (thumbnail only) |
| Quantities shown on screen | Impossible: no frames or OCR |
| Japanese videos | Weak: no `ja` subtitles requested; depends on audio transcription |
| No invented data | Prompt-level only; schema says "make your best guess" for the name; no validation |
| Ollama bound to localhost | Violated: Mealie on the HomeLab must reach Ollama over the LAN |

## Alternatives considered

- **Native import as the whole pipeline**: zero code, but it fails the requirements above.
- **Native import plus custom post-processing** (add timestamps and images afterwards): needs the same frame, caption
  and model work as the custom pipeline, plus a second LLM pass and the LAN exposure. No savings.
- **`/api/recipes/create/html-or-json` as the publishing path**: it expects a native Mealie export (slug, group id,
  ingredient reference ids) or schema.org data; the plain recipe CRUD endpoints are simpler and give full control.
  Settled hands-on in recipe-evb.3.

## Consequences

Superseded in part by [ADR 0010](0010-home-import-inbox.md): the home import inbox has a small web UI and its
own queue database. Mealie remains the recipe library and passive publishing target.

- Custom code is limited to the extraction glue and a small Mealie client; no web UI, database or image service.
- Mealie works identically whether the main computer is on or off; imports only run when it is on.
- Hero images are uploaded as high-quality JPEG/PNG (no own WebP step, to avoid double lossy compression). Step images
  are stored byte-for-byte as recipe assets, so the CLI resizes and encodes those itself.
- Mealie's `nlp` ingredient parser ships an English model only. Structured quantities, units and foods come from our own
  schema rather than from Mealie's parser.
- An optional accuracy baseline against native import is tracked (recipe-evb.7) but is not required.
