#!/bin/sh
# Build the shared Rune view as a static wasm bundle.
set -eu
here=$(CDPATH= cd -- "$(dirname -- "$0")" && pwd)
cd "$here"
rev=$(sed -n 's/.*rev = "\([0-9a-f]\{7\}\)[0-9a-f]*".*/\1/p' Cargo.toml | head -n 1)
script=$(ls "$HOME"/.cargo/git/checkouts/rune-*/"$rev"/scripts/web-build.sh 2>/dev/null | head -n 1)
if [ -z "$script" ]; then
    echo "Rune checkout not found; run 'cargo fetch' first." >&2
    exit 1
fi
exec "$script" raven-rune "$@"
