# 0008 — Public code repository and private Beads storage

- Status: Accepted (owner decision, 2026-12-02)
- Date: 2026-12-02
- Tasks: recipe-i8j.8, recipe-i8j.52
- Supersedes: the remote arrangement in [ADR 0001](0001-beads-sync-strategy.md)

## Context

The original private GitHub repository held both code history and Beads Dolt data. Publishing it would expose
old history and private task data. GitHub's [Actions billing documentation](https://docs.github.com/en/billing/concepts/product-billing/github-actions)
was checked on 2026-12-02: standard GitHub-hosted runners are free in public repositories; larger runners are billed.

## Decision

- The owner renames the original private repository to `recipe-importer-private` first. The new public
  `https://github.com/<owner>/recipe-importer` starts from one sanitized snapshot, with a signed first commit
  authored using the owner's GitHub no-reply address. It becomes Git `origin` and the home for continued code development.
- Use `recipe-importer-private` only for Beads Dolt data (`refs/dolt/data` and the accompanying Dolt metadata).
  Send no code there. Never push `refs/dolt/data` to the public repository or adopt its Git `origin` for Dolt sync.
  Keep the local embedded database and its worktree sharing as described in ADR 0001.
- Keep Actions permanently disabled on the private repository. Only the public repository contains
  `.github/workflows/`. CI runs pytest with uv and locked dependencies on standard GitHub-hosted `ubuntu-26.04` runners
  for Python 3.12 and the version in `.python-version`, on pushes and pull requests. The workflow uses
  read-only repository permissions and requires no configured secrets.

### Configure Beads locally

In Beads 1.3.4, `sync.remote` helps `bd bootstrap` locate data; ordinary `bd dolt push` and `bd dolt pull`
use the database's stored remotes. Their default is Dolt `origin`, a separate name from Git `origin`.
Use an explicit Dolt remote named `private` so sync cannot fall back to the public Git remote. Do not use
`bd dolt remote add origin`: it writes the URL to `.beads/config.yaml` and attempts to commit it.

At cutover, pause Beads sync before the rename and keep it paused until the destination is verified. From the
main checkout, with owner authorization and the URL-free `.beads/config.yaml` in place, point the existing
database at the renamed private repository:

```bash
bd dolt remote add private '<private-beads-repo-url>'
bd dolt remote list
```

Confirm `private` points to `recipe-importer-private`, then remove the obsolete Dolt entry with
`bd dolt remote remove origin`. This does not change Git `origin`.

For a fresh, clean clone of the public code repository, only maintainers with authorized access to the private
Beads repository set up the shared task database. Replace `<private-beads-repo-url>` with the Dolt-compatible
Git URL (for example `git+https://github.com/<owner>/recipe-importer-private.git`) and authenticate separately.
From the clone root, check the plan first:

```bash
BD_SYNC_REMOTE='<private-beads-repo-url>' bd bootstrap --dry-run
```

Proceed only if the plan says it will clone from the private repository. Bootstrap stores a Dolt `origin` and
also writes the URL into `.beads/config.yaml`; restore that file to its committed version after bootstrap
before any code commit:

```bash
BD_SYNC_REMOTE='<private-beads-repo-url>' bd bootstrap
git restore -- .beads/config.yaml
bd dolt remote add private '<private-beads-repo-url>'
bd dolt remote list
```

Verify the `private` destination and `bd list`, then remove the bootstrap-created Dolt `origin` with
`bd dolt remote remove origin`. Keep the private URL out of tracked files. For ongoing, owner-authorized sync,
verify the destination with `bd dolt remote list` and use `bd dolt pull --remote private` and
`bd dolt push --remote private`.

## Alternatives

- Make the original repository public: would risk disclosing historic code and private Beads data.
- Continue developing in private and export public snapshots: would split code development across repositories.
- Commit the private Dolt URL for automatic bootstrap: would disclose the private destination in the public tree.

## Consequences

- Every code commit must be suitable for publication. Git and Beads sync are separate operations and each
  requires the owner's authorization.
- Public contributors can run the test suite or open pull requests without access to the private database.
  Maintainers configure private task sync once per independent clone; linked worktrees share the local database.
