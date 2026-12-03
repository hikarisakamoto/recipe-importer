# 0007 — Exact prompt budget probes

- Status: Accepted (2026-12-01)
- Date: 2026-12-01
- Task: recipe-cs7.48
- Amended 2026-12-03: recipe-i8j.65 (reuse the capped reply's prompt count for a retry)
- Supersedes in part: [0006](0006-context-size-for-long-videos.md) (estimate-only fitting)

## Context

The 32,768-token context normally reserves 4,096 tokens for each reply. The estimate is cheap but is not a guaranteed upper
bound. It can also reject evidence that fits: the estimate cut roughly half of L3's automatic captions even though
the full caption check had previously fit by Ollama's count. When the estimate crosses the limit, the recipe path
can merge transcript lines before it needs to, coarsening the step links. Ollama 0.40.18 has no tokenize endpoint;
`prompt_eval_count` from a chat request includes the cached part of the prompt.

On L3, adjacent one-token probes matched the final recipe and caption counts (21,170 and 25,622). Each real request
then spent about 74 ms evaluating its prompt, compared with 9–11 s for the probe. The full caption check fit all
1,138 lines where the baseline kept 637. The early preflight did not measurably warm the final recipe. See
[FINDINGS §6](../FINDINGS.md#exact-prompt-budget-probe-on-l3-2026-12-01-recipe-cs748) for the paired measurements.

## Decision

- Keep the estimate as a cheap first filter: leave requests that already fit by estimate on the existing path and
  retain the real-count backstop on normal replies. An estimate over budget triggers a measurement before dropping
  evidence or choosing to merge transcript lines.
- Probe using the same model, messages, schema, context, and options as the planned request, changing only
  `num_predict` to 1. Treat the response as a count, not a draft. Require a positive count of the complete prompt
  at or below 28,672 before using any candidate the estimate rejected. Verify that overlong inputs are rejected
  or reported as over budget: a count of silently truncated evidence cannot certify the original prompt. A
  network or server error is not evidence that the prompt was too long.
- For the recipe request, test unmerged evidence before merging. Recheck the final messages after frame analysis;
  the preflight count without observations cannot certify that request. If merging is needed, use the existing
  short spans and marker handling. Fail with the existing manual-review outcome if neither form can be verified
  to fit.
- For the caption check, try all captions first when estimation would otherwise cut them. If they do not fit by
  count, use the estimate to select a shorter prefix and verify that candidate. Bound the number of probes instead
  of searching for the last possible line. The caption check remains optional.
- Send a successful final probe and its real request consecutively under the same GPU lock. Keep `num_ctx` at
  32,768, the initial `num_predict` at 4,096, and the existing model lifetime. A cache miss affects latency, not the
  budget decision.
- If the recipe reply hits the `num_predict` cap, use its positive exact `prompt_eval_count` to decide whether
  the identical prompt fits with an 8,192-token reply (`prompt_eval_count + 8,192 <= 32,768`). The retry needs
  no new probe and changes only `num_predict`. Validate its prompt count against the smaller input budget and
  apply the usual reply checks. There is at most one larger-reserve retry.

## Alternatives considered

- Keep estimate-only fitting and its backstop. This avoids extra requests but still cuts evidence that fits.
- Probe every request. This could count even estimate-pass requests before generation, but costs an extra round trip
  on short videos and frame batches that do not need fitting. The real-count backstop remains necessary either way.
- Use a separate tokenizer. It would have to match both Gemma's tokenizer and the exact chat template used by the
  deployed Ollama version. This adds a dependency and another version-sensitive interface.

## Consequences

- Caption checks can carry more evidence, and long recipes retain fine transcript markers when the unmerged prompt
  actually fits. Requests already within the estimate still take the existing path.
- A cold preflight can add GPU work without warming the final request. Frame batches use a different prompt, and the
  final recipe request includes their observations. Keep adjacent exact probes and replies distinct from that early
  budget check when evaluating their cost.
- The paired drafts differed despite their matching recipe prompt counts and unchanged generation settings. Include
  validated field comparisons when measuring the effect on recipe quality.
- Test missing counts, rejected and over-budget prompts, caption fallback, and post-frame rechecking before
  implementation is accepted. A server version change warrants rechecking the count and cache behavior.
