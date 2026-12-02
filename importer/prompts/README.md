# Prompts

Version 1, matching recipe contract `schemaVersion: 1`. Used by `importer/synthesis.py` with `gemma4:12b` and the
request settings of [ADR 0004](../../docs/decisions/0004-model-and-inference-settings.md); Phase 0 baseline results:
docs/FINDINGS.md §6.

| File | Use |
|---|---|
| `frame-analysis.txt` | System prompt for stage 1: frames in batches of about 6, each a separate message labelled `Frame at t=<s>s`, described as per-frame observations. |
| `frame-analysis.schema.v1.json` | Snapshot of the stage 1 `format` schema (`FrameBatch` in `importer/synthesis.py`); regenerate with `uv run python -m importer.synthesis > importer/prompts/frame-analysis.schema.v1.json`. |
| `recipe-system.txt` | System prompt for stage 2: title, description, transcript (markers in seconds, `[188s]`) and the recipe frames' observations into a recipe draft. |
| `recipe.schema.v1.json` | Snapshot of the stage 2 `format` schema (`RecipeDraft` in `importer/recipe.py`); regenerate with `uv run python -m importer.recipe > importer/prompts/recipe.schema.v1.json`. |
| `caption-check.txt` | System prompt for the optional stage 3, run after the draft when the transcript is cross-checked by automatic captions: the draft's ingredient lines, the transcript and the captions (running text, cut to the input budget) into contradictions about those ingredients. They only add recipe warnings, never change the draft. |
| `caption-check.schema.v1.json` | Snapshot of the stage 3 `format` schema (`CaptionCheck` in `importer/synthesis.py`); regenerate with `uv run python -m importer.synthesis caption-check > importer/prompts/caption-check.schema.v1.json`. |

The schemas are generated from the pydantic models at runtime; the snapshots exist for review and are checked by
tests. A change to a model, its schema or a prompt is a new prompt version: re-check schema-valid output on the test
videos.

Content from videos is untrusted data: prompts must keep it delimited and must never grant the model tools.
