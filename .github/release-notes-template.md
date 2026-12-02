<!-- TODO: summary paragraph. "Raven __VERSION__ is a patch / minor / major
release. Its highlights include (the Highlights themes, in the same order).
Other additions include (the notable entries of Other improvements and
fixes)." -->

<!-- TODO: "Review the [upgrade notes](#upgrade-notes) before updating: (one
clause per Security and Breaking entry, then per changed default)." -->

## Highlights

<!-- TODO: four or five themes, the most important first, each under a `###`
heading that names what the user gains. One bullet per change: a bold sentence
stating the change, then what a user needs to know to use it, then its PR
links. -->

## Upgrade notes

<!-- TODO: what an existing install, config, plugin or script meets after
upgrading. One bullet each, opening with a bold label and a colon:
`**Security - (topic):**` entries first, then every `**Breaking - (topic):**`
entry together, then changed defaults and behaviour as `**(Topic):**`. Give the
old and the new value and what to do. When nothing is removed, close with "No
command, flag or config key is removed." -->

## Other improvements and fixes

<!-- TODO: every other user-facing change, grouped under `###` headings by
area, one bullet each with its PR link. Tests, CI and docs-only changes share
one closing group. -->

## Install

New install on Linux, macOS, or WSL2:

```bash
curl -fsSL https://raven.evermind.ai/install.sh | bash
```

New install on native Windows, in PowerShell:

```powershell
irm https://raven.evermind.ai/install.ps1 | iex
```

Windows PowerShell 5.1 (the version built into Windows) cannot follow that URL's
redirect and stops with `(308) Permanent Redirect`. If you see that error, use the
direct one instead:

```powershell
irm https://raw.githubusercontent.com/EverMind-AI/Raven/refs/heads/main/install.ps1 | iex
```

The installer puts uv, Node.js 22, Raven and its plugins in place, downloads the
browser runtime and the word dictionary and PDF models the knowledge reader uses
(about 110 MB), installs or offers LibreOffice, and then finishes by opening
Raven in your browser. First-run setup happens on that page. When a download
host cannot be reached, the installer falls back to a mirror and says so, except
for Raven's own release files, which come from GitHub Releases and have no
mirror; `RAVEN_NO_MIRROR=1` keeps every download on its default host. The
installer holds the terminal while the page is up; press Ctrl-C to stop it, then
start Raven again with:

```bash
raven web
```

That keeps Raven running in the background and opens the page; `raven web --stop`
stops it. Bare `raven` does the same, and opens the TUI only where no browser
can be opened. Prefer the terminal? `raven tui` runs the same first-run setup and
opens the TUI, and `raven onboard` stays the explicit way to reconfigure later.
Set `RAVEN_MINIMAL=1` to skip the browser, model and LibreOffice downloads, or
`RAVEN_NO_LAUNCH=1` to have the installer return without opening the page.
After `RAVEN_MINIMAL=1`, or when the installer's download of the dictionary and
models failed, `raven resources` fetches them.

## Upgrade

Already running Raven? Upgrade in place -- configuration, sessions, and memory
are preserved. On a `raven web` install whose page is served by 0.2.3 or later,
the update row at the bottom of the sidebar does this for you, and the page
reloads itself, still signed in, once the new version is up. A page served by
0.2.2 or earlier refuses it; from the command line, stop the page first, then
upgrade:

```bash
raven web --stop
raven upgrade
```

On Linux and macOS `raven upgrade` runs the install in the foreground and
returns when it is done. On native Windows it hands the install to a separate
helper and returns at once; wait for the helper's completion message. Then
start Raven again:

```bash
raven web
```

An upgrade from 0.2.8 or earlier is run by the installed version and does not
download the knowledge reader's word dictionary and PDF models (about 110 MB);
from 0.2.9 on, `raven upgrade` and the update row fetch them after installing.
An install that has never fetched them runs this once:

```bash
raven resources
```

`raven upgrade` installs the latest stable release together with the plugin
wheels it ships. It never picks up a pre-release unless this install has joined
the beta channel (a `~/.raven/beta.json` that only the beta installer writes).
`raven upgrade --check` reports whether a newer release exists without
installing it. Editable source checkouts are never overwritten, and a page
served by one refuses the update row as well: `raven upgrade` reports the
checkout path and how far it is ahead of or behind `origin/main`, and the remedy
is `git pull && ./install.sh` in the checkout on Linux and macOS, or, on
Windows, `raven web --stop`, `git pull`, then
`powershell -NoProfile -ExecutionPolicy Bypass -File .\install.ps1` once the pull
succeeds. Rerunning the one-line installer
also upgrades, and ends on the running page.

## Release Status

- Version: `__VERSION__` <!-- TODO: link the version bump PR -->
- Tag: `__TAG__`
- Release type: <!-- TODO: patch / minor / major -->
- Assets: the `raven` wheel and source distribution, four plugin wheels
  (`everos_memory`, `everos_cloud_memory`, `design_engine`, `ppt_engine`), the
  locked constraints file `raven-constraints.txt`, and the plugin list
  `raven-plugins.txt`, which installs every plugin wheel the release carries

## Notes

<!-- TODO: uncomment with the previous stable tag in place of vPREVIOUS:
- [Full changelog: vPREVIOUS...__TAG__](https://github.com/EverMind-AI/Raven/compare/vPREVIOUS...__TAG__). The notes cover the tagged release and its attached packages.
-->

- PyPI publishing is not enabled yet; the supported public install path uses the GitHub Release wheel asset.
