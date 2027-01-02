# Contributing to Raven

Keep contributions small, reviewable, and tied to a clear user or maintainer need.

## Development Setup

```bash
make install
```

Run the local verification gate before opening a PR:

```bash
make ci
```

For focused checks:

```bash
make lint-python
make lint-imports
make lint-deps
make lint-types
make lint-ui
make lint-tui
make lint-bridge
make test-python
make test-ui
make test-tui
make check-large-files
make check-commits
make check-pr-title PR_TITLE='fix: handle empty session'
make check-source-language
make coverage-diff
```

A change under `ui-web/` needs `make lint-ui` and `make test-ui`: that tree carries
its own generation-drift, lint, type-check and vitest gates, and failing them fails
`make lint` and `make test` exactly as a Python failure does.

Two PR gates are easy to miss, because neither runs inside `make lint` or `make test`:

- **Coverage on changed lines.** `make coverage-diff` fails a PR whose changed
  executable lines fall below `COVERAGE_DIFF_THRESHOLD` (90 percent), measured against
  `COVERAGE_BASE_REF` (default `origin/main`). Run `make coverage` first, then this.
- **English-only source.** `make check-source-language` rejects added lines that are not
  English outside the exempted zones, and `make check-commits` / `make check-pr-title`
  (which reads the title from `PR_TITLE`) hold commit subjects and the PR title to
  Conventional Commits.

The repository uses:

- `uv` for Python dependency management.
- `ruff` and `pre-commit` for Python and repository hygiene.
- `commitlint` plus a Python checker for Conventional Commit subjects and
  ASCII-only public history.
- PR file checks that reject report assets, standalone web artifacts, and files
  over 1 MiB. The `bridge/`, `ui-tui/` and `ui-web/` application trees are exempt
  from the asset list but not from the size limit.
- `eslint`, `tsc`, `vitest` and the generation-drift check (`npm run gen:check`)
  for the web UI.
- `eslint`, `tsc`, `vitest`, and RPC drift checks for the TUI.
- `npm ci`, `tsc`, and `npm audit --audit-level=critical` for the bridge.

For source-based setup details, see [docs/dev.md](docs/dev.md).
AI-collaboration rules live in [AGENTS.md](AGENTS.md); `CLAUDE.md` is kept as a
compatibility entry point.

## Pull Requests

- Use a Conventional Commit PR title, for example `fix: handle empty session`.
- Keep the change scoped to one concern.
- Add or update tests for behavior changes.
- Update docs for user-facing changes.
- Include exact verification commands in the PR description.

## Security

Do not report vulnerabilities in public issues. Follow [SECURITY.md](SECURITY.md).
