# 0002 — Implementation language: Python

- Status: Accepted
- Date: 2026-11-27
- Task: recipe-xxq.8

## Context

The importer is a small CLI on the main computer. Its work is orchestration: run yt-dlp, FFmpeg and whisper.cpp as
subprocesses, call Ollama and Mealie over HTTP, validate JSON, resize and encode a few images, and clean up temporary
directories (docs/PROJECT.md §5, §16). No machine-learning framework is needed. The owner is an experienced C# and Java
engineer; PROJECT.md asks for the simplest maintainable implementation in Python or C#.

Main computer state (2026-11-27): Python 3.14.8 and uv 0.13.10 are installed; the .NET 10 runtime is installed but no
.NET SDK, so C# would first require a system package installation.

## Decision

Use Python (3.12 or newer), managed as a uv project, with the smallest dependency set that keeps the code clear:

| Need | Choice | Why |
|---|---|---|
| CLI parsing | `argparse` (stdlib) | A handful of subcommands; no dependency needed |
| Subprocesses | `subprocess` with argument lists (stdlib) | No shell, so no injection; tools stay independently updatable |
| HTTP (Ollama, Mealie) | `httpx` | Multipart image upload and timeouts without hand-written plumbing |
| Recipe contract + validation | `pydantic` v2 | One typed model gives both validation and the JSON Schema passed to Ollama's `format` |
| Images | FFmpeg (already required) | Frame extraction, scaling and encoding. Mealie re-encodes the cover itself (ADR 0003). Add `Pillow` only if FFmpeg proves insufficient for step images |
| Temp dirs, cleanup, logs | `tempfile`, `shutil`, `pathlib`, `logging.handlers.RotatingFileHandler` (stdlib) | Covers PROJECT.md §11–§12 |
| Tests | `pytest` | Standard |

yt-dlp is invoked as a subprocess rather than imported, so the importer does not pin or patch it.

Licences are recorded and verified in docs/ARCHITECTURE.md (task recipe-xxq.6).

## Alternatives considered

- **C# (.NET 10)**: strong typing and the owner's primary language; `System.CommandLine` is stable (2.0 since
  2025-11, 3.0 since 2026-11) and `System.Text.Json` can export JSON Schemas. Rejected for now mainly because building
  anything needs the .NET SDK, a system package that is not installed. Secondary friction: schema *validation* needs a
  third-party library (NJsonSchema is MIT; JsonSchema.Net binaries carry a maintenance-fee EULA), and image libraries
  are either conditionally licensed (ImageSharp, Six Labors Split License) or need native assets (SkiaSharp, MIT).
  Nothing in the workload benefits from .NET.
- **Shell scripts**: too fragile for validation, retries and cleanup guarantees.

## Consequences

- Type hints plus pydantic models keep the code readable to a C#/Java engineer; modules stay few and cohesive (no
  layers, repositories or interfaces without a second implementation).
- The recipe JSON Schema is generated from the pydantic model, so the schema given to the model and the validator
  cannot drift apart.
- Python 3.14 wheels exist for the dependencies (pydantic-core 2.50.5 cp314; Pillow 13.0.0 cp314 with WebP, if ever
  needed), checked on PyPI 2026-11-27. Transitive licences are all OSI open source (e.g. certifi MPL-2.0 via httpx,
  typing-extensions PSF-2.0). Pin versions in `uv.lock`.
- The console command is `recipe`, as in PROJECT.md §13; the OpenCode allowlist must use the same name.
