# 0005 — Transcript sources and ASR engine

- Status: Accepted (amended 2026-12-01 and 2026-12-03)
- Date: 2026-11-28
- Tasks: recipe-dy1.7, recipe-dy1.10, recipe-2ns.21, recipe-2ns.23, recipe-822.11

## Context

PROJECT.md §7 prefers existing accurate subtitles and uses Whisper as a fallback. Phase 0 tested three real cooking
videos (docs/FINDINGS.md §5, §7):

- None had manual subtitles. YouTube's ASR captions (`<lang>-orig`) downloaded reliably; machine-translated tracks
  always failed with HTTP 429.
- whisper.cpp v1.9.6 (Vulkan) with `ggml-large-v3-turbo-q8_0` and Silero VAD transcribed 10-minute videos in
  12–17 s (+1.1–1.3 GiB VRAM). It matched or beat the ASR captions: English quantities 18/18 vs 17/18 against the
  creator's written recipe; Japanese ingredient names 11/11 vs 8/11 (one numeric mishearing). With VAD the
  music-only video produced no text.
- Ollama 0.40.18 audio input (`/v1/audio/transcriptions`, `gemma4:12b`) was evaluated as a single-runtime alternative
  and failed: the full Japanese file aborted with HTTP 500 (all chunks lost), it substituted plausible but wrong recipe
  words ("2合" → "250ml"), wrote refusal text as the transcript of the music-only video, gives one timestamp per
  ~30 s chunk, and llama.cpp marks its audio support experimental.

## Decision

Transcript source per video, in order:

1. **Manual subtitles** in the spoken language, when present (human-made, timed).
2. Otherwise **whisper.cpp** `large-v3-turbo-q8_0` with `--vad` (Silero v6.2.0), `-l` set from the video's
   language metadata, segment-level timestamps (`transcription[].offsets`).
3. The `<lang>-orig` ASR captions are kept as a **cross-check** for quantities and names (and as the transcript only
   if whisper.cpp is unavailable). Never use machine-translated caption tracks.

Amendment 2026-12-01 (recipe-2ns.21 and recipe-2ns.23, owner decisions): listed manual subtitles that cannot be
downloaded or read (for example an HTTP 403 refusal such as YouTube's PO-token requirement, or an empty or malformed
file), or that have no spoken lines once sound tags such as `[Music]` are dropped, count as absent. The import
continues with points 2 and 3 unchanged, and a warning naming the cause is printed and added to the recipe's warnings.
If whisper.cpp is then unavailable and the captions cannot be used either, the import fails with a message naming both
causes.

Amendment 2026-12-03 (recipe-822.11, owner decision): If Silero finds speech in at least one of the first and
centered language-probe windows, but neither Whisper language guess reaches 0.60, try one full decode with the
metadata language and unchanged VAD. Do this only when Whisper supports that language and a matching original
`<lang>-orig` ASR track was downloaded and parsed with spoken lines. Keep language-disagreement warnings. A
confident probe follows the existing language selection; two VAD-negative probes or a VAD-negative full decode
still yield no speech. Captions authorize the attempt and remain cross-check evidence under point 3; empty results
and decode failures do not promote them to the transcript.

The video description and on-screen text remain separate evidence; quantities are cross-checked across sources.

whisper.cpp is installed from the system packages `whisper-cpp` and `ggml-vulkan` (no user-space builds, per
AGENTS.md). The model files (~0.9 GB) are application data managed by the importer, not system packages.

whisper.cpp and Ollama never run at the same time: transcription first, then inference.

## Alternatives considered

- **ASR captions only**: zero extra software, but less accurate for Japanese and absent on some videos.
- **Ollama audio (gemma4:12b)**: one runtime fewer, rejected for the failures above. Revisit only if the endpoint
  gains partial results, VAD/no-speech signals, finer timestamps and a configurable context.
- **faster-whisper / Python bindings**: CPU-only on this AMD GPU or extra dependencies; no advantage.

## Consequences

- A second local inference runtime (whisper.cpp) exists alongside Ollama, justified by the measured accuracy and
  robustness gap. Both are system packages.
- Code must handle: VAD-run token offsets are not on the real timeline (use segment offsets only); `-l auto` locks to
  the first 30 s. The low-confidence retry can recover narration but can also decode music or the wrong language,
  and recovered segment spans can be too wide for precise step links.
- Step timestamps from VAD segment starts are within ~0.5 s for English and ~1–2.5 s for Japanese, sufficient for
  "jump to step" links.
- Since the 2026-12-01 amendment, listed subtitles that cannot be downloaded or read no longer fail the import, and
  subtitles without spoken lines no longer leave the recipe without a transcript: such a video costs a Whisper run
  like one without subtitles, and its recipe says why in its warnings.
