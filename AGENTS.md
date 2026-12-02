# Agent Instructions — Local YouTube Recipe Library

Every coding agent (Claude Code, Codex, OpenCode, Cursor, others) follows this file. Agent-specific files only point
here. If an instruction below conflicts with the generated Beads blocks at the end, this section wins.

## The project

Self-hosted pipeline: YouTube cooking video → structured recipe → [Mealie](https://mealie.io) on the HomeLab.
Heavy work (yt-dlp, FFmpeg, transcription, Ollama inference) runs on the main computer in a small CLI; Mealie
(Docker Compose, SQLite) provides the library UI, search, auth, storage and backups. Full requirements:
[docs/PROJECT.md](docs/PROJECT.md).

Principles, in order: simplicity, maintainability, resource efficiency, extraction accuracy, agent continuity,
extensibility only when needed. Reuse what works, build only the missing glue, store only what is useful, clean
everything else. No speculative abstractions, layers, services or dependencies (PROJECT.md §20).

## Sources of truth

| Information | Location |
|---|---|
| Requirements | `docs/PROJECT.md` |
| Architecture | `docs/ARCHITECTURE.md` |
| Decisions (ADRs) | `docs/decisions/NNNN-title.md` |
| Investigation results and measurements | `docs/FINDINGS.md` |
| Tasks, progress, checkpoints | Beads (`bd`) |
| Configuration and operation | `README.md` |

No Markdown task lists. Important information never lives only in a conversation or in agent-specific memory.
`bd remember` is for short workflow tips; project facts belong in the files above.

## Starting a session

```bash
git status && git log -5 --oneline
bd prime                      # automatic via hooks in Claude Code and Codex; run it manually elsewhere
bd list --status=in_progress  # unfinished work comes first
bd blocked
bd ready
bd show <id>                  # notes hold the latest checkpoint
```

1. If a task is `in_progress`, resume it before starting anything new: read its notes, the files it lists and
   the relevant ADRs. If another agent holds it, ask the user whether that agent has stopped before taking over.
2. Uncommitted changes from a previous agent: inspect with `git diff`; never discard or overwrite them without
   the user's authorization.
3. Otherwise take the task the user named, or the highest-priority item from `bd ready`.

## Working on a task

- Claim first: `bd update <id> --claim`. Do not start tasks with open blockers (`bd show <id>`).
- Stay within the task's scope and acceptance criteria. Separate work found along the way becomes a new task:
  `bd create --title "…" -t task -p 2 --parent <epic> --deps discovered-from:<id> --description "…" --acceptance "…"`.
  Add `bd dep add <new> <prerequisite>` only for genuine prerequisites. Do not fix unrelated issues in passing.
- Task descriptions use the sections Objective / Context / Scope / Relevant files / Verification, plus `--acceptance`.
- Prefer sequential agent switching. Parallel agents only on separate tasks touching separate files; use
  `bd worktree create <name>` for a parallel checkout (it shares the same Beads database).

## Checkpoints

Append a checkpoint to the task (`bd note <id> --stdin` or `bd note <id> --file <f>`) after an important discovery or
decision, after a meaningful increment, before disruptive changes, before switching tasks, before context or tokens
run out, and before ending a session:

```text
Checkpoint YYYY-MM-DD (<agent>):
Current task / Objective:
Completed:
Implementation state:
Changed files:
Decisions:
Verification performed:
Remaining work:
Known blockers:
Next concrete action:
```

Never put secrets, tokens, raw media, images or full transcripts in Beads.

## Definition of done

Close a task only when its acceptance criteria are met, the implementation is in the repository, relevant tests ran,
results are recorded, limitations and docs are updated, and follow-ups are filed:
`bd close <id> --reason "what was done; how it was verified; where results are recorded"`.
Unfinished work stays open with a checkpoint. If blocked, record the blocker in the notes and add the label
`needs-user` when the user must act (`bd label add <id> needs-user`).

## Tests

Run the suite from the repository root (`uv` creates `.venv` on first use):

```bash
uv run pytest
```

Update this section whenever the test command changes.

Tests must not read the real user configuration: pass an explicit environment to `load_config()` with
`XDG_CONFIG_HOME`/`XDG_CACHE_HOME` pointing into `tmp_path` (see `tests/test_config.py`).

The Beads-managed `.beads/hooks/pre-push` also runs pytest locally with locked dependencies in isolated uv environments
on Python 3.12 (the supported minimum) and the version in `.python-version`. It skips deletions and no-op pushes;
otherwise all pushed local SHAs must match `HEAD` in a clean working tree. A failed check blocks the push.
In linked worktrees, the shared `core.hooksPath` points at the main checkout's hook, which tests the working tree
initiating the push. Keep the checks outside the Beads-managed section.
Public GitHub Actions CI mirrors these two pytest runs on standard GitHub-hosted `ubuntu-26.04` runners on pushes and
pull requests.

## Decisions

ADRs live in `docs/decisions/` as `NNNN-kebab-title.md` with Status, Context, Decision, Alternatives, Consequences.
Read the relevant ADRs before changing an area. Supersede an ADR with a new one instead of silently contradicting it.

## Handoff

Before stopping or switching agents:

1. Commit your own relevant changes locally (see Git policy), or list them explicitly in the checkpoint.
2. Checkpoint the active task, including branch and commit (`git branch --show-current`, `git rev-parse --short HEAD`).
3. Close finished tasks with their verification; file follow-up tasks.
4. Confirm persistence: `bd show <id>` displays your note; `git status` is clean or explained.
5. Give the user the session report from docs/PROJECT.md §4.14.

## Git and Beads synchronization

- Local checkpoint commits of your own relevant changes are authorized (PROJECT.md §4.13). Reference task IDs, e.g.
  `recipe-cs7.3: implement source retrieval`. Never commit unrelated user changes, secrets, media, frames, model
  weights or runtime databases.
- Git `origin` is the public GitHub repository `recipe-importer`, the home for code and continued development.
- Beads uses a git-ignored embedded Dolt database in `.beads/embeddeddolt/`, shared by linked worktrees. The private
  GitHub repository `recipe-importer-private` is for Beads data only. With the user's authorization, check the
  destination with `bd dolt remote list`, then use `bd dolt push --remote private` or `bd dolt pull --remote private`.
  Never push code to the private repository or send `refs/dolt/data` to the public repository. Never adopt Git
  `origin` as a Dolt remote.
- Git pushes also need the user's authorization. See [ADR 0008](docs/decisions/0008-public-code-repository.md)
  for one-time Beads setup and [ADR 0001](docs/decisions/0001-beads-sync-strategy.md) for the local database setup.

## Keep committed files publishable

Treat every code commit as public. Never commit secrets, the private Beads remote URL, or personal or
system-identifying details. Use placeholders such as `<owner>`, `<private-beads-repo-url>`, `<user>`,
`<homelab-ip>` and `~/` instead of real addresses, account names, hostnames or absolute home paths. Private project
details may live in the private Beads database.

`recipe-importer-private` stays private permanently; never change its visibility.
**GitHub Actions must never run on a private repository.** Leave Actions disabled permanently on
`recipe-importer-private` and never put `.github/workflows/` there or in a worktree of it. Workflows belong only in the
public repository, where standard GitHub-hosted runners are free.

## Operations that require the user's authorization

- `git push`, `bd dolt push/pull`, adding remotes, creating repositories or external services, changing repository
  visibility or settings (GitHub Actions stay disabled on private repositories, without exception).
- `sudo`, installing system packages, changing system services, firewall or network exposure. `sudo` needs the
  user's password: give the user the exact command to run. Never work around it with parallel user-space installs,
  aliases or PATH tricks — no duplicate or overlapping setups. When running inside Herdr (`HERDR_ENV=1`), open a new
  focused tab with the command typed at the prompt but not executed (`herdr tab create … --focus`, then
  `herdr pane send-text`), so the user only presses Enter and types the password.
- Pulling, removing or reconfiguring Ollama models or the Ollama server (starting it temporarily for a test and
  stopping it afterwards is fine when the task calls for it).
- Deploying to, or changing, the HomeLab or any Mealie instance holding real data.
- Deleting anything outside the project's managed temporary area; discarding the user's or other agents' changes.
- Reinitialising Beads, renaming the prefix, deleting issues.
- Large downloads (more than about 2 GB) or anything with unclear licensing.

## Waiting and blockers

The user's time is the scarcest resource. Never sit idle behind a blocker that has already cleared.

- Before waiting, check whether you can already proceed.
- Wait on the precondition itself (the port is free, the process has exited, the file exists, the pull finished),
  never on a proxy such as "the whole job/agent finished" or "the report was written".
- Watch actively: poll the real condition at least every 10 s with a watcher that also reports failure states, and
  act the moment it clears.
- When the user must act (e.g. a sudo command), hand it over the moment it becomes possible; do not queue it behind
  unrelated work.
- Coordinate shared resources (e.g. the GPU) with an explicit lock the busy job holds for its whole session
  (`flock`); waiters block on the lock and continue the instant it is released. Never use fixed quiet windows or
  "not running right now" checks: the first wastes time, the second passes in the gaps between runs.
- While blocked, keep doing unblocked work, and tell the user what you are waiting for and how you will know.

## Local Ollama

When `local-ai` is available, check `local-ai status` before starting Ollama with `local-ai engine`. Never run a
parallel `ollama serve`. Stop only what you started: use `local-ai stop` only if you started the engine and no other
local-ai unit was active beforehand or is in use; otherwise leave pre-existing services alone.

## Shell notes

Use non-interactive flags (`cp -f`, `mv -f`, `ssh -o BatchMode=yes`, `apt-get -y`); shell aliases may add `-i`.
Never run `bd edit` (it opens an editor).

<!-- BEGIN BEADS INTEGRATION v:1 profile:full hash:9c890b20 -->
## Issue Tracking with bd (beads)

**IMPORTANT**: This project uses **bd (beads)** for ALL issue tracking. Do NOT use markdown TODOs, task lists, or other tracking methods.

### Why bd?

- Dependency-aware: Track blockers and relationships between issues
- Git-friendly: Dolt-powered version control with native sync
- Agent-optimized: JSON output, ready work detection, discovered-from links
- Prevents duplicate tracking systems and confusion

### Quick Start

**Check for ready work:**

```bash
bd ready --json
```

**Create new issues:**

```bash
bd create "Issue title" --description="Detailed context" -t bug|feature|task -p 0-4 --json
bd create "Issue title" --description="What this issue is about" -p 1 --deps discovered-from:bd-123 --json
```

**Claim and update:**

```bash
bd update <id> --claim --json
bd update bd-42 --priority 1 --json
```

**Complete work:**

```bash
bd close bd-42 --reason "Completed" --json
```

### Issue Types

- `bug` - Something broken
- `feature` - New functionality
- `task` - Work item (tests, docs, refactoring)
- `epic` - Large feature with subtasks
- `chore` - Maintenance (dependencies, tooling)

### Priorities

- `0` - Critical (security, data loss, broken builds)
- `1` - High (major features, important bugs)
- `2` - Medium (default, nice-to-have)
- `3` - Low (polish, optimization)
- `4` - Backlog (future ideas)

### Workflow for AI Agents

1. **Check ready work**: `bd ready` shows unblocked issues
2. **Claim your task atomically**: `bd update <id> --claim`
3. **Work on it**: Implement, test, document
4. **Discover new work?** Create linked issue:
   - `bd create "Found bug" --description="Details about what was found" -p 1 --deps discovered-from:<parent-id>`
5. **Complete**: `bd close <id> --reason "Done"`

### Quality
- Use `--acceptance` and `--design` fields when creating issues
- Use `--validate` to check description completeness

### Lifecycle
- `bd defer <id>` / `bd supersede <id>` for issue management
- `bd stale` / `bd orphans` / `bd lint` for hygiene
- `bd human <id>` to flag for human decisions
- `bd formula list` / `bd mol pour <name>` for structured workflows

### Sync

bd stores issue history in Dolt:

- Each write auto-commits to Dolt history
- Do not treat `.beads/issues.jsonl` as the sync protocol

**Architecture in one line:** issues live in a local Dolt DB; sync uses `refs/dolt/data` on your git remote; `.beads/issues.jsonl` is a passive export. See https://github.com/gastownhall/beads/blob/main/docs/core-concepts/sync-concepts.md for details and anti-patterns.

### Important Rules

- ✅ Use bd for ALL task tracking
- ✅ Always use `--json` flag for programmatic use
- ✅ Link discovered work with `discovered-from` dependencies
- ✅ Check `bd ready` before asking "what should I work on?"
- ❌ Do NOT create markdown TODO lists
- ❌ Do NOT use external issue trackers
- ❌ Do NOT duplicate tracking systems

For more details, see README.md and https://github.com/gastownhall/beads/blob/main/docs/getting-started/quickstart.md.

## Agent Context Profiles

The managed Beads block is task-tracking guidance, not permission to override repository, user, or orchestrator instructions.

- **Conservative (default)**: Use `bd` for task tracking. Do not run git commits, git pushes, or Dolt remote sync unless explicitly asked. At handoff, report changed files, validation, and suggested next commands.
- **Minimal**: Keep tool instruction files as pointers to `bd prime`; use the same conservative git policy unless active instructions say otherwise.
- **Team-maintainer**: Only when the repository explicitly opts in, agents may close beads, run quality gates, commit, and push as part of session close. A current "do not commit" or "do not push" instruction still wins.

## Session Completion

This protocol applies when ending a Beads implementation workflow. It is subordinate to explicit user, repository, and orchestrator instructions.

1. **File issues for remaining work** - Create beads for anything that needs follow-up
2. **Run quality gates** (if code changed) - Tests, linters, builds
3. **Update issue status** - Close finished work, update in-progress items
4. **Handle git/sync by active profile**:
   ```bash
   # Conservative/minimal/default: report status and proposed commands; wait for approval.
   git status

   # Team-maintainer opt-in only, unless current instructions forbid it:
   git pull --rebase
   git push
   git status
   ```
5. **Hand off** - Summarize changes, validation, issue status, and any blocked sync/commit/push step

**Critical rules:**
- Explicit user or orchestrator instructions override this Beads block.
- Do not commit or push without clear authority from the active profile or the current user request.
- If a required sync or push is blocked, stop and report the exact command and error.

<!-- END BEADS INTEGRATION -->

<!-- BEGIN BEADS CODEX SETUP: generated by bd setup codex -->
## Beads Issue Tracker

Use Beads (`bd`) for durable task tracking in repositories that include it. Use the `beads` skill at `.agents/skills/beads/SKILL.md` (project install) or `~/.agents/skills/beads/SKILL.md` (global install) for Beads workflow guidance, then use the `bd` CLI for issue operations.

### Quick Reference

```bash
bd ready                # Find available work
bd show <id>            # View issue details
bd update <id> --claim  # Claim work
bd close <id>           # Complete work
bd prime                # Refresh Beads context
```

### Rules

- Use `bd` for all task tracking; do not create markdown TODO lists.
- Run `bd prime` when Beads context is missing or stale. Codex 0.129.0+ can load Beads context automatically through native hooks; use `/hooks` to inspect or toggle them.
- Keep persistent project memory in Beads via `bd remember`; do not create ad hoc memory files.

**Architecture in one line:** issues live in a local Dolt DB; sync uses `refs/dolt/data` on your git remote; `.beads/issues.jsonl` is a passive export. See https://github.com/gastownhall/beads/blob/main/docs/core-concepts/sync-concepts.md for details and anti-patterns.
<!-- END BEADS CODEX SETUP -->
