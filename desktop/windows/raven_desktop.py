"""Raven Desktop for Windows: a window onto the Raven web UI.

The app does not ship a second UI. On launch it asks the installed ``raven`` CLI
for the one-time authenticated URL (``raven web --print-url``, in the scratch
root ``raven serve`` accepts), loads it into a WebView2 window, and — when it
started the gateway itself — stops it on close. The page is served live by that
gateway, so a UI change needs no rebuild of this executable: rebuild the page
and relaunch.

``raven web --print-url`` attaches to a running gateway, waits for one that is
starting, or starts a resident one. Only the last case is ours to stop: a
gateway somebody else started keeps running, exactly as the macOS launcher
leaves it.
"""

from __future__ import annotations

import ctypes
import os
import socket
import subprocess
import sys
import threading
import time
from pathlib import Path

APP_NAME = "Raven"
DEFAULT_PORT = 18792
URL_TIMEOUT_S = 240

HERE = Path(__file__).resolve().parent


def raven_home() -> Path:
    return Path(os.environ.get("RAVEN_HOME") or Path.home() / ".raven")


def desktop_dir() -> Path:
    """Where this shell keeps its own state: window geometry and the WebView2
    profile whose localStorage survives a restart. Under the raven home so the
    whole of a user's Raven state stays in one place."""
    root = raven_home() / "desktop"
    root.mkdir(parents=True, exist_ok=True)
    return root


def window_state_file() -> Path:
    return desktop_dir() / "window.json"


def webview_profile_dir() -> Path:
    profile = desktop_dir() / "webview-profile"
    profile.mkdir(parents=True, exist_ok=True)
    return profile


def scratch_root() -> Path:
    """The directory ``raven serve`` accepts as a session root, and where a
    terminal-less launch runs from: ``/`` contains the agent home and is refused."""
    root = raven_home() / "tmp"
    root.mkdir(parents=True, exist_ok=True)
    return root


def find_cli() -> Path | None:
    home = Path.home() / ".local" / "bin"
    candidates = [
        home / "raven.exe",
        home / "raven.cmd",
        Path(sys.executable).parent / "raven.exe",
    ]
    for candidate in candidates:
        if candidate.is_file():
            return candidate
    found = _which("raven.exe") or _which("raven.cmd")
    return Path(found) if found else None


def _which(name: str) -> str | None:
    for entry in os.environ.get("PATH", "").split(os.pathsep):
        if not entry:
            continue
        candidate = Path(entry) / name
        if candidate.is_file():
            return str(candidate)
    return None


def gateway_up(port: int = DEFAULT_PORT, host: str = "127.0.0.1") -> bool:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.settimeout(0.4)
        return sock.connect_ex((host, port)) == 0


def read_port() -> int:
    """The port the last serve recorded, so a non-default one is honoured."""
    import json

    try:
        data = json.loads((raven_home() / "serve.json").read_text(encoding="utf-8"))
        port = int(data.get("port") or DEFAULT_PORT)
        return port if 0 < port < 65536 else DEFAULT_PORT
    except Exception:  # noqa: BLE001 - an unreadable record just means the default
        return DEFAULT_PORT


def auth_url(cli: Path) -> str:
    """Ask the CLI for a fresh one-time URL, starting the gateway if it is down.

    The CLI detaches its supervisor and prints the URL on stdout; progress and
    errors go to stderr. A bare ``raven web`` would open a browser tab as well,
    which is what this app exists to avoid.
    """
    flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    proc = subprocess.run(
        [str(cli), "web", "--print-url"],
        cwd=str(scratch_root()),
        capture_output=True,
        text=True,
        timeout=URL_TIMEOUT_S,
        creationflags=flags,
        encoding="utf-8",
        errors="replace",
    )
    for line in reversed(proc.stdout.splitlines()):
        line = line.strip()
        if line.startswith("http://") and "/auth#" in line:
            return line
    detail = (proc.stderr or proc.stdout or "").strip().splitlines()
    raise RuntimeError(detail[-1] if detail else f"raven web --print-url exited {proc.returncode}")


def stop_gateway(cli: Path) -> None:
    flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    try:
        subprocess.run(
            [str(cli), "web", "--stop"],
            cwd=str(scratch_root()),
            capture_output=True,
            timeout=60,
            creationflags=flags,
        )
    except Exception:  # noqa: BLE001 - stopping is best effort on the way out
        pass


_GEOM_LOCK = threading.Lock()


def load_window_state() -> dict:
    """The saved window geometry, or nothing on a first run (which means maximize)."""
    import json

    try:
        raw = json.loads(window_state_file().read_text(encoding="utf-8"))
        if isinstance(raw, dict):
            return raw
    except Exception:  # noqa: BLE001 - a missing or torn file just means default
        return {}
    return {}


