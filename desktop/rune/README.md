# Raven Rune client

A native Rune UI for Raven, shared by the desktop window and the browser
build. The session rail, transcript, composer, approvals and stop control
are drawn by Rune. The native window runs on macOS, Linux and Windows.
The same view compiles to WebAssembly for `raven web`.

Rune is the only desktop and browser client. The React page and the macOS
WebKit host have been removed. The terminal client still uses React/Ink.

See the [desktop build and verification guide (Chinese)](README.zh-CN.md) for
checkout, packaging, and smoke-test steps.

## Conversations and navigation

The desktop rail starts at 264 logical pixels and resizes by dragging.
Its five main actions open a new session, Connectors, Skills & Tools,
Memory and Task Board. More opens Knowledge and session import.
Use the magnifier to search sessions. Settings opens a dialog up to
1240 × 820 with seven sections in three groups. General controls language,
theme, avatar style and reduced motion.

The transcript and composer share a column up to 1112 logical pixels wide.
The header floats over the conversation. Use its view switch to open
Trajectory or its workspace button to open Diff, Files, Browser and
Subagents in a side pane. Its default width is 420 logical pixels.
Drag the divider to resize the pane from 320 to 1200 pixels, subject to
the chat's 430-pixel minimum width. With the divider focused, press Left
or Right to move it 10 pixels, or hold Shift to move it 40 pixels. Rune
saves both drag and keyboard adjustments under `raven.gui.wsw`. At window
widths of 1040 logical pixels or less, the pane takes over the chat column.
Desk reuses the saved width when opening a pane and adjusts it as columns
change. Switching conversations restores the Desk layout for each session.

Task Board shows groups across conversations. Filter by conversation, include
completed groups, or switch between Board and List in the page header.
For the current conversation, open Tasks in the Desk palette. Expand a group
and select a task on a step, or open a task from its delivery card. A task
with one step opens directly on that step. Select a graph node to read its
Context or Work order. Expand the pane to keep the graph beside the detail.
Stopping a running graph from a step stops the whole run.
The Diff tab lists the conversation's edits first, followed by Task changes.
Select a task file to read the patch from the node that changed it.

Subagents opens directly on instances. Open an instance in Desk to change
its mode or model. Choosing a pane hides the Desk palette. Use the header
button to bring the palette back without closing the panes. With two panes,
drag a pane header horizontally to switch to columns or vertically to stack
them. Drag the dividers to resize the panes. Each conversation remembers
the orientation and split ratios. Release the palette within 34 logical
pixels of its dock on both axes to snap it back.

Browser tabs show a letter until the Gateway returns an icon through
`browser.favicon`. The letter stays visible if the icon is unavailable.

Below 640 logical pixels the rail becomes a drawer. The bottom bar links to
Chat, Connectors, Skills & Tools, Memory and Task Board. It folds on scroll,
expands on a tap or reverse scroll, and makes room for the software keyboard.

A new conversation stays local until the first send. Choose a team member
on the welcome screen to read about its role. A quick task appends a prompt
to the draft. Use `+` for attachments and templates and `@` for folders and
knowledge bases. The live row stays above the composer while work continues.
Draft text is saved locally per conversation. Staged files follow the draft
when switching conversations in the same run. Dispatch messages render as
Markdown.

In Connectors, switch between Agents, Channels and Machines. Open a card to
configure or test a connection. In Skills & Tools, use All to manage installed
skills or Skillhub to search the catalogue, inspect files and install a skill
globally or in a project. Tools, MCP and Plugins have separate tabs.

More opens the Knowledge library, where you can pin or star a collection,
switch between grid and list views, preview a document and edit its chunks.
Choosing Import in More opens the session package picker directly. The rail
shows sync progress and offers resume or retry when available. Export lets
you select completed turns for a session package or a problem report.

## Localization

