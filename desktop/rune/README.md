# Raven Rune client

A native Rune UI for Raven, shared by the desktop window and the browser
build. The session rail, transcript, composer, approvals and stop control
are drawn by Rune; the Gateway protocol is unchanged. The native window runs
on macOS, Linux and Windows, and the same view compiles to WebAssembly for
`raven web`.

The previous WebKit host that loads the React page is still available on
macOS behind `RAVEN_RUNE_WEB_HOST=1`.

See the [desktop build and verification guide (Chinese)](README.zh-CN.md) for
checkout, packaging, and smoke-test steps.

## Conversations and navigation

Below 640 logical pixels, the session rail opens as a drawer and a bottom
bar links to Chat, Agents, Skills, Memory and Tasks. The composer leaves
room for the on-screen keyboard. The desktop rail still resizes by dragging.

A new conversation stays local until the first send. Choose a folder,
knowledge bases, model, reasoning settings and permissions before sending.
Switching conversations saves the Desk layout and selected DAG run for
each session. Light, Dark and System persist across launches.

## Workspace HTML preview

Open an `.html` or `.htm` file in Workspace to read it inline. Switch between
**Show source** and **Show rendered** without reading the file again. HTML
scrolls as one document. PDF and Office previews keep their page controls.

- The browser build keeps common text, tables and inline CSS. It rebuilds
  static markup from an inert template and mounts it in a Rune `NativeView`
  as a sandboxed `srcdoc` frame with no permissions and no referrer. The
  frame has an opaque origin. Its content security policy blocks network
  resources, and the preview drops navigation targets and embedded documents.
- Native Rune imports read-only rich text, including headings, lists and
  emphasis. It has no embedded browser engine. Layout CSS and interactive
  widgets are unavailable.

Both clients use `fs.read`. Neither runs scripts, follows links or loads
images in this preview. Files over 2 MiB, incomplete reads and pages without
static content get a notice. **Open in browser** leaves the preview and can
run page code or make requests. Use it only for files you trust.

To check the browser frame in isolation with Playwright and an installed
Chromium, run `uv run --extra browser python scripts/check_html_preview.py`
from this directory. Append `chromium firefox` to check both engines.

## Run on a desktop

Install Rust through rustup and a Raven CLI that supports `raven web --print-url`,
with a configured model. The native window locates the CLI on `PATH`, then in
`~/.local/bin` and the conventional system directories (`raven.exe` and
`%USERPROFILE%\.local\bin` on Windows). It moves out of the home, instance and
filesystem-root directories to the instance scratch root when launched from a
desktop icon, matching the macOS launcher's rules.

### macOS

Install the Xcode Command Line Tools. From this directory, run:

```sh
cargo run --locked
```

For a Finder-launchable, ad-hoc signed bundle:

```sh
sh build.sh
open 'build/Raven Rune.app'
```

The installed Raven CLI supplies the Gateway. To open the previous WebKit host
instead of the native client:

```sh
RAVEN_RUNE_WEB_HOST=1 cargo run --locked
```

### Linux

Install the runtime libraries Rune loads when it opens a window. On Debian or
Ubuntu:

```sh
sudo apt-get install libxkbcommon0 libwayland-client0 libxkbcommon-x11-0 mesa-vulkan-drivers
```

From this directory, run the window with:

```sh
cargo run --locked
```

To build and stage a release executable with its icon and desktop entry:

```sh
sh build-linux.sh
```

The staged folder is `build/raven-rune-linux-<arch>/`. Run its `raven-rune`
directly, or open the generated `raven-rune.desktop` entry. Wayland
client-side decorations are built in for compositors such as GNOME that do
not draw server-side frames.

### Windows

Install the Visual Studio C++ build tools and Rust's MSVC toolchain through
rustup, then install Raven with the Windows installer so `raven.exe` is on
`PATH` or at `%USERPROFILE%\.local\bin\raven.exe`.

From this directory, run the window directly or build and stage the release
executable:

```powershell
cargo run --locked
.\build-windows.ps1
```

The staged executable is `build\raven-rune-windows-x64\raven-rune.exe` (the
script picks the ARM64 folder on an ARM64 host). The release binary uses the
Windows GUI subsystem, so launching it does not open a console window; a
missing or failing `raven.exe` is shown in the window's own error line.

## Build for the browser

The same view compiles to `wasm32` through Rune's web host. Install the wasm
target and the `wasm-bindgen` CLI version in `Cargo.lock`, then build:

```sh
rustup target add wasm32-unknown-unknown
cargo install wasm-bindgen-cli --version 0.2.130 --locked
sh web.sh --dev --out target/web
```

`web.sh` forwards its arguments to Rune's `web-build.sh` for the `raven-rune`
package: `--example NAME`, `--features LIST`, `--no-default-features`,
`--out DIR`, `--opt`, `--dev`, `--watch`, `--no-html` and `--names`. The
default output directory is `target/web`; `--dev` uses the faster `web-dev`
profile, and `--opt` shrinks the wasm with `wasm-opt`. After the build it
rewrites a generated `index.html` (one carrying the `generated by rune
web-build.sh` marker): it changes the title to `Raven`, adds the `theme-color`
meta tag and an inline SVG favicon read from
`ui-web/src/assets/raven-mark.svg`, gives the page the dark background and
loading style, and changes `Loading…` to `Loading Raven...`.

`web_bundle.py` copies `web/manifest.webmanifest.in` to `manifest.webmanifest`
and adds icons and a service worker. The worker tries the network first
and versions the cache by bundle contents. Open `/?view=connections` to go
straight to Agent Hub. Other shortcuts include `new`, `memory`, `tasks` and
`skills`. Use `/?preview=1&path=README.md` for a standalone file preview.
An optional `session` parameter identifies the file's conversation.

