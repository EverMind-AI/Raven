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
messages="$here/build/cargo-build.jsonl"

case "$(uname -m)" in
    arm64) triple=aarch64-apple-darwin ;;
    x86_64) triple=x86_64-apple-darwin ;;
    *) printf '%s\n' 'Unsupported macOS architecture.' >&2; exit 1 ;;
esac

mkdir -p "$here/build"
if ! MACOSX_DEPLOYMENT_TARGET=12.0 cargo build --locked --release --target "$triple" \
    --target-dir "$target" --message-format=json-render-diagnostics > "$messages"; then
    printf 'Cargo build log at %s\n' "$messages" >&2
    exit 1
fi

bridge_dir="$(/usr/bin/python3 - "$messages" <<'PY'
import json
import sys

with open(sys.argv[1], encoding="utf-8") as messages:
    records = [json.loads(line) for line in messages if line.startswith("{")]
package = next(
    row["package_id"]
    for row in records
    if row["reason"] == "compiler-artifact" and row.get("executable")
    and row["target"]["name"] == "raven-rune"
)
print(next(
    row["out_dir"]
    for row in records
    if row["reason"] == "build-script-executed" and row["package_id"] == package
))
PY
)"
executable="$bundle/Contents/MacOS/raven-rune"
library="$bundle/Contents/Frameworks/libRavenRuneWebHost.dylib"
mkdir -p "$bundle/Contents/MacOS" "$bundle/Contents/Frameworks" "$bundle/Contents/Resources/scripts"
install -m 755 "$target/$triple/release/raven-rune" "$executable"
install -m 755 "$bridge_dir/libRavenRuneWebHost.dylib" "$library"
install -m 755 "$here/../macos/scripts/launch.sh" "$bundle/Contents/Resources/scripts/launch.sh"
install -m 644 "$here/Info.plist" "$bundle/Contents/Info.plist"
/usr/bin/install_name_tool -delete_rpath "$bridge_dir" "$executable"
/usr/bin/codesign --force --sign - "$library"
/usr/bin/codesign --force --sign - "$bundle"
/usr/bin/codesign --verify --deep --strict "$bundle"
"$executable" --web-host-self-test
printf '%s\n' "$bundle"
