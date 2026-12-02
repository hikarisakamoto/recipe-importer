# 0001 — Beads synchronization strategy

- Status: Accepted for local embedded Dolt; remote arrangement superseded by [ADR 0008](0008-public-code-repository.md)
- Date: 2026-11-27
- Tasks: recipe-xxq.7, recipe-xxq.11

## Context

Beads (`bd`, 1.3.1 at the time of writing) is the development task tracker (docs/PROJECT.md §4). The workspace was
initialised in **embedded Dolt mode**: issues and memories live in `.beads/embeddeddolt/`, which is git-ignored.
All coding agents currently run on the main computer, in this repository or in git worktrees beside it
(`recipe-importer-worktree/<name>`). There is no git remote.

Facts from the official Beads docs and source (verified 2026-11-27):

- Worktrees of the same repository discover and share the main checkout's `.beads/` automatically (git common
  directory). `bd init` must not be run inside a linked worktree.
- Embedded mode allows one writer at a time; a second `bd` process retries until the first finishes. The docs
  recommend server mode (a separate `dolt sql-server`) only when several agents write at the same moment.
- Dolt is the source of truth. `.beads/issues.jsonl` is an optional export (off by default), not a sync channel and
  not a backup. Cross-machine sync uses a Dolt remote stored under `refs/dolt/data` on a git remote
  (`bd dolt remote add`, `bd dolt push`, `bd dolt pull`); fresh clones use `bd bootstrap`.

## Decision

1. Keep the single local embedded database. Every agent and worktree on the main computer uses it directly. No server
   mode, no extra persistent service.
2. Prefer sequential agent switching. Parallel agents are allowed only on separate tasks; their occasional writes queue
   in embedded mode. Bulk changes (e.g. creating many issues) are done by one process in one transaction.
3. Historical remote arrangement (2026-11-28; superseded by ADR 0008): the private GitHub `origin` held both
   code and `refs/dolt/data` (Dolt also kept a `__dolt_remote_info__` branch there). A fresh clone restored tasks
   with `bd bootstrap` — verified 2026-11-28 (71/71 issues and memories identical). No JSONL export.

## When to revisit

- **A second machine or a separate clone needs the tasks** → follow [ADR 0008](0008-public-code-repository.md)
  for private Beads access and bootstrap. Verify with `bd list` on both sides.
- **Agents write to Beads continuously in parallel** → evaluate server mode (`bd init --server` path in the docs).
- **Durability**: covered by the private remote, but only up to the last `bd dolt push`; push after meaningful
  Beads changes when the owner allows it.

## Consequences

- Zero configuration for agents on this machine; nothing Beads-related runs on the HomeLab.
- Losing the main computer's disk loses only what was not yet pushed.
- Agents must not treat `.beads/issues.jsonl` as authoritative or run `bd import` during normal work.
