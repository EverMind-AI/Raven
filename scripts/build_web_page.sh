#!/bin/sh
# Build the Rune browser bundle and optionally copy it into an empty directory.
set -eu

usage() {
  echo "usage: $0 [--out DIR]" >&2
}

root=$(CDPATH= cd -- "$(dirname -- "$0")/.." && pwd)
out=""
while [ $# -gt 0 ]; do
  case "$1" in
    --out)
      [ $# -ge 2 ] || { usage; exit 2; }
      case "$2" in
        "") usage; exit 2 ;;
        /*) out=$2 ;;
        *) out=$PWD/$2 ;;
      esac
      shift 2
      ;;
    *)
      usage
      exit 2
      ;;
  esac
done
if [ -n "$out" ]; then
  mkdir -p "$out"
  if [ -n "$(ls -A "$out")" ]; then
    echo "build_web_page.sh: --out needs an empty directory" >&2
    exit 2
  fi
fi
cd "$root"

have_rune() {
  command -v cargo >/dev/null 2>&1 || return 1
  command -v wasm-bindgen >/dev/null 2>&1 || return 1
  if command -v rustup >/dev/null 2>&1; then
    (cd desktop/rune && rustup target list --installed 2>/dev/null) | grep -qx wasm32-unknown-unknown || return 1
  fi
  return 0
}

if ! have_rune; then
  echo "Rune requires cargo, the wasm32-unknown-unknown target and wasm-bindgen-cli. See desktop/rune/README.md." >&2
  exit 1
fi

cd desktop/rune
mkdir -p target
stage=$(mktemp -d target/web-build.XXXXXX)
trap 'rm -rf "$stage"' EXIT
if ! cargo fetch --locked || ! sh web.sh --out "$stage/web" ${RUNE_WEB_FLAGS:-}; then
  echo "Rune page build failed." >&2
  exit 1
fi
for file in index.html app.js app_bg.wasm; do
  if [ ! -s "$stage/web/$file" ]; then
    echo "Incomplete Rune page build: missing $file." >&2
    exit 1
  fi
done
if [ -e target/web ]; then
  mv target/web "$stage/previous"
fi
if ! mv "$stage/web" target/web; then
  trap - EXIT
  echo "Could not install the Rune bundle. Build files remain in $stage." >&2
  exit 1
fi
if [ -n "$out" ]; then
  cp -a target/web/. "$out"/
fi
