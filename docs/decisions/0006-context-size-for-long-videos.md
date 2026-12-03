# 0006 — Context size for long videos

- Status: Accepted
- Partly superseded by 0007: [Exact prompt budget probes](0007-exact-prompt-budget-probes.md) (estimate-only fitting)
- Date: 2026-12-01
- Task: recipe-cs7.22
- Amended 2026-12-03: recipe-i8j.65 (one larger reserve for a capped recipe reply)
- Supersedes in part: [0004](0004-model-and-inference-settings.md) (`num_ctx`; everything else in 0004 stands)

## Context

ADR 0004 set `num_ctx` 16384 on every request. The recipe request must fit `num_ctx − num_predict` = 12,288 tokens,
checked with an estimate before the request, because Ollama keeps no room for the reply: it rejects a prompt longer
than `num_ctx` (HTTP 400) and stops a reply when the context is full (corrected in recipe-cs7.43; this sentence said
that Ollama does not report a prompt that is too long). Three long
test videos approved by the owner were measured on the real pipeline (docs/FINDINGS.md §6, "Long videos against the
16k context"): L1 carrot pecan cake (1466 s), L2 croissants (1796 s) and L3 beef Wellington (2323 s, non-stop
narration).

- All three failed at 16k. L1 failed after stage 1, so 52 s of GPU work were lost. L2 and L3 failed before it. The
  recipe request needs 12,176, 13,949 and 21,103 real tokens. The transcript is the part that grows with the video
  (8,112 / 10,258 / 14,044 estimated tokens). The 60 frame observations stay at about 2,400.
- The estimate (ASCII ÷ 3, one token per other character) was not an upper bound: L3 was 9 % above it. Gemma splits
  numbers into single digits, so a `[1234s]` marker costs about 7.8 real tokens; the estimate counted 2.6.
- Replies need their reserve: the recipe reply took 2,571 (V1), 3,060 (L1) and 3,418 (L3) of the 4,096 tokens of
  `num_predict`.
- Ollama 0.40.18 has no tokenize endpoint, so the importer cannot count exactly before sending a request.

## Decision

- **`num_ctx` 32768 on every request** of every import: frame batches, the recipe request and the caption check. It
  is still one value, so no request reloads the model.
- **Input budget** = `num_ctx − num_predict` = 32,768 − 4,096 = **28,672** estimated tokens, for the recipe request
  and the caption check (whose captions are cut from the end to fit, as before). The initial `num_predict` stays 4096.
- **Capped recipe reply:** retry once with `num_predict` 8192 when Ollama reports `done_reason=length` at the
  reply limit and a positive `prompt_eval_count` of at most 24,576. Replay the same prompt at `num_ctx` 32768.
  Without that count or enough room, or if the retry also hits its limit, flag the import for manual review.
  Frame analysis and caption checking keep their existing limits.
- **Estimate:** ASCII characters ÷ 3, rounded up, except that each ASCII digit counts as one token, plus one token
  per other character. It was at or above the real count in every request measured, at 0.75–0.96 of the estimate
  (`tests/test_synthesis.py` pins the measured counts).
- **Over budget, even at 32k:** the import fails before any GPU work, or right after stage 1 when the frame
  observations push it over. It does not cut evidence. The error names the estimate, the limit and each part's size,
  largest first (transcript, frame observations, description), and says to flag the import for manual review.

## Alternatives considered

- **B. Stay at 16k and compact when over the budget** (merge transcript lines into spans of less than 15 s, then drop
  frame observations): no VRAM or time cost. L3 still cannot fit: with one marker for the whole transcript and no
  frame observations it is 12,035 real tokens, before a reply of about 3,400. L2 fits the current estimate only
  without any frame observations, so it loses the cover frame and the frame evidence. L1 fits with 15 s spans and
  without the 13 frames that show nothing usable: its 17 cake quantities were still right. Step links become up to
  15 s coarser. Rejected: L3 would still fail, which misses this task's acceptance criterion.
