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
checkout point `RAVEN_UI_DIST` at the build as above, or run `make build-rune`
from the repository root.

## Headless checks

```sh
cargo test --locked
cargo run --locked -- --scene demo --snap /tmp/raven-rune.png --tree /tmp/raven-rune.json
```

The demo uses sample data and can be rendered without a Gateway or a display
server.

`cargo test --locked --test smoke -- --test-threads=1` drives the window
itself: the script in
`scripts/smoke.json` taps the real controls (settings and each of its
sections, then every full screen page, then the four tabs of the skills
page), and each checkpoint writes the element tree the test checks. It needs
no display, so it runs the same way on macOS, Linux and Windows. The cases
run one at a time because each starts its own headless graphics context.
