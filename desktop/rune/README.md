# Raven Rune client

A native Rune UI for Raven, shared by the desktop window and the browser
build. The session rail, transcript, composer, approvals and stop control
are drawn by Rune; the Gateway protocol is unchanged.

The WebKit host that loads the React page is still available behind
`RAVEN_RUNE_WEB_HOST=1` while the remaining surfaces (settings, skills and
tools, workspace) move to Rune.

See the [macOS build and verification guide (Chinese)](README.zh-CN.md) for
checkout, packaging, and smoke-test steps.

## Run on macOS

Install the Xcode Command Line Tools, Rust through rustup, and a Raven CLI
that supports `raven web --print-url`. Configure a Raven model before sending
a message. From this directory, run:

```sh
cargo run --locked
```

For a Finder-launchable, ad-hoc signed bundle:

```sh
sh build.sh
open 'build/Raven Rune.app'
```

The installed Raven CLI supplies the Gateway. To open the previous WebKit
host instead of the native client:

```sh
RAVEN_RUNE_WEB_HOST=1 cargo run --locked
```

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
