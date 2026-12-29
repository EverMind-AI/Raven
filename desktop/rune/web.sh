#!/bin/sh
# Build the shared Rune view as a static wasm bundle.
set -eu
here=$(CDPATH= cd -- "$(dirname -- "$0")" && pwd)
cd "$here"
rev=$(sed -n 's/.*rev = "\([0-9a-f]\{7\}\)[0-9a-f]*".*/\1/p' Cargo.toml | head -n 1)
script=$(ls "${CARGO_HOME:-$HOME/.cargo}"/git/checkouts/rune-*/"$rev"/scripts/web-build.sh 2>/dev/null | head -n 1)
if [ -z "$script" ]; then
    echo "Rune checkout not found; run 'cargo fetch' first." >&2
    exit 1
fi
# Unoptimized Client::act exceeds wasm-bindgen's 50,000-local limit.
export CARGO_PROFILE_WEB_DEV_OPT_LEVEL=${CARGO_PROFILE_WEB_DEV_OPT_LEVEL:-1}
"$script" raven-rune "$@"
python3 "$here/web_bundle.py" "$@"
