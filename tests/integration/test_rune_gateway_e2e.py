"""Real-gateway end-to-end check for the Rune page.

This drives the shipped desktop launch path (``raven web --print-url``) against
an isolated ``RAVEN_HOME`` and a built Rune web bundle. The one-time sign-in link
is exchanged for a session cookie, the served Rune assets are fetched over HTTP,
and a real authenticated ``/rpc`` WebSocket runs a read/write workflow without
an external model or provider credential.

Local run after building the bundle::

    cd desktop/rune && sh web.sh --dev --out target/web
    uv run --frozen --python 3.12 --extra browser --extra dev --dev pytest \\
        tests/integration/test_rune_gateway_e2e.py -m integration -q -n 0 --tb=short
"""

from __future__ import annotations

import asyncio
import json
import os
import shutil
import signal
import socket
import subprocess
import sys
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

import pytest

pytestmark = [
    pytest.mark.integration,
    pytest.mark.slow(reason="Starts the real Raven gateway and drives it over HTTP, WebSocket and a browser."),
]

REPO = Path(__file__).resolve().parents[2]
RUNE_DIST = REPO / "desktop" / "rune" / "target" / "web"
REQUIRED_PAGE_ASSETS = ("index.html", "app.js", "app_bg.wasm")
PRINT_URL_TIMEOUT_S = 300.0
STOP_TIMEOUT_S = 90.0
PROBE_THEME = "rune-gateway-e2e"
_CREDENTIAL_ENV_MARKERS = ("API_KEY", "APIKEY", "TOKEN", "SECRET", "PASSWORD")
_PROXY_ENV_NAMES = ("HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY", "http_proxy", "https_proxy", "all_proxy")


def _rune_dist() -> Path:
    override = os.environ.get("RAVEN_UI_DIST", "").strip()
    if override:
        dist = Path(override).expanduser().resolve()
        missing = [name for name in REQUIRED_PAGE_ASSETS if not (dist / name).is_file()]
        if missing:
            pytest.fail(f"RAVEN_UI_DIST={dist} is missing Rune bundle files: {', '.join(missing)}")
        return dist
    missing = [name for name in REQUIRED_PAGE_ASSETS if not (RUNE_DIST / name).is_file()]
    if missing:
        reason = (
            "the Rune web bundle is not built "
            "(run `cd desktop/rune && sh web.sh --dev --out target/web`); "
            f"missing: {', '.join(missing)}"
        )
        if os.environ.get("CI"):
            pytest.fail(reason)
        pytest.skip(reason)
    return RUNE_DIST


def _raven_bin() -> Path:
    binary = Path(sys.executable).with_name("raven.exe" if sys.platform == "win32" else "raven")
    if not binary.exists():
        reason = f"raven console script not installed at {binary}"
        if os.environ.get("CI"):
            pytest.fail(reason)
        pytest.skip(reason)
    return binary


def _free_port() -> int:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


def _isolated_env(home: Path, ui_dist: Path) -> dict[str, str]:
    env = dict(os.environ)
    for name in list(env):
        upper = name.upper()
        if upper.startswith("RAVEN_"):
            env.pop(name, None)
        elif any(marker in upper for marker in _CREDENTIAL_ENV_MARKERS):
            env.pop(name, None)
    for name in _PROXY_ENV_NAMES:
        env.pop(name, None)
    env.update(
        {
            "RAVEN_HOME": str(home),
            "RAVEN_UI_DIST": str(ui_dist.resolve()),
            "RAVEN_NO_UPDATE_CHECK": "1",
            "HOME": str(home),
            "USERPROFILE": str(home),
            "NO_PROXY": "127.0.0.1,localhost",
            "no_proxy": "127.0.0.1,localhost",
        }
    )
    return env


def _write_config(home: Path) -> None:
    home.mkdir(parents=True, exist_ok=True)
    (home / "config.json").write_text(
        json.dumps(
            {
                "permissions": {"mode": "full"},
                "skillForge": {"router": {"hub": {"enabled": False}}},
            }
        ),
        encoding="utf-8",
    )


@dataclass
class LiveGateway:
    binary: Path
    env: dict[str, str]
    cwd: Path
    home: Path
    workspace: Path
    dist: Path
    origin: str
    port: int
    nonce: str
    auth_url: str


def _redact_url(text: str) -> str:
    """Keep a launch URL readable without echoing its one-time nonce."""
    return text.split("#", 1)[0].strip()


def _stop_gateway(binary: Path, env: dict[str, str], cwd: Path, home: Path) -> None:
    try:
        subprocess.run(
            [str(binary), "web", "--stop"],
            cwd=cwd,
            env=env,
            capture_output=True,
            text=True,
            timeout=STOP_TIMEOUT_S,
            check=False,
        )
    except (OSError, subprocess.SubprocessError):
        pass
    signals = (signal.SIGTERM, getattr(signal, "SIGKILL", signal.SIGTERM))
    for state in ("web.json", "serve.json"):
        path = home / state
        try:
            pid = int(json.loads(path.read_text(encoding="utf-8")).get("pid", 0))
        except (OSError, ValueError, TypeError):
            continue
        if pid <= 0 or pid == os.getpid():
            continue
        for sig in signals:
            try:
                os.kill(pid, sig)
            except OSError:
                break
            deadline = time.monotonic() + 5.0
            while time.monotonic() < deadline:
                try:
                    os.kill(pid, 0)
                except OSError:
                    break
                time.sleep(0.05)
            else:
                continue
            break