The bundle talks to the Gateway that serves it, using the sign-in cookie the
`/auth` page mints. Point `raven web` at the build:

```sh
RAVEN_UI_DIST=$PWD/target/web raven web --print-url
```

Open the printed link; the sign-in page redirects to the Rune UI and the
footer reads `Local gateway connected`.

To put this page in a wheel, build the release bundle into the directory the
wheel hook packages:

```sh
sh web.sh --out target/web
uv build --wheel   # from the repository root
```

The hook packages `desktop/rune/target/web` as `raven/ui/dist`, so an installed
`raven web` serves the Rune page with no `RAVEN_UI_DIST` override. In a source
checkout, `make build-page` (also run by `make build`) and the Docker web
stage prefer Rune and fall back to `ui-web/dist` if the toolchain is missing
or the build fails. Use `RAVEN_UI=rune` to require Rune or `RAVEN_UI=react`
to build React. Selecting React moves a previous Rune bundle under
`desktop/rune/target/previous-web.*/` so it cannot shadow the new page.
`make build-rune` builds Rune directly.

The server looks first at `RAVEN_UI_DIST`, then the packaged page, then a
complete `desktop/rune/target/web` bundle and finally `ui-web/dist`. An
invalid explicit override stops the lookup.

## Gateway end-to-end check

`tests/integration/test_rune_gateway_e2e.py` drives the real desktop launch
path (`raven web --print-url`) with an isolated `RAVEN_HOME`, a throwaway
config and the built Rune bundle. It exchanges the one-time sign-in link for
the port-scoped cookie, fetches `/`, `/app.js`, `/app_bg.wasm`,
`manifest.webmanifest` and `/sw.js` over HTTP, then opens an authenticated
`/rpc` WebSocket and runs `system.hello`, `session.create`, `session.list`,
`config.set` and `config.get`, checking the config write on disk. It needs no
provider credential and no external network. When Playwright and Chromium are
available, a second case loads the same served wasm page in a real browser,
signs in through `/auth`, and waits for the page's `system.hello` and gateway
reply.

Build the bundle, then run the test from the repository root:

```sh
(cd desktop/rune && sh web.sh --dev --out target/web)
uv run --frozen --python 3.12 --extra browser --extra dev --dev pytest \
  tests/integration/test_rune_gateway_e2e.py -m integration -q -n 0 --tb=short
```

`RAVEN_UI_DIST` may point at another complete Rune bundle. The test skips
locally when the bundle is absent and fails under CI; the desktop workflow's
`Rune web bundle` job builds the wasm on Linux, installs the browser extra and
runs this file, with the browser case using the runner's Chrome.

## Headless checks

```sh
cargo test --locked --lib
cargo run --locked -- --scene demo --snap /tmp/raven-rune.png --tree /tmp/raven-rune.json
```

`cargo test --locked --lib` runs the unit tests of the shared state machine,
protocol and view helpers. `cargo test --locked` runs those and the scripted
smoke suite below.

The snapshot uses built-in data and runs without a Gateway or a display
server. Choose one of 30 preview scenes with `--scene`.

| Area | Scenes |
| --- | --- |
| Main fixture and page previews | `demo`, `onboard`, `browser`, `dag`, `desk` |
| Sessions and connections | `session-restore`, `draft`, `agent-hub` |
| Browser routes | `web-connections`, `preview-window` |
| Tasks | `tasks-sessions`, `tasks-no-questions` |
| Memory | `memory-cloud`, `memory-everme`, `memory-note`, `memory-error`, `memory-store`, `memory-everme-ready`, `memory-everme-empty`, `memory-everme-session`, `memory-everme-session-page`, `memory-profile`, `memory-switching` |
| Trajectory | `trajectory`, `trajectory-paged`, `trajectory-fault`, `trajectory-long`, `trajectory-relations`, `trajectory-waterfall`, `trajectory-waterfall-long` |

In Trajectory, switch between List and Waterfall to follow the same entry.
Expand an agent and a turn to compare calls on the shared time axis.
The pin beside the detail tabs opens that tab on other entries in the
conversation when available. Pins last until the app closes or the browser
page reloads. The two waterfall scenes show overlapping workers and a
300-turn scroll test.

The 147 smoke tests drive the window headlessly. Run them serially because
each starts its own graphics context.

```sh
cargo test --locked --test smoke -- --test-threads=1
```

The main script in `scripts/smoke.json` checks the element tree at 51
checkpoints. It opens the session menu and delete confirmation, folds the
rail, walks every Settings section and visits Browser, Skills (including
the detail page and four tabs), Workspace, Tasks, Memory, Knowledge, DAG,
Subagents, Agents, Trajectory and Desk. It also edits a schedule and walks
the agent and machine forms. The page tests in `tests/smoke.rs` cover
onboarding, channel forms, file previews and fallbacks, the task board
and list, memory backends and pagination, trajectory renderers and
virtual scrolling, Desk panes, Browser and DAG.

The desktop CI workflow runs unit tests and builds the wasm bundle on
Linux. Linux and Windows both render the demo and run the smoke suite.
The macOS job checks native targets, builds the app bundle and renders
the demo from the packaged binary. The `--web-host-self-test` at the end
of `sh build.sh` checks the legacy WebKit navigation policy. Interactive
macOS menu and shortcut checks still need a Mac.

There are no performance, GPU memory or large-transcript benchmarks yet, and
CI does not measure them; the suite checks behaviour only. Planned work is to
add benchmarks for large-transcript scrolling, long-list layout and window
memory and first-frame cost, and to record their baselines before deciding
which become CI gates.