UI copy comes from the repo-root `i18n/messages.json`. The `ui` section is
shared with the React reference and the terminal client. Rune keeps this
wording intact. Rune-specific phrases live under `rune`. `i18n.rs` looks
up a phrase in `rune` first, then falls back to the `ui` entry with the same
English text. Placeholders and tool status messages addressed by `gui.*` key
use `shared()` or `shared_fill()`.
After editing the catalogue, run `node ui-tui/scripts/gen-i18n.mjs` from
the repository root to regenerate the terminal client messages.

The catalogue has 3,728 shared UI keys and 1,980 Rune entries. Composed
labels use whole templates so each language controls word order and
punctuation. Run
`python3 desktop/rune/scripts/check_i18n_parity.py` from the repository
root to check the catalogue and Rune source against `origin/main`. It fails on
any changed `ui` key, divergent Chinese translation, missing phrase, or
unlocalized literal. `cargo test --locked --lib` also checks that `rune`
translations agree with the shared `ui` table.

## Flat avatars

Rune uses the SVG for still avatars and reduced motion. Animated Flat
avatars use five bundled WebP files sampled at 20 fps. To regenerate them
after changing the SVG keyframes, install system Cairo and run the following
command from `desktop/rune`.

```sh
uv run --no-project scripts/gen_flat_avatars.py
```

The script pins CairoSVG and Pillow in its inline dependencies. Only asset
generation needs those packages. Desktop and browser builds, tests and
runtime use the checked-in drawings.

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
desktop icon.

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

The installed Raven CLI supplies the Gateway. The signed app launches the
native Rune executable directly.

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
target and the `wasm-bindgen` CLI version in `Cargo.lock`. Use Bash and Python 3.11 or newer (`python3` on PATH). From this directory, run

```sh
rustup target add wasm32-unknown-unknown
cargo install wasm-bindgen-cli --version 0.2.130 --locked
cargo fetch --locked
sh web.sh --dev --out target/web
```

`web.sh` forwards its arguments to Rune's `web-build.sh` for the `raven-rune`
package: `--example NAME`, `--features LIST`, `--no-default-features`,
`--out DIR`, `--opt`, `--dev`, `--watch`, `--no-html` and `--names`. The
default output directory is `target/web`; `--dev` uses the faster `web-dev`
profile, and `--opt` shrinks the wasm with `wasm-opt`. After the build it
rewrites a generated `index.html` (one carrying the `generated by rune
web-build.sh` marker): it changes the title to `Raven`, adds light and dark
`theme-color` meta tags and an inline SVG favicon read from
`desktop/rune/assets/raven-mark.svg`, gives the page the dark background and
loading style, and changes `Loading…` to `Loading Raven...`.

`web_bundle.py` copies `web/manifest.webmanifest.in` to `manifest.webmanifest`
and adds icons and a service worker. The worker tries the network first
and versions the cache by bundle contents. Open `/?view=connections` to go
straight to Connectors. The four installed shortcuts use `new`, `memory`,
`tasks` and `skills`. Use `/?preview=1&path=README.md` for a standalone file preview.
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
stage both require Rune. A missing toolchain or failed build stops the build.
`make build-rune` is an alias for `make build-page`. For a development build,
run `make build-page RUNE_WEB_FLAGS=--dev` and then `uv run raven web`.
The Vite development command has been removed.

An explicit `RAVEN_UI_DIST` must contain an index file. An invalid override
stops the lookup. Otherwise the server checks the packaged page and then
`desktop/rune/target/web` for `index.html`, `app.js` and `app_bg.wasm`.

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

On Linux, `cargo test --locked --lib` runs 1,081 unit tests for the shared
state machine, protocol and view helpers. To include all 208 smoke tests
and six virtualization tests, run `cargo test --locked -- --test-threads=1`.

The snapshot uses built-in data and runs without a Gateway or a display
server. Choose one of 56 preview scenes with `--scene`.