- **C. Choose 16384 or 32768 per import:** +0.4 GiB only for long imports, and no extra reload, because the model is
  unloaded after every import. But the frame-observation size is known only after stage 1, so the choice needs an
  upper bound, and there are two configurations to keep tested. Rejected: more code for 0.4 GiB that fits easily.
- **D. Chunked (map-reduce) synthesis at 16k:** no VRAM cost, but one more request per chunk (L3 ≈ +30–40 s), a new
  prompt and schema, and an accuracy risk when an ingredient and its amount fall into different chunks. Rejected as
  the least simple.

## Consequences

- VRAM: about +0.4 GiB on every import. The card peak above the idle desktop was 9.38–9.44 GiB at 32k against
  8.99–9.03 GiB at 16k (paired V1/V2 runs). The total peak was 12.2–12.3 GiB with a 2.8–2.9 GiB desktop, which still
  leaves headroom on the 16 GiB card. There is no CPU offload.
- Time: unchanged for short videos. V1 and V2 gave byte-identical recipes, with the same token counts and request
  times. Long videos take what their evidence needs: synthesis took 84 / 78 / 97 s for L1 / L2 / L3, and a full
  import about 2.2–2.8 min.
- Capacity: the transcript can use about 22,000–23,000 estimated tokens. At L3's density (7.0 estimated tokens per
  second) that is about 54 minutes of video; at L1's (6.2 per second) a full hour fits. Only nearly non-stop
  narration close to the 60-minute limit (`MAX_DURATION_SECONDS`) fails, with the error above. Merging transcript
  lines into 15 s spans when over the budget would cut L3's real tokens by 28 %. It is a P3 follow-up, recipe-cs7.41,
  until such a video appears.
- Since recipe-cs7.41, a request over the budget first merges the transcript into lines of less than 15 s and fails
  only if it still does not fit; evidence that fits is unchanged. Forced on L3: 21,103 → 15,206 real tokens, the same
  spoken amounts, and 21 of 25 matched step links within 15 s of the unmerged run (FINDINGS.md §6). A 60-minute video
  at L3's density then fits (with the estimate of that time; see below).
- The digit-aware estimate over-counts prose: real tokens were 0.66–0.96 of it in the final runs, not 0.75–0.96 as
  the Decision states. It is not a safe upper bound, though: for short transcript lines, filler speech, link-heavy
  descriptions and the block boundary lines the real count was 12–29 % above it (FINDINGS.md §6, recipe-cs7.43),
  although no whole request measured went over it. "Before any GPU work" in the Decision means before the first
  Ollama request: Whisper has already run on the GPU by then.
- Since recipe-cs7.43, the estimate also counts each punctuation mark and newline as one token, and a letter right
  after a digit (the `s` of a `[1234s]` marker) as one more. It was at or above Ollama's count for those texts and for
  Japanese and Portuguese text (real 0.77–0.91 of it), and it is never below the earlier estimate, so the 24 requests
  measured before stay below it. After each request, Ollama's `prompt_eval_count` (the whole prompt, cached part
  included) must be within the budget. Otherwise the request fails: the import, flagged for manual review, or for
  the caption check only the check. A reply stopped by a full context (`done_reason` "length" before `num_predict`)
  is reported as such.
- The cost of that estimate is capacity. L3's recipe request is 27,277 estimated for 21,103 real tokens and still
  fits unmerged, but at L3's density the transcript room is about 41 minutes unmerged and 59 minutes merged (54 and
  71 before). So a 60-minute video at L3's density, with a description as long as L3's, no longer fits. L3's caption
  check now carries the captions of the first 1,300 of 2,313 s. Counting exactly with a probe request is follow-up
  recipe-cs7.48.
- ADR 0004's other settings stand: `think` false, temperature 0 with a fixed seed, the initial `num_predict` 4096,
  `format`, `keep_alive`, and frame sizes and batches.
- The retry spends an extra recipe call only after a cap while preserving the original input budget. A universal
  8,192-token reserve would cut room for evidence by 4,096 tokens on every recipe request.