def save_window_state(state: dict) -> None:
    import json

    with _GEOM_LOCK:
        try:
            window_state_file().write_text(json.dumps(state), encoding="utf-8")
        except Exception:  # noqa: BLE001 - geometry is a nicety, never a failure
            pass


_MUTEX: list[object] = []


def single_instance() -> bool:
    """False when another copy already holds the window, which is then shown."""
    kernel32 = ctypes.windll.kernel32
    handle = kernel32.CreateMutexW(None, False, "Local\\RavenDesktopWindow")
    already = kernel32.GetLastError() == 183
    if already:
        return False
    _MUTEX.append(handle)
    return True


def focus_existing() -> None:
    user32 = ctypes.windll.user32
    found: list[int] = []

    @ctypes.WINFUNCTYPE(ctypes.c_bool, ctypes.c_void_p, ctypes.c_void_p)
    def visit(hwnd, _param):
        length = user32.GetWindowTextLengthW(hwnd)
        if length:
            buf = ctypes.create_unicode_buffer(length + 1)
            user32.GetWindowTextW(hwnd, buf, length + 1)
            if buf.value.startswith(APP_NAME):
                found.append(hwnd)
                return False
        return True

    user32.EnumWindows(visit, None)
    for hwnd in found:
        user32.ShowWindow(hwnd, 9)
        user32.SetForegroundWindow(hwnd)


def icon_path() -> str | None:
    """The icon beside the script (bundled) or one level up (source tree)."""
    for candidate in (HERE / "raven.ico", Path(getattr(sys, "_MEIPASS", HERE)) / "raven.ico"):
        if candidate.is_file():
            return str(candidate)
    return None


def message(text: str) -> None:
    ctypes.windll.user32.MessageBoxW(None, text, APP_NAME, 0x10)


def run_window(url: str, stop_on_close) -> None:
    import webview

    saved = load_window_state()

    # A first launch opens maximized; after that the remembered geometry wins.
    # `maximized=True` keeps the OS default restored bounds for when the reader
    # un-maximizes, and `width`/`height` are the fallback a non-maximized
    # session restores into.
    window = webview.create_window(
        APP_NAME,
        url,
        width=int(saved.get("width") or 1440),
        height=int(saved.get("height") or 900),
        x=saved.get("x"),
        y=saved.get("y"),
        min_size=(960, 640),
        maximized=bool(saved.get("maximized", True)),
    )

    # The geometry a non-maximized session is in; kept so a maximize -> close
    # restores the window where it was, not at the maximized bounds.
    geom = {
        "maximized": bool(saved.get("maximized", True)),
        "x": saved.get("x"),
        "y": saved.get("y"),
        "width": saved.get("width"),
        "height": saved.get("height"),
    }

    def _read_geom():
        try:
            return {
                "x": window.x,
                "y": window.y,
                "width": window.width,
                "height": window.height,
            }
        except Exception:  # noqa: BLE001 - before shown there is nothing to read
            return None

    def _persist():
        out = {"maximized": geom["maximized"]}
        if not geom["maximized"]:
            out.update(geom)
        save_window_state(out)

    def _on_resized():
        if not geom["maximized"]:
            geom.update(_read_geom() or {})
            _persist()

    def _on_moved():
        geom["maximized"] = False
        geom.update(_read_geom() or {})
        _persist()

    def _on_maximized():
        geom["maximized"] = True
        _persist()

    def _on_restored():
        geom["maximized"] = False
        geom.update(_read_geom() or {})
        _persist()

    window.events.resized += _on_resized
    window.events.moved += _on_moved
    window.events.maximized += _on_maximized
    window.events.restored += _on_restored

    start_kwargs: dict[str, object] = {
        # The page stores theme and other look settings in localStorage; in
        # private mode (pywebview's default) that storage is discarded on every
        # launch. A persistent profile under the raven home keeps them.
        "private_mode": False,
        "storage_path": str(webview_profile_dir()),
    }
    icon = icon_path()
    if icon:
        start_kwargs["icon"] = icon

    webview.start(**start_kwargs)
    _persist()
    stop_on_close()


def main() -> int:
    if not single_instance():
        focus_existing()
        return 0

    cli = find_cli()
    if cli is None:
        message("raven CLI not found. Install Raven, or put its launcher on PATH.")
        return 1

    port = read_port()
    owned = not gateway_up(port)
    try:
        url = auth_url(cli)
    except Exception as exc:  # noqa: BLE001 - reported to the reader, not swallowed
        message(f"Raven could not be started.\n\n{exc}")
        return 1

    def on_close() -> None:
        if owned:
            stop_gateway(cli)

    try:
        run_window(url, on_close)
    except Exception as exc:  # noqa: BLE001 - the gateway would outlive a failed window
        if owned:
            stop_gateway(cli)
        message(f"Raven window could not be opened.\n\n{exc}")
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