| Area | Scenes |
| --- | --- |
| Main fixture and page previews | `demo`, `browser`, `dag`, `desk` |
| Setup and transfer | `onboard`, `onboard-azure`, `onboard-full`, `export`, `export-report`, `export-working`, `import-running`, `import-paused`, `import-finished`, `import-duplicate` |
| Knowledge | `knowledge`, `knowledge-document` |
| Skills & Tools | `skills`, `skills-hub`, `skills-hub-project`, `skills-tools`, `skills-mcp`, `skills-plugins` |
| Sessions and connections | `session-restore`, `session-restore-dag`, `draft`, `live-row`, `clarify-batch`, `agent-hub`, `agent-stale` |
| Browser routes | `web-connections`, `preview-window` |
| Tasks | `tasks-sessions`, `tasks-no-questions` |
| Memory | `memory-cloud`, `memory-everme`, `memory-note`, `memory-error`, `memory-store`, `memory-everme-ready`, `memory-everme-empty`, `memory-everme-session`, `memory-everme-session-page`, `memory-profile`, `memory-switching` |
| Trajectory | `trajectory`, `trajectory-paged`, `trajectory-fault`, `trajectory-long`, `trajectory-relations`, `trajectory-waterfall`, `trajectory-waterfall-long` |
| Benchmarks | `bench-transcript-600`, `bench-transcript-2400`, `bench-trajectory-1200`, `bench-block-400`, `bench-waterfall-1200` |

The default `onboard` scene shows Model and Search. Use `onboard-full` to
exercise the additional Agents and Sync steps. `onboard-azure` shows the
deployment and API version fields. `export-report` opens the problem form,
`export-working` asks whether to discard an export, and `agent-stale` lets
you try agent migration.

In Trajectory, expand an agent and a turn to compare calls on the waterfall.
Zoom or pan the time axis, drag a range to filter rows, or replay the session.
Select an entry to open the floating details card. Overview summarizes the
entry, and Files and Messages load content on demand. Each tab remembers
its scroll position for that entry. Close the card to return focus to the
waterfall. Double-click a row to reset the zoom.
The pin beside the detail tabs opens that tab on other entries in the
conversation when available. Pins last until the app closes or the browser
page reloads. The two waterfall scenes show overlapping workers and a
300-turn scroll test.

The 208 smoke tests drive the window headlessly. Run them serially because
each starts its own graphics context. They check that hovering or focusing
an attachment reveals its remove button, Escape closes focused Trajectory
details, Enter and Space activate controls, and dragging the workspace
divider resizes the pane.

```sh
cargo test --locked --test smoke -- --test-threads=1
```

The main script in `scripts/smoke.json` checks the element tree for expected
controls and layout warnings at 52 checkpoints across 78 events. It opens
the session menu and delete confirmation, folds the rail, walks every
Settings section and visits Browser, Skills (including the detail dialog
and four tabs), Workspace, Task Board, Memory, Knowledge, a task graph in
Desk, Subagents, Agents and Trajectory. It also edits a schedule, switches
providers in the agent model picker, selects a model and opens the machine
registration form. The page tests in `desktop/rune/tests/smoke.rs` cover
onboarding, channel forms, batch clarification, file previews and fallbacks,
the task board and list, memory backends and pagination, narrow layouts,
animated and reduced-motion memory figures, trajectory renderers and virtual
scrolling, Desk palette visibility, instance mode and model menus, Browser,
task graphs, node records and file changes.

On Linux, desktop CI runs unit tests, builds the wasm bundle, exercises it
with the real Gateway and runs the virtualization tests and benchmarks.
Linux and Windows both render the demo and run the smoke suite.
The macOS job checks native targets, builds the app bundle and renders
the demo from the packaged binary after checking the deployment target. Interactive
macOS menu and shortcut checks still need a Mac.

## Performance benchmarks

The benchmark scenes in `src/lib.rs` drive the real headless view and measure
startup, large-transcript and large-trajectory layout, scrolling, element-tree
size and peak process memory (`wait4` RSS). Build the binary and run the
report script from this directory:

