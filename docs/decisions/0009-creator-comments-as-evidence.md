# 0009 — Creator comments as recipe evidence

- Status: Accepted (owner decision, 2026-12-02)
- Date: 2026-12-02
- Tasks: recipe-822.2 (research), recipe-822.3 (implementation after owner approval)

## Context

The importer reads the description, transcript ([ADR 0005](0005-transcript-sources-and-asr-engine.md))
and frame observations. Some creators write the measured recipe in a comment instead. On the
[Shorts panel](../FINDINGS.md#youtube-shorts-panel-2026-12-02-recipe-8221), the fettuccine Short had
an empty description and a complete recipe in the uploader's pinned comment. The baseline
import without it produced 0/8 correct ingredient rows. The Kingfish pilot had a full uploader
recipe without the pinned flag; pinning is a ranking signal, not proof of authorship.

The [comment probe](../FINDINGS.md#youtube-creator-comment-probe-2026-12-02-recipe-8222) measures the
extra lookup separately from media retrieval. yt-dlp returns ordinary viewers' replies and author
metadata unless the caller limits and filters the result. Even uploader-authored text can contain
ads, errors or prompt injection.

## Decision

The owner approved both the lookup gate (explicit `/shorts/` links or a blank
description) and the evidence limit (up to two uploader-authored top-level
comments, pinned first, capped at about 1,500 estimated tokens).

### When to fetch and what to keep

- Try once after required metadata and media retrieval succeed, before inference, for an explicit
  `/shorts/` input or a missing/blank description on any supported URL. Preserve the input kind
  before URL canonicalization; continue to use the canonical video ID for retrieval and
  deduplication. A Short submitted as a watch or share URL with a nonempty description can miss
  the lookup. Don't guess from duration or try to detect ingredient lists across languages.
- Run a separate, bounded yt-dlp metadata-only query with top sort and no replies, after normal
  video validation. Request five top-level results using the measured `web` API profile
  (`max_comments=5,all,0,0,1;comment_sort=top;player_client=web;player_skip=configs,js,webpage`).
  One result found both known uploader comments; five leaves room for an unpinned one in the
  first page at the same measured request cost. The API-only five-result profile took four
  requests per video (median 1.67 s). Use it for this query only: no media format requirement,
  no downloads, no local yt-dlp config or credentials. Capture `-J` in a pipe; do not enable
  `--write-info-json`. Do not replace or augment the validated media metadata file with this
  response.
- Require the returned video ID to match. Accept only nonblank text from `parent == "root"`
  and `author_is_uploader is true`. When both `author_id` and the validated video's `channel_id`
  exist, require them to match; reject a conflict. The video's `uploader_id` is not the same kind
  of ID as `author_id`. Never infer authorship from a handle, name, pin, heart or verification
  badge. Treat missing pin status as unpinned; do not infer order from comment dates.
- Consider up to two eligible comments, pinned first, preserving top-sort order within each
  group. Cap the combined text at 3,000 Unicode characters and 1,500 estimated text tokens
  using the existing estimator. Prefer cutting at a complete line when clipping a multiline
  comment; clip long single lines at a whitespace boundary where possible. Label partial
  evidence as excerpted. Skip blank entries and do not spend a second slot on a duplicate.

### Synthesis and provenance

- Add a separate trusted heading, `Creator comments (untimed)`, with each text in a
  `CREATOR_COMMENT` untrusted block. Include all comment text in the existing boundary
  calculation. Extend `recipe-system.txt` to give these blocks the same data-only and
  prompt-injection rules as `DESCRIPTION`. Cross-check details against the other evidence and
  flag unresolved recipe conflicts; pinning doesn't settle a conflict. Comment dates and any
  numbers in comments are never timeline markers. Continue to link steps only to matching
  sent transcript or frame timestamps under the existing rules.
- Include exactly the sent comment excerpts in `sent_evidence` for ingredient validation. Do
  not pass them to frame analysis or the caption check. If excerpts were actually sent in the
  successful recipe request, carry their count, how many were pinned and whether any were
  excerpted in optional recipe provenance. Publish a `Source` note line such as
  `Creator comments supplied: 1 (1 pinned)` with an excerpt qualifier where applicable, alongside
  the video and transcript lines. This records what the model saw, not a claim that it used
  every excerpt. Omit the line on older drafts and imports where no comments were sent. No
  comment text, profile information or comment IDs in the note.
- Keep the [ADR 0006](0006-context-size-for-long-videos.md) 32,768-token context and 4,096-token
  output reserve: 28,672 input tokens. The 1,500 estimated text-token ceiling is about 5.2% of
  that budget, plus headings, delimiters and the system rule. Fettuccine's complete comment
  was 800 estimated tokens before wrapping. Count the complete messages at
  preflight and after frame analysis; keep the [ADR 0007](0007-exact-prompt-budget-probes.md)
  exact-probe and final-count checks. Prefer removing the optional comment blocks if the
  comment-bearing prompt cannot be verified to fit over merging or displacing core evidence
  for their sake. Then apply the normal budget path to the core evidence. If normal generation
  with comments hits the explicit context or prompt-count limit, try the core request once
  with the same observations. Other errors retain their existing handling. A cold exact probe
  cost 9–11 s on L3 in ADR 0007; the cap is not a measured inference-time bound.

### Failure, privacy and verification

- Keep the raw subprocess output only in memory. Filter before handing anything to synthesis or
  recipe state. Other users' names, handles, IDs and text must never reach files, logs, prompts,
  retained artifacts or Mealie. Do not forward raw stdout, stderr or exceptions that include
  subprocess data; emit at most one sanitized warning for an unavailable lookup. Keep only the
  derived recipe facts and provenance in a saved draft, even with `--keep-artifacts`.
- Treat disabled/empty comments, inaccessible videos, bot checks, rate limits, timeouts,
  failed yt-dlp, malformed JSON and missing required fields as no usable comments. A normal
  empty result or no eligible author is silent. A media-format warning is expected in the
  metadata-only profile and is not a comment failure. The import proceeds with its existing
  evidence. Set a 15 s wall-clock timeout and no extractor retries or cap
  escalation. Do not refetch within one import (including prompt fallback) or on publish
  retry. Hold the filtered result in memory for that attempt only; a fresh import may try
  again. No persistent comment cache: pinning, edits and deletions can change between imports.
- Test without YouTube or Ollama using mocked yt-dlp JSON/stderr and the existing synthesis
  transport. Cover pin ranking versus authorship, replies, channel-ID match/conflict and
  misleading handles, missing flags/text, truncation and caps, lookup gating across URL forms,
  disabled/429/timeout/malformed output, no private text in logs or artifacts, injected block
  markers, untimed steps, final sent evidence and provenance after budget fallback, and
  publish/retry with older drafts.

## Alternatives considered

- **Fetch on every video.** Works for Shorts submitted as watch links or cases where an
  ingredient list is incomplete. Adds a separate request sequence to every import, including
  videos already carrying a complete recipe in the description.
- **Lookup only when no ingredient list is detected.** Could skip more redundant work, but
  a heuristic can misread prose, compact lists and different languages. An extra model call
  would be disproportionate for deciding whether to make a small network lookup.
- **Pinned comments only, or all popular comments.** Pins alone miss unpinned uploader recipes
  and can highlight someone else's comment. Searching all comments and replies adds paging
  and exposes more private data for little demonstrated gain.
- **Add `--write-comments` to the normal metadata command.** Saves repeated setup calls, but
  ties optional failures to media preflight and the current info-JSON file would contain
  other users' data. A separate pipe keeps the lookup and its failures out of that path.

## Consequences

- The importer can use comment-only recipes without new dependencies, a new model or a larger
  context. The [synthesis replay](../FINDINGS.md#creator-comments-in-synthesis-2026-12-03-recipe-8223)
  measures the change in the Fettuccine draft after providing its creator comment.
- A shallow top-sorted search misses uploader comments ranked below the cap. Gating by URL
  form and blank description also leaves gaps.
- yt-dlp comment extraction can change independently of media extraction. Expect optional
  misses and keep normal imports working if YouTube changes the comments response.
