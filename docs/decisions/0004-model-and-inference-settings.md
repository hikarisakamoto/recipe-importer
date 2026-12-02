# 0004 — Model and inference settings

- Status: Accepted (fallback evaluated 2026-11-28: none); Superseded in part by [0006](0006-context-size-for-long-videos.md) (num_ctx)
- Date: 2026-11-27, updated 2026-11-28
- Task: recipe-dy1.8, recipe-dy1.11

## Context

Inference runs on the main computer's RX 9070 XT (16 GiB, Vulkan) through the existing Ollama installation
(0.40.18 since 2026-11-27, re-verified: 49/49 layers plus the 5 MTP draft layers on Vulkan, same VRAM, generation
≈ 1 % slower than 0.40.7, not material). The desktop itself holds 2.1–3.4 GiB of VRAM. Measurements: docs/FINDINGS.md §6.
PROJECT.md §9 asks for a model that fits comfortably in VRAM, bounded context, few image tokens and no CPU offload.

## Decision

**Model:** `gemma4:12b` (Apache-2.0, already installed).
It runs fully on the GPU in ≈ 9.0–9.3 GiB (fdinfo, num_ctx 16384–32768), generates 139–145 tok/s under a JSON schema, produced schema-valid output in
37/37 runs on 0.40.7 and 15/15 on 0.40.18, read on-screen text well (28/28, 12/12; small Japanese text 10–11/11 exact,
11/11 fuzzy at 1280 px) and never invented a quantity in the no-invention tests (45/45 null on 0.40.18). On-screen
text is evidence to cross-check against the description and transcript, not verbatim truth. A full recipe request takes 12–17 s.

**Request settings (native `POST /api/chat`):**

| Setting | Value | Why |
|---|---|---|
| `think` | `false` | Thinking adds latency and is not needed for extraction |
| `options.temperature` | `0` (plus a fixed `seed`) | Repeatable output (first run after a reload may differ slightly) |
| `options.num_ctx` | `16384`, the same on every request | Default on a 16 GB card is 4096 (truncation); a different value reloads the model. 32768 costs only +320 MiB if ever needed |
| `options.num_predict` | bounded (≈ 4096) | Caps runaway generation |
| `format` | JSON Schema generated from the recipe contract | Constrained output; still validated in code |
| `keep_alive` | short window (e.g. `10m`) during a batch, then `0` | Reuse within a batch; give VRAM back to the desktop afterwards (unload 1.5 s, reload 2.5–3 s) |

Per-request settings are used instead of a derived Modelfile, so the user's Ollama model store is not modified.

**Inputs:**

- Transcript markers are given **in seconds** (`[188s]`). With `[mm:ss]` the model concatenated digits (03:08 → 308).
- Frames are separate messages labelled `Frame at t=<s>s`. Frames that must be read (on-screen text, quantities) are
  sent at 1280 px longest edge (≈ 426 tokens each); 768 px (≈ 165 tokens) is enough for scene and cover judgement.
  A 480p download is sufficient because model input size, not source resolution, decided OCR accuracy.
- Frames are analysed in small batches (≈ 6 per request) into per-frame observations; synthesis then combines
  transcript, description and those observations, which keeps every request well inside 16k tokens.

**Validation rules the model cannot be trusted with (enforced in code):** every step timestamp must equal a marker
that was sent; every image/cover timestamp must be one of the frames that was sent (null otherwise); quantities and
units are re-split deterministically (e.g. `15cm`, `大さじ2`); frames classified as non-recipe (web pages, adverts)
never contribute ingredients; "Quantity not stated" warnings are generated in code from `null` quantities (the model
omitted some on 0.40.18). A draft that fails validation is flagged for manual review, not retried with another model.

## Alternatives considered

- **qwen3.8:27b**: most accurate (flagged a foreign recipe list, 12/12 small Japanese text) but does not fit in VRAM
  (34 % on CPU), 8–9 tok/s, ~130 s per 6-frame batch. Possible future optional "slow accurate pass", not the default.
- **qwen3.5:9b** (evaluated 2026-11-28 on 0.40.18, rejected as fallback): less VRAM (6.7 GiB) and 12/12 small Japanese
  text at 768 px, but it returned 1 of ~18 ingredients in the transcript+frames case, invented a quantity
  and a cover timestamp, produced step timestamps matching no marker, mislabelled frames at 1280 px, ran ~1.75× slower
  (81 tok/s) and costs ~2.2× image tokens per frame (outputs are deterministic at temperature 0, so each
  failure is one observation; each alone disqualifies it).
- **mimo-v2.6:9b** (works on 0.40.18): no longer invents quantities but drops or merges ingredients (13 of 18), writes
  few warnings, 59 tok/s, 9.7 GiB. Rejected.
- **No fallback model**: a second model adds maintenance and VRAM churn without better results.

## Consequences

- One model resident at a time (~9 GiB), leaving headroom for the desktop; no CPU offload.
- Accuracy gaps that remain: unflagged text from non-recipe frames and occasional unit-splitting errors — handled by
  validation and post-processing in the vertical slice (recipe-cs7.6, recipe-cs7.7).