```sh
cargo build --locked --bin raven-rune
python3 scripts/bench_rune.py --binary target/debug/raven-rune
# Median of three runs, with JSON and Markdown reports:
python3 scripts/bench_rune.py --binary target/debug/raven-rune --repeat 3 \
  --json-out /tmp/rune-bench.json --markdown-out /tmp/rune-bench.md
# Deterministic virtualization regression test (also run in CI):
cargo test --locked --test bench -- --test-threads=1
```

The script exits non-zero when a structural bound breaks (for example a long
list mounting every row) and prints a Markdown table. Timings and memory are
reported for comparison, not gated, because CI runner speed varies.

### What is covered

| Case | Scene | Measures |
| --- | --- | --- |
| `startup-demo` | `demo` | Cold startup, first rendered frame (`--snap --first-pixels`), peak RSS, element tree |
| `transcript-600-initial`, `transcript-2400-initial` | `bench-transcript-600`, `bench-transcript-2400` | 600-entry / 300-turn and 2400-entry / 1200-turn virtualized transcripts: first layout CPU, mount count, tree size, RSS |
| `transcript-2400-rendered` | `bench-transcript-2400` | Cold first rendered frame of the 2400-entry transcript (first-pixel marker, RSS) |
| `transcript-2400-scroll` | `bench-transcript-2400` | Six scroll checkpoints through the 2400-entry transcript (wheel events): mounted rows per checkpoint, per-frame CPU p50/p95/max, RSS |
| `trajectory-1200-initial`, `trajectory-1200-scroll` | `bench-trajectory-1200` | 1200 entries, 240 blocks and 241 tabs: waterfall scrolling, overview sections and virtualized tabs |
| `block-400` | `bench-block-400` | A 400-message outline with virtualized, initially folded rows |
| `waterfall-1200` | `bench-waterfall-1200` | 1200-turn waterfall virtual rows |

Structural bounds checked in both `desktop/rune/tests/bench.rs` and the script: transcript
mounted rows stay within 40 at 600 and 2400 entries and at every scroll
checkpoint. Scrolling must change the mounted window. The trajectory checks
cover the overview sections and allow up to 40 rows and 24 tabs. The
400-message outline starts folded with at most 40 rows mounted. The
1200-turn waterfall also mounts at most 40 rows. Both checks compare the
transcript row counts at 600 and 2400 entries.

### Not covered

- **GPU memory (VRAM)**: not measured. Rune's headless tooling exposes no
  VRAM counters, wgpu has no portable per-process VRAM query, and CI runners
  have no discrete GPU (the report names `cpu-painter` when Rune falls back
  from wgpu). `startup-demo` and `transcript-2400-rendered` report which
  renderer ran (`wgpu-headless` or `cpu-painter`). Real GPU VRAM needs
  measurement on target hardware with vendor tools.
- Real display-present pacing, vsync, compositor cost and interactive input
  latency: the runs use Rune's virtual headless clock and offscreen frames.
  Frame CPU times cover layout, commit and, for rendered cases, the first
  frame raster, not a steady 60 fps GPU display loop.
- The macOS and Windows native window paths, the WebAssembly bundle and
  gateway / LLM / network latency.
- Long-running memory growth over time: RSS is peak process memory for one
  run.

### Baseline

Measured on 2026-12-31 on Linux x86_64 (Ubuntu 24.04.4, Intel Xeon Platinum
8457C, 32 logical CPUs, rustc 1.99.1, Python 3.13.13) with a debug build
(`cargo build --offline --bin raven-rune`). We ran
`python3 scripts/bench_rune.py --binary target/debug/raven-rune --repeat 3`
with a fresh `RUNE_PREFS_DIR` and report the medians. Wall time, CPU time
and peak RSS depend on the host. The two rendered cases used
`wgpu-headless` at 1060x730. Layout-only cases skip GPU setup.
The CI workflow runs the regression test and the script on ubuntu-latest
and writes the Markdown report to the job summary.

