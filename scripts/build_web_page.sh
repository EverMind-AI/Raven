#!/bin/sh
# Build the served web page: the Rune wasm bundle when its toolchain is
# available and the build succeeds, otherwise the legacy React page.
# RAVEN_UI selects the policy: auto (default), rune (require Rune), or react.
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

mode=${RAVEN_UI:-auto}

have_rune() {
  command -v cargo >/dev/null 2>&1 || return 1
  command -v wasm-bindgen >/dev/null 2>&1 || return 1
  if command -v rustup >/dev/null 2>&1; then
    (cd desktop/rune && rustup target list --installed 2>/dev/null) | grep -qx wasm32-unknown-unknown || return 1
  fi
  return 0
}

build_rune() {
  (
    cd desktop/rune \
      && cargo fetch --locked \
      && sh web.sh --out target/web ${RUNE_WEB_FLAGS:-}
  ) \
    && [ -f desktop/rune/target/web/index.html ] \
    && [ -f desktop/rune/target/web/app.js ] \
    && [ -f desktop/rune/target/web/app_bg.wasm ]
}

run_page_python() {
  if command -v uv >/dev/null 2>&1; then
    uv run --no-project --python "${PYTHON_VERSION:-3.12}" python ui-web/build.py
  else
    python3 ui-web/build.py
  fi
}

build_react() {
  npm ci --prefix ui-web \
    && npm run --prefix ui-web build \
    && run_page_python
}

case "$mode" in
  rune)
    build_rune
    selected=desktop/rune/target/web
    ;;
  react)
    build_react
    selected=ui-web/dist
    ;;
  auto)
    if have_rune && build_rune; then
      selected=desktop/rune/target/web
    else
      if have_rune; then
        echo "Rune page build failed; falling back to the legacy React page." >&2
      else
        echo "Rune wasm toolchain not found; building the legacy React page (RAVEN_UI=rune requires it)." >&2
      fi
      build_react
      selected=ui-web/dist
    fi
    ;;
  *)
    echo "build_web_page.sh: RAVEN_UI must be auto, rune or react (got '$mode')" >&2
    exit 2
    ;;
esac

# Both the wheel and source resolver prefer a previous Rune build over React.
if [ "$selected" = ui-web/dist ] && [ -d desktop/rune/target/web ]; then
  old=$(mktemp -d desktop/rune/target/previous-web.XXXXXX)
  mv desktop/rune/target/web "$old/web"
  echo "Previous Rune build moved to $old/web" >&2
fi

if [ -n "$out" ]; then
  cp -a "$selected"/. "$out"/
fi
