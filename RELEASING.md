# Releasing Raven

How a new Raven version is cut and published.

## Versioning

- Semantic versioning `MAJOR.MINOR.PATCH`. The source of truth is `version` in
  `pyproject.toml`.
- Tags: `vX.Y.Z` for a stable release, `vX.Y.Z-rcN` for a pre-release. The tag
  must match the `pyproject.toml` version -- CI enforces this (`release.yml`).
- For a pre-release, keep `pyproject.toml` at the base version (e.g. `0.1.3`
  while tagging `v0.1.3-rc1`); CI compares only the base. Do NOT set the
  version to `0.1.3-rc1` -- that is not a version hatch will build.

## Release title

`Raven X.Y.Z (YYYY-MM-DD)` -- for example `Raven 0.1.3 (2026-07-08)`. The CI
draft fills this in automatically (date is the build date; adjust when
publishing if needed).

## Release notes

Notes are hand-written and curated. The CI draft prefills the boilerplate
(Install, Upgrade, Release Status, Notes) and leaves the rest as TODO comments,
which GitHub does not render; a human writes the summary, the Highlights, the
Upgrade notes and the Other improvements before publishing. Structure:

```
Raven X.Y.Z is a <patch | minor | major> release. Its highlights include
<the Highlights themes, in the same order>. Other additions include <...>.

Review the [upgrade notes](#upgrade-notes) before updating: <one clause per
Security and Breaking entry, then per changed default>.

## Highlights
### <theme that names what the user gains; four or five, most important first>
- **<The change, in one sentence.>** <What a user needs to use it> (<PR links>)

## Upgrade notes
- **Security - <topic>:** <what is no longer protected, and what to do>
- **Breaking - <topic>:** <old and new behaviour, and what to do>
- **<Topic>:** <a changed default or behaviour an existing install meets>

## Other improvements and fixes
### <area: Agents and sub-agents, Models and providers, Web UI, ...>
- <one user-facing change> (<PR links>)

## Install
  install.sh one-liner for Linux / macOS / WSL2
  install.ps1 one-liner for native Windows (plus the PowerShell 5.1 direct URL)
  then: the installer ends on `raven web` (first-run setup is on that page);
  bare `raven` opens the page too, `raven tui` for the TUI, `raven onboard` to
  reconfigure, `raven resources` for the knowledge models after
  `RAVEN_MINIMAL=1` or a failed download

## Upgrade
  the sidebar's update row (a page served by 0.2.3 or later), or
  raven web --stop, raven upgrade, then raven web once the upgrade has finished,
  with its limits (latest stable unless on the beta channel, plugin wheels
  included, editable checkouts untouched, foreground on POSIX, external helper
  on native Windows, the knowledge models fetched only when the version doing
  the upgrade is 0.2.9 or later)

## Release Status
- Version: `X.Y.Z` (<the version bump PR>)   # link by hand per release
- Tag: `vX.Y.Z`
- Release type: <patch | minor | major>   # fill by hand per release
- Assets: wheel, source distribution, the four plugin wheels, locked
  constraints (`raven-constraints.txt`) and the plugin list (`raven-plugins.txt`)

## Notes
- Full changelog: <previous stable tag>...vX.Y.Z   # link by hand per release
- PyPI not enabled; install via the GitHub Release wheel
```

Set `Release type` to the version change (patch / minor / major).

Upgrade notes list every `Security` entry first, then every `Breaking` entry
together, then the rest. When a change in the release makes a sentence of the
Install or Upgrade boilerplate wrong, fix `.github/release-notes-template.md`
in a PR as well as the draft, so the next release does not start from it.

## Flow

1. Bump `version` in `pyproject.toml`, run `uv lock`, then open a PR; merge to `main`.
2. `git tag vX.Y.Z && git push origin vX.Y.Z`.
3. CI (`release.yml`) builds the wheel + sdist and the plugin wheels, writes the
   plugin list, exports the locked constraints from `uv.lock`
   (`uv export --locked`, which fails the release if the lock is stale vs
   pyproject), and creates a **draft** GitHub Release with all of them attached,
   titled and prefilled from the template.
4. Fill the summary, Highlights, Upgrade notes and Other improvements in the
   draft, then click **Publish**.
   Publishing makes it `/releases/latest`, which `install.sh` serves.

While a release is a draft, GitHub addresses it as
`releases/tag/untagged-<hash>` -- even though the tag already exists, since CI
only runs after the tag is pushed. Publishing moves the release to
`releases/tag/vX.Y.Z` and leaves the old URL serving its own stale page with no
redirect. So never share the draft URL: a reader who opens it after publication
sees "untagged" and concludes the tag is missing or the release never went out.
Link `releases/tag/vX.Y.Z` or `/releases/latest` instead; the release job prints
both URLs in its step summary.

## Pre-releases

- `vX.Y.Z-rcN` tags build a draft marked **pre-release**. A pre-release is never
  `/releases/latest`, so `curl | sh` users are unaffected. Use an rc tag to
  verify the release pipeline before cutting the stable tag; delete the rc
  release and tag afterward.

## Notes

- `main` is squash-merge + PR-only. The release itself is not automated past the
  draft: publishing is a deliberate human step.
- PyPI publishing is not wired up; the supported install path is the GitHub
  Release wheel asset resolved by `install.sh`.
- `install.sh` / `install.ps1` pass `raven-constraints.txt` to
  `uv tool install -c`, so a one-click install gets the exact locked versions we
  test rather than re-resolving to the newest allowed by `pyproject.toml`. A
  release older than this asset installs without pinning (the scripts degrade
  gracefully). To lift a pin later, update `uv.lock` and cut a new release; the
  install scripts need no change.