| Case | Scene | Renderer | Wall ms | CPU ms | Peak RSS MiB | First frame ms | Frame CPU p50/p95/max ms | Elements | Mounted | Tree KiB |
| --- | --- | --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| `startup-demo` | `demo` | wgpu-headless | 7021.0 | 7562.6 | 329.2 | 1144.2 | 1144.2 / 1144.2 / 1144.2 | 296 | 2 rows | 301.2 |
| `transcript-600-initial` | `bench-transcript-600` | layout-only | 1622.6 | 1614.0 | 127.7 | 1167.2 | 37.7 / 1167.2 / 1167.2 | 875 | 6 rows | 853.8 |
| `transcript-2400-initial` | `bench-transcript-2400` | layout-only | 2763.5 | 2762.2 | 153.7 | 1713.5 | 95.7 / 1713.5 / 1713.5 | 2675 | 6 rows | 2551.9 |
| `transcript-2400-rendered` | `bench-transcript-2400` | wgpu-headless | 7724.3 | 8254.3 | 350.7 | 1865.6 | 1865.6 / 1865.6 / 1865.6 | 2675 | 6 rows | 2551.5 |
| `transcript-2400-scroll` | `bench-transcript-2400` | layout-only | 20848.0 | 20840.4 | 157.7 | 1704.8 | 105.6 / 346.3 / 1704.9 | 2675 | 6-7 rows / 6 checkpoints | 2551.9 |
| `trajectory-1200-initial` | `bench-trajectory-1200` | layout-only | 1188.7 | 1178.8 | 116.5 | 761.3 | 0.9 / 761.3 / 761.3 | 2108 | 24 entries / 240 blocks / 11 tabs | 2613.9 |
| `trajectory-1200-scroll` | `bench-trajectory-1200` | layout-only | 4218.8 | 4214.0 | 122.6 | 763.5 | 1.0 / 100.8 / 763.5 | 2108 | 24-36 entries / 240 blocks / 12 tabs | 2613.9 |
| `block-400` | `bench-block-400` | layout-only | 565.1 | 560.2 | 97.1 | 414.1 | 0.4 / 414.1 / 414.1 | 236 | 10 messages | 282.6 |
| `waterfall-1200` | `bench-waterfall-1200` | layout-only | 978.3 | 976.6 | 111.9 | 627.5 | 0.5 / 627.5 / 627.5 | 1876 | 25 rows | 1361.9 |

### Findings from the baseline

- The virtualized transcript mounts 6 rows at both 600 and 2400 entries.
  It mounts 6-7 across the scroll checkpoints (entry IDs 2395-2400 at rest,
  2250-2256 after five wheel events). Peak RSS rises from 127.7 MiB
  (600 entries) to 153.7 MiB (2400 entries) in layout-only runs, and from
  329.2 MiB (demo) to 350.7 MiB (2400 entries) for rendered first frames.
- The turn navigator (`turn_nav` in `src/view.rs`) mounts one mark and one
  bar per turn (600 elements at 300 turns, 2400 at 1200 turns). The element
  count grows from 875 to 2675. The JSON tree grows from 854 to 2552 KiB,
  and frame CPU p50 rises from 37.7 to 95.7 ms.
  The React reference (`features/transcript/TurnNav.tsx`) uses `turns.map`
  to mount one button and one bar for every turn. Both clients mount the
  entire navigator, so its cost grows linearly with the turn count.
- The trajectory overview mounts all 240 block sections in one scrolling
  pane. It shows 24 entry rows initially (24-36 while scrolling) and 11-12
  virtualized tabs. The tree has 2108 elements and occupies 2614 KiB.
  Frame CPU p50 is 0.9-1.0 ms. The 400-message outline starts folded and
  mounts 10 messages (236 elements, p50 0.4 ms). The 1201-row waterfall
  mounts 25 rows (1876 elements, p50 0.5 ms).
