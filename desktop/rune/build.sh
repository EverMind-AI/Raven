#!/bin/sh
# Build and ad-hoc sign the native Rune bundle on macOS.

set -eu

if [ "$(uname -s)" != Darwin ]; then
    printf '%s\n' 'Build the Raven Rune app bundle on macOS.' >&2
    exit 1
fi

here="$(cd "$(dirname "$0")" && pwd -P)"
cd "$here"
target="$here/build/cargo"
case "$(uname -m)" in
    arm64) triple=aarch64-apple-darwin ;;
    x86_64) triple=x86_64-apple-darwin ;;
    *) printf '%s\n' 'Unsupported macOS architecture.' >&2; exit 1 ;;
esac

mkdir -p "$here/build"
MACOSX_DEPLOYMENT_TARGET=12.0 cargo build --locked --release --target "$triple" --target-dir "$target"
staging=$(mktemp -d "$here/build/rune.XXXXXX")
bundle="$staging/Raven Rune.app"
executable="$bundle/Contents/MacOS/raven-rune"
mkdir -p "$bundle/Contents/MacOS"
install -m 755 "$target/$triple/release/raven-rune" "$executable"
install -m 644 "$here/Info.plist" "$bundle/Contents/Info.plist"
/usr/bin/codesign --force --sign - "$bundle"
/usr/bin/codesign --verify --deep --strict "$bundle"
dest="$here/build/Raven Rune.app"
if [ -e "$dest" ]; then
    mv "$dest" "$staging/previous.app"
fi
mv "$bundle" "$dest"
rm -rf "$staging"
printf '%s\n' "$dest"