def _launch_link(binary: Path, env: dict[str, str], cwd: Path, port: int) -> tuple[str, Any]:
    result = subprocess.run(
        [str(binary), "web", "--print-url", "--port", str(port)],
        cwd=cwd,
        env=env,
        capture_output=True,
        text=True,
        timeout=PRINT_URL_TIMEOUT_S,
        check=False,
    )
    if result.returncode != 0:
        pytest.fail(f"raven web --print-url exited {result.returncode}: {result.stderr[-2000:].strip()}")
    link = result.stdout.strip().splitlines()[-1] if result.stdout.strip() else ""
    parts = urlsplit(link)
    if (
        parts.scheme != "http"
        or parts.hostname != "127.0.0.1"
        or parts.path != "/auth"
        or parts.port is None
        or not parts.fragment
    ):
        pytest.fail(f"raven web --print-url returned an unexpected launch link: {_redact_url(link)!r}")
    return link, parts


@pytest.fixture(scope="module")
def live_gateway(tmp_path_factory: pytest.TempPathFactory) -> Any:
    dist = _rune_dist()
    binary = _raven_bin()
    root = tmp_path_factory.mktemp("rune-gateway-e2e")
    home = root / "home"
    workspace = root / "workspace"
    workspace.mkdir(parents=True)
    _write_config(home)
    env = _isolated_env(home, dist)
    port = _free_port()
    try:
        try:
            auth_url, parts = _launch_link(binary, env, workspace, port)
        except subprocess.TimeoutExpired:
            pytest.fail(f"raven web --print-url did not answer within {PRINT_URL_TIMEOUT_S:.0f}s")
        gateway = LiveGateway(
            binary=binary,
            env=env,
            cwd=workspace,
            home=home,
            workspace=workspace,
            dist=dist,
            origin=f"http://127.0.0.1:{parts.port}",
            port=parts.port,
            nonce=parts.fragment,
            auth_url=auth_url,
        )
        yield gateway
    finally:
        _stop_gateway(binary, env, workspace, home)


async def _rpc_call(ws: Any, request_id: int, method: str, params: dict[str, Any]) -> Any:
    import aiohttp

    await ws.send_json({"jsonrpc": "2.0", "id": request_id, "method": method, "params": params})
    while True:
        message = await asyncio.wait_for(ws.receive(), timeout=20.0)
        if message.type is aiohttp.WSMsgType.TEXT:
            frame = json.loads(message.data)
            if frame.get("id") == request_id:
                assert "error" not in frame, f"{method} returned an error: {frame.get('error')}"
                return frame.get("result")
        elif message.type in (aiohttp.WSMsgType.CLOSED, aiohttp.WSMsgType.CLOSE, aiohttp.WSMsgType.ERROR):
            pytest.fail(f"gateway socket closed while waiting for {method}: {message.type}")


