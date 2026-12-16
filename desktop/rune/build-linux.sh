#!/bin/sh
# Build and stage the Rune desktop executable on Linux.

set -eu

if [ "$(uname -s)" != Linux ]; then
    printf '%s\n' 'Build the Raven Rune app on Linux.' >&2
    exit 1
fi

here="$(cd "$(dirname "$0")" && pwd -P)"
cd "$here"
arch="$(uname -m)"
case "$arch" in
    x86_64) triple=x86_64-unknown-linux-gnu ;;
    aarch64) triple=aarch64-unknown-linux-gnu ;;
    *) printf '%s\n' 'Unsupported Linux architecture.' >&2; exit 1 ;;
esac

mkdir -p "$here/build"
cargo build --locked --release --target "$triple" --target-dir "$here/build/cargo"

out="$here/build/raven-rune-linux-$arch"
rm -rf "$out"
mkdir -p "$out"
install -m 755 "$here/build/cargo/$triple/release/raven-rune" "$out/raven-rune"
install -m 644 "$here/../../ui-web/src/assets/raven.png" "$out/raven.png"
cat > "$out/raven-rune.desktop" <<DESKTOP
[Desktop Entry]
Type=Application
Name=Raven Rune
Comment=Raven AI client
Exec=$out/raven-rune
Icon=$out/raven.png
Terminal=false
Categories=Development;
DESKTOP
printf '%s\n' "$out"
