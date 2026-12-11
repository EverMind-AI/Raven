# Raven Rune prototype

A Rune window for macOS that hosts Raven's existing Web UI in WKWebView. It
shares the desktop launch and WebKit controller with `Raven.app`, so the
session rail, settings, skills and tools, and workspace use the views served
by the local Gateway.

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

The bundle includes the WebKit host library and launch script. The build
runs the shared navigation self-test against the packaged executable. The
installed Raven CLI supplies the Gateway and its Web UI assets.

## Native session prototype

```sh
cargo test --locked
cargo run --locked -- --scene demo --snap /tmp/raven-rune.png --tree /tmp/raven-rune.json
RAVEN_RUNE_NATIVE_SESSION=1 cargo run --locked
```

The demo uses sample data and can be rendered without a Gateway or a display
server. The native Rune session client is available for live sessions, text
messages and tool approvals.