async def test_real_gateway_serves_rune_page_and_read_write_over_rpc(live_gateway: LiveGateway) -> None:
    import aiohttp

    origin = live_gateway.origin
    timeout = aiohttp.ClientTimeout(total=30)
    async with aiohttp.ClientSession(timeout=timeout, trust_env=False) as session:
        async with session.get(f"{origin}/health") as response:
            assert response.status == 200
            health = await response.json()
        assert health["service"] == "raven-serve"
        assert health.get("boot_id")

        async with session.post(
            f"{origin}/auth/exchange",
            headers={"Origin": origin},
            json={"nonce": live_gateway.nonce},
        ) as response:
            assert response.status == 200
            set_cookie = response.headers.get("Set-Cookie", "")
        cookie = set_cookie.split(";", 1)[0]
        assert cookie.startswith(f"raven_session_{live_gateway.port}="), "gateway did not issue its port-scoped cookie"

        async with session.post(
            f"{origin}/auth/exchange",
            headers={"Origin": origin},
            json={"nonce": live_gateway.nonce},
        ) as replayed:
            assert replayed.status == 403, "a one-time sign-in nonce was accepted twice"

        headers = {"Cookie": cookie, "Origin": origin}
        async with session.get(f"{origin}/", headers=headers) as response:
            assert response.status == 200
            assert response.headers.get("Content-Type", "").startswith("text/html")
            page = await response.text()
        assert "generated by rune web-build.sh" in page
        assert "<title>Raven</title>" in page
        assert "app.js" in page and "app_bg.wasm" in page

        async with session.get(f"{origin}/app.js", headers=headers) as response:
            assert response.status == 200
            assert "javascript" in response.headers.get("Content-Type", "")
            app_js = await response.read()
        assert len(app_js) > 1000

        async with session.get(f"{origin}/app_bg.wasm", headers=headers) as response:
            assert response.status == 200
            assert response.headers.get("Content-Type", "").startswith("application/wasm")
            wasm = await response.read()
        assert wasm[:4] == b"\x00asm"
        assert len(wasm) > 100_000, "the served wasm is too small to be the Rune bundle"

        async with session.get(f"{origin}/manifest.webmanifest", headers=headers) as response:
            assert response.status == 200
            manifest = await response.json()
        assert manifest["name"] == "Raven"

        async with session.get(f"{origin}/sw.js", headers=headers) as response:
            assert response.status == 200
            assert "javascript" in response.headers.get("Content-Type", "")
            worker = await response.text()
        assert "raven-rune-" in worker

        async with session.ws_connect(
            f"ws://127.0.0.1:{live_gateway.port}/rpc",
            headers=headers,
        ) as ws:
            hello = await _rpc_call(
                ws,
                1,
                "system.hello",
                {"client_version": "0.1.0", "surface": "page"},
            )
            assert hello["server_version"]
            assert hello["session"]["default_channel"] == "tui"

            created = await _rpc_call(ws, 2, "session.create", {})
            assert created["session_id"].startswith("tui:")
            assert {"model", "skills", "tools"}.issubset(created["info"])

            listed = await _rpc_call(ws, 3, "session.list", {"channels": ["tui"]})
            assert isinstance(listed["sessions"], list)

            wrote = await _rpc_call(ws, 4, "config.set", {"key": "tui.theme", "value": PROBE_THEME})
            assert wrote["applied"] is True

            read_back = await _rpc_call(ws, 5, "config.get", {"keys": ["tui.theme"]})
            assert read_back["config"]["tui.theme"] == PROBE_THEME

    persisted = json.loads((live_gateway.home / "config.json").read_text(encoding="utf-8"))
    assert persisted["tui"]["theme"] == PROBE_THEME


def _chrome_executable() -> str | None:
    for name in ("google-chrome", "chromium", "chromium-browser", "chrome", "msedge"):
        found = shutil.which(name)
        if found:
            return found
    return None


def _browser_unavailable(reason: str) -> None:
    if os.environ.get("CI"):
        pytest.fail(f"Chromium unavailable under CI, which must load the Rune page: {reason}")
    pytest.skip(f"Chromium unavailable: {reason}")


def test_rune_wasm_page_loads_and_connects_in_a_real_browser(live_gateway: LiveGateway, monkeypatch) -> None:
    pytest.importorskip("playwright.sync_api")
    from playwright.sync_api import sync_playwright

    from tests._browser_cache import chromium_installed, chromium_launch_failure, point_at_login_cache

    executable = _chrome_executable()
    if executable is None:
        point_at_login_cache(monkeypatch)
        if not chromium_installed():
            _browser_unavailable("no chrome, chromium or msedge on PATH and no Playwright Chromium in the cache")
        failure = chromium_launch_failure()
        if failure is not None:
            _browser_unavailable(failure)

    sockets: list[Any] = []
    sent: list[str] = []
    received: list[str] = []
    page_errors: list[str] = []
    auth_url, _parts = _launch_link(
        live_gateway.binary,
        live_gateway.env,
        live_gateway.cwd,
        live_gateway.port,
    )

    with sync_playwright() as pw:
        try:
            if executable is not None:
                browser = pw.chromium.launch(
                    executable_path=executable,
                    headless=True,
                    args=["--no-sandbox", "--disable-gpu", "--enable-unsafe-swiftshader"],
                )
            else:
                browser = pw.chromium.launch(
                    headless=True,
                    args=["--no-sandbox", "--disable-gpu", "--enable-unsafe-swiftshader"],
                )
        except Exception as exc:
            _browser_unavailable(str(exc))
        try:
            page = browser.new_page(viewport={"width": 1280, "height": 800})
            page.on("pageerror", lambda error: page_errors.append(str(error)))

            def on_websocket(ws: Any) -> None:
                sockets.append(ws)
                ws.on("framesent", lambda payload: sent.append(str(payload)))
                ws.on("framereceived", lambda payload: received.append(str(payload)))

            page.on("websocket", on_websocket)
            page.goto(auth_url, wait_until="domcontentloaded", timeout=60_000)

            deadline = time.monotonic() + 60.0
            while time.monotonic() < deadline:
                if any("system.hello" in frame for frame in sent) and any(
                    "server_version" in frame for frame in received
                ):
                    break
                page.wait_for_timeout(250)

            assert page.url.startswith(live_gateway.origin), f"page did not stay on the gateway origin: {page.url}"
            assert sockets, f"Rune page never opened the /rpc WebSocket; page errors: {page_errors}"
            assert any("system.hello" in frame for frame in sent), "Rune page did not send system.hello"
            assert any("server_version" in frame for frame in received), (
                "Rune page did not receive the gateway hello response"
            )
            assert page.locator("canvas").count() > 0 or page.locator("body").inner_text().strip()
        finally:
            browser.close()
