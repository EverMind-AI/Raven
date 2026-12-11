# Raven Rune prototype

A native session client for macOS. It shows Raven sessions and their history,
streams Markdown replies, stops a running turn, and renders tool approval
requests with one-time allow and deny actions.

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

The client reuses the macOS launch script to start or attach to the local
Gateway. It exchanges the one-time link for a session cookie and speaks
JSON-RPC over the Gateway's loopback WebSocket. On reconnect it reloads the
open session and resumes its stream and pending approvals. A message whose
acknowledgement was interrupted stays in the composer for review.

## Headless preview

```sh
cargo test --locked
cargo run --locked -- --scene demo --snap /tmp/raven-rune.png --tree /tmp/raven-rune.json
```

The demo uses sample data and can be rendered without a Gateway or a display
server. Live mode focuses on local sessions, text messages and tool approvals.
