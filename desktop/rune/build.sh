#!/bin/sh
# Build and ad-hoc sign the Rune prototype bundle on macOS.

set -eu

if [ "$(uname -s)" != Darwin ]; then
    printf '%s\n' 'Build the Raven Rune app bundle on macOS.' >&2
    exit 1
fi

here="$(cd "$(dirname "$0")" && pwd -P)"
cd "$here"
target="$here/build/cargo"
bundle="$here/build/Raven Rune.app"

MACOSX_DEPLOYMENT_TARGET=12.0 cargo build --locked --release --target-dir "$target"
mkdir -p "$bundle/Contents/MacOS"
install -m 755 "$target/release/raven-rune" "$bundle/Contents/MacOS/raven-rune"
install -m 644 "$here/Info.plist" "$bundle/Contents/Info.plist"
/usr/bin/codesign --force --sign - "$bundle"
printf '%s\n' "$bundle"
