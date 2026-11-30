#!/bin/sh
# Raven Desktop bootstrap (portable).
#
# Prints the one-time authenticated page URL on stdout. Intended to be called by
# the native macOS app; `raven web --print-url` opens no browser because the app
# itself is the window.
#
# The CLI owns the whole gateway lifecycle: it attaches when one is running,
# waits for one that is starting, and starts one when there is none. This script
# deliberately never signals a gateway -- an empty probe can mean "still
# booting", and stopping it there killed the launch it was trying to join.

set -u

# Finder-launched apps get a minimal PATH, so the conventional install
# directories are appended as a fallback. They go after the inherited PATH:
# prepending them let a stale ~/.local/bin/raven shadow the CLI the caller had
# actually selected.
export PATH="${PATH:+$PATH:}$HOME/.local/bin:/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin:/usr/sbin:/sbin"

# Resolve the `raven` CLI. Prefer PATH, then the conventional uv location.
# Resolve to an absolute path before the cwd change below: a relative PATH
# entry would otherwise name a different file once the launcher moves.
if command -v raven >/dev/null 2>&1; then
    RAVEN="$(command -v raven)"
    case "$RAVEN" in
        /*) ;;
        *) RAVEN="$(cd "$(dirname "$RAVEN")" && pwd)/$(basename "$RAVEN")" ;;
    esac
else
    RAVEN="$HOME/.local/bin/raven"
fi

if [ ! -x "$RAVEN" ]; then
    echo "raven CLI not found on PATH or at ~/.local/bin/raven" >&2
    exit 1
fi

# A Finder/Dock launch starts in `/`. `raven web` runs a standalone serve when
# a gateway already holds the lock, and serve refuses a session root that is
# the agent home, contains it, or sits inside one of its protected trees. The
# paths below cover the launch directories this can actually see; anything
# else is left alone, so a launch from a real project directory stays put.
#
# Resolve the environment value before the move. The CLI accepts relative
# paths and expands ~, so exporting the original spelling after changing cwd
# would make it name a different instance.
physical() { (cd "$1" 2>/dev/null && pwd -P) || printf '%s' "$1"; }
absolute() {
    case "$1" in
        /*) printf '%s' "$1" ;;
        *) printf '%s/%s' "$(pwd -P)" "$1" ;;
    esac
}
raven_home="$HOME/.raven"
if [ -n "${RAVEN_HOME:-}" ]; then
    case "$RAVEN_HOME" in
        *[![:space:]]*)
            raven_home="$RAVEN_HOME"
            case "$raven_home" in
                "~") raven_home="$HOME" ;;
                # Quote the tilde in the pattern: unquoted, the shell expands
                # it to $HOME/ before matching, nothing matches, and the
                # prefix is never stripped.
                "~/"*) raven_home="$HOME/${raven_home#"~/"}" ;;
            esac
            raven_home="$(absolute "$raven_home")"
            export RAVEN_HOME="$raven_home"
            ;;
    esac
fi

# Compare in the physical form `pwd -P` reports: a home reached through a
# symlink (RAVEN_HOME=/tmp/x, where /tmp is /private/tmp on macOS) would
# otherwise never match and the move would be skipped for exactly the
# directory serve refuses.
home_phys="$(physical "$HOME")"
raven_home_phys="$(physical "$raven_home")"
case "$(pwd -P)" in
    /|"$home_phys"|"$raven_home_phys"|"$raven_home_phys/workspace")
        launch_dir="$raven_home/tmp"
        mkdir -p "$launch_dir" 2>/dev/null || launch_dir="${TMPDIR:-/tmp}"
        cd "$launch_dir" 2>/dev/null || cd "${TMPDIR:-/tmp}" 2>/dev/null || true
        ;;
esac

exec "$RAVEN" web --print-url
