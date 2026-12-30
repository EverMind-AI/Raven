"""The browser driver and its RPC surface, without launching Chromium.

Everything here is about the contract the front end and the agent depend on:
nothing starts a browser unless someone navigates, a missing optional extra is
reported rather than raised, and the input verbs reach the driver unchanged.
A real Chromium run belongs in tests/integration, not in the unit suite.
"""

from __future__ import annotations

import asyncio
import base64
import shlex
import sys
import time
from contextlib import asynccontextmanager
from types import SimpleNamespace
from typing import Any

import httpx
import pytest

from raven.browser import driver as driver_module
from raven.browser.driver import (
    Browser,
    BrowserUnavailableError,
    _Owner,
    _profile_dir,
    _profile_lock_path,
    get_browser,
)
from raven.rpc.methods import browser as rpc_browser
from raven.utils.portable_lock import file_lock


@pytest.fixture(autouse=True)
def fresh_singleton(monkeypatch: pytest.MonkeyPatch) -> None:
    """Each test gets its own Browser; the module holds one per process."""
    monkeypatch.setattr(driver_module, "_BROWSER", None)
    monkeypatch.setattr(
        rpc_browser,
        "_watch",
        {"send": None, "renewed": 0.0, "size": None, "quality": 70, "pending": None, "pump": None},
    )
    monkeypatch.setattr(rpc_browser, "_favicons", {})


def _expected_playwright_hint(command: str) -> str:
    """The hint the launch errors must close with, quoted independently of the driver."""
    if sys.platform == "win32":
        exe = f'"{sys.executable}"'
    else:
        exe = shlex.quote(sys.executable)
    return f"{exe} -m playwright {command}"


def test_get_browser_is_one_page_per_process() -> None:
    """The agent's tools and the panel have to reach the same page."""
    assert get_browser() is get_browser()


def test_probe_reports_a_missing_package_with_a_recovery_path(monkeypatch: pytest.MonkeyPatch) -> None:
    """A missing package is a sentence the user can act on, not an ImportError.

    No `playwright install` here: without the library that command cannot run.
    The honest fix is reinstalling (the installer's engines carry the library) or,
    from a source checkout, syncing the extras."""
    import builtins
    import sys

    real_import = builtins.__import__

    def no_playwright(name: str, *a: Any, **k: Any) -> Any:
        if name == "playwright":
            raise ImportError("nope")
        return real_import(name, *a, **k)

    monkeypatch.setattr(builtins, "__import__", no_playwright)

    ok, why = Browser.probe()

    assert ok is False
    installer = "install.ps1" if sys.platform == "win32" else "install.sh"
    assert installer in why
    assert "uv sync --all-extras" in why
    assert "playwright install chromium" not in why


async def test_state_does_not_start_a_browser() -> None:
    """The panel asks for state on every draw; that must stay free."""
    b = get_browser()

    state = await b.state()

    assert state["started"] is False
    assert b.started is False


async def test_frame_rpc_does_not_start_a_browser() -> None:
    """browser.frame is polled. A poll must never be what launches Chromium."""
    out = await rpc_browser.browser_frame({})

    assert out["ok"] is True
    assert out["started"] is False
    assert "jpeg" not in out


async def test_open_rpc_needs_a_url_or_an_action() -> None:
    out = await rpc_browser.browser_open({})

    assert out["ok"] is False
    assert "url or action" in out["error"]


async def test_input_rpc_refuses_when_no_page_is_open() -> None:
    """Forwarding a reader's click into nothing is an error, not a launch."""
    out = await rpc_browser.browser_input({"kind": "click", "x": 10, "y": 10})

    assert out["ok"] is False
    assert out["error"] == "no page is open"


async def test_input_rpc_rejects_an_unknown_kind(monkeypatch: pytest.MonkeyPatch) -> None:
    b = get_browser()
    monkeypatch.setattr(type(b), "started", property(lambda self: True))

    out = await rpc_browser.browser_input({"kind": "levitate"})

    assert out["ok"] is False
    assert "unknown input kind" in out["error"]


async def test_input_rpc_maps_each_verb_to_the_driver(monkeypatch: pytest.MonkeyPatch) -> None:
    """The panel's four gestures have to arrive as the driver's four calls."""
    b = get_browser()
    monkeypatch.setattr(type(b), "started", property(lambda self: True))
    seen: list[tuple[str, dict[str, Any]]] = []

    async def rec(name: str, **kw: Any) -> dict[str, Any]:
        seen.append((name, kw))
        return {"url": "u", "title": "t", "started": True}

    monkeypatch.setattr(b, "click", lambda **kw: rec("click", **kw))
    monkeypatch.setattr(b, "type_text", lambda text, **kw: rec("type", text=text, **kw))
    monkeypatch.setattr(b, "press", lambda key: rec("press", key=key))
    monkeypatch.setattr(b, "scroll", lambda dx, dy: rec("scroll", dx=dx, dy=dy))

    await rpc_browser.browser_input({"kind": "click", "x": 3, "y": 4})
    await rpc_browser.browser_input({"kind": "text", "text": "hi", "ref": "ref_1"})
    await rpc_browser.browser_input({"kind": "key", "key": "Enter"})
    await rpc_browser.browser_input({"kind": "scroll", "dx": 0, "dy": 120})

    assert [name for name, _ in seen] == ["click", "type", "press", "scroll"]
    assert seen[0][1]["x"] == 3
    assert seen[1][1] == {"text": "hi", "ref": "ref_1"}
    assert seen[2][1] == {"key": "Enter"}
    assert seen[3][1] == {"dx": 0, "dy": 120}


async def test_input_rpc_raw_verbs_are_fire_and_forget(monkeypatch: pytest.MonkeyPatch) -> None:
    """The live-view stream (drag, hover, IME text) maps to the raw driver
    calls and answers a bare ok -- a state readback per pointer move would be
    latency the screencast already made redundant."""
    b = get_browser()
    monkeypatch.setattr(type(b), "started", property(lambda self: True))
    seen: list[tuple[str, Any]] = []

    async def mouse(action: str, **kw: Any) -> None:
        seen.append((action, kw))

    async def key_event(key: str, action: str = "press") -> None:
        seen.append((action, key))

    async def insert_text(text: str) -> None:
        seen.append(("insert", text))

    monkeypatch.setattr(b, "mouse", mouse)
    monkeypatch.setattr(b, "key_event", key_event)
    monkeypatch.setattr(b, "insert_text", insert_text)

    outs = [
        await rpc_browser.browser_input({"kind": "down", "x": 5, "y": 6, "count": 2}),
        await rpc_browser.browser_input({"kind": "move", "x": 7, "y": 8}),
        await rpc_browser.browser_input({"kind": "up", "x": 7, "y": 8}),
        await rpc_browser.browser_input({"kind": "wheel", "dx": 0, "dy": 120}),
        await rpc_browser.browser_input({"kind": "keydown", "key": "Shift"}),
        await rpc_browser.browser_input({"kind": "text", "text": "你好"}),
    ]

    assert all(o == {"ok": True} for o in outs)
    assert [s[0] for s in seen] == ["down", "move", "up", "wheel", "down", "insert"]
    assert seen[0][1]["count"] == 2
    assert seen[4] == ("down", "Shift")
    assert seen[5] == ("insert", "你好")


async def test_typed_text_with_a_ref_still_fills_the_ref(monkeypatch: pytest.MonkeyPatch) -> None:
    """The agent-facing verb keeps its shape: text + ref fills that element."""
    b = get_browser()
    monkeypatch.setattr(type(b), "started", property(lambda self: True))
    seen: dict[str, Any] = {}

    async def type_text(text: str, **kw: Any) -> dict[str, Any]:
        seen.update({"text": text, **kw})
        return {"url": "u", "title": "t", "started": True}

    monkeypatch.setattr(b, "type_text", type_text)

    await rpc_browser.browser_input({"kind": "text", "text": "hi", "ref": "ref_2"})

    assert seen == {"text": "hi", "ref": "ref_2"}


def test_watch_is_registered_only_with_a_notification_sink() -> None:
    """The TUI pipe has no panel to stream to; only serve gets browser.watch."""
    from raven.rpc.dispatcher import Dispatcher

    bare = Dispatcher()
    rpc_browser.register_browser_methods(bare)
    wired = Dispatcher()

    async def sink(frame: dict[str, Any]) -> None: ...

    rpc_browser.register_browser_methods(wired, send_frame=sink)

    assert "browser.watch" not in bare._handlers
    assert "browser.watch" in wired._handlers


async def test_watch_never_starts_a_browser() -> None:
    """A panel coming up to watch nothing must not launch Chromium."""

    async def sink(frame: dict[str, Any]) -> None: ...

    out = await rpc_browser._browser_watch({"on": True, "width": 800, "height": 600}, sink)

    assert out["ok"] is True
    assert out["started"] is False
    assert get_browser().started is False


async def test_watch_renewal_with_the_same_size_does_not_restream(monkeypatch: pytest.MonkeyPatch) -> None:
    """The panel heartbeats its lease; a heartbeat must not restart the cast."""
    b = get_browser()
    monkeypatch.setattr(type(b), "started", property(lambda self: True))
    monkeypatch.setattr(type(b), "streaming", property(lambda self: True))
    monkeypatch.setattr(type(b), "viewport", property(lambda self: (800, 600)))
    calls: list[dict[str, Any]] = []

    async def start_stream(on_frame: Any, **kw: Any) -> None:
        calls.append(kw)

    monkeypatch.setattr(b, "start_stream", start_stream)

    async def sink(frame: dict[str, Any]) -> None: ...

    p = {"on": True, "width": 800, "height": 600, "quality": 55}
    first = await rpc_browser._browser_watch(p, sink)
    second = await rpc_browser._browser_watch(p, sink)
    resized = await rpc_browser._browser_watch({**p, "width": 900}, sink)

    assert first["watching"] and second["watching"] and resized["watching"]
    assert len(calls) == 2
    assert calls[1]["width"] == 900


def test_frame_packets_are_binary_with_a_json_header() -> None:
    """The wire shape the panel decodes: magic, header length, header, JPEG."""
    import base64
    import json
    import struct

    jpeg = b"\xff\xd8fakejpeg"
    pkt = rpc_browser._packet(base64.b64encode(jpeg).decode(), "https://x.test", 640, 480, True)

    assert pkt[:4] == rpc_browser.FRAME_MAGIC
    (hl,) = struct.unpack(">I", pkt[4:8])
    head = json.loads(pkt[8 : 8 + hl])
    assert head == {"url": "https://x.test", "vw": 640, "vh": 480, "loading": True}
    assert pkt[8 + hl :] == jpeg


async def test_the_pump_sends_the_newest_frame_and_drops_the_stale_one() -> None:
    """Frames that land while a send is on the wire replace the pending slot:
    the reader gets the page as it is now, never a backlog replay."""
    import asyncio

    sent: list[bytes] = []
    gate = asyncio.Event()

    async def slow_send(pkt: bytes) -> None:
        sent.append(pkt)
        await gate.wait()

    rpc_browser._watch["pending"] = b"frame-1"
    task = asyncio.ensure_future(rpc_browser._pump(slow_send))
    await asyncio.sleep(0)
    rpc_browser._watch["pending"] = b"frame-2"
    rpc_browser._watch["pending"] = b"frame-3"
    gate.set()
    await task

    assert sent == [b"frame-1", b"frame-3"]


async def test_mode_rpc_reports_headful_without_starting_a_browser() -> None:
    """Asking for the current mode (a no-op flip) must not launch Chromium."""
    out = await rpc_browser.browser_mode({"headful": False})

    assert out["ok"] is True
    assert out["headful"] is False
    assert get_browser().started is False


async def test_set_headful_relaunches_and_carries_the_url_over(monkeypatch: pytest.MonkeyPatch) -> None:
    b = get_browser()
    seen: list[str] = []

    async def close() -> None:
        seen.append("close")
        b._s = driver_module._State()

    async def goto(url: str) -> dict[str, Any]:
        seen.append(f"goto:{url}")
        return {"url": url, "title": "", "started": True, "headful": b._headful}

    monkeypatch.setattr(b, "close", close)
    monkeypatch.setattr(b, "goto", goto)
    b._s.page = object()
    monkeypatch.setattr(type(b), "url", property(lambda self: "https://x.test/a"))

    out = await b.set_headful(True)

    assert seen == ["close", "goto:https://x.test/a"]
    assert b._headful is True
    assert out["headful"] is True


async def test_close_is_safe_before_anything_started() -> None:
    """The panel's close button must not need a browser to have existed."""
    out = await rpc_browser.browser_close({})

    assert out == {"ok": True, "started": False}


async def test_driver_raises_unavailable_when_the_extra_is_missing(monkeypatch: pytest.MonkeyPatch) -> None:
    b = get_browser()
    monkeypatch.setattr(Browser, "probe", staticmethod(lambda: (False, "playwright is not installed")))

    with pytest.raises(BrowserUnavailableError):
        await b._ensure()


def test_quote_interpreter_quotes_for_the_platform_it_runs_on(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(sys, "platform", "win32")
    assert driver_module.quote_interpreter("C:\\tools\\python.exe") == '"C:\\tools\\python.exe"'
    assert driver_module.quote_interpreter("C:\\Program Files\\Python312\\python.exe") == (
        '"C:\\Program Files\\Python312\\python.exe"'
    )
    assert driver_module.quote_interpreter("C:\\Users\\A&B\\python.exe") == '"C:\\Users\\A&B\\python.exe"'

    monkeypatch.setattr(sys, "platform", "linux")
    assert driver_module.quote_interpreter("/opt/py thon/bin/python") == "'/opt/py thon/bin/python'"
    assert driver_module.quote_interpreter("/opt/python/bin/python") == "/opt/python/bin/python"


async def test_launch_reports_missing_chromium_with_the_interpreter_command(monkeypatch: pytest.MonkeyPatch) -> None:
    """The binary hint names sys.executable: that venv has playwright in both a
    uv tool install and a source checkout, while `uv sync` exists only in the
    latter."""
    import sys
    import types

    class _Starter:
        async def start(self) -> None:
            raise RuntimeError("Executable doesn't exist at /nowhere/chrome")

    fake_api = types.ModuleType("playwright.async_api")
    fake_api.async_playwright = _Starter
    fake_pkg = types.ModuleType("playwright")
    fake_pkg.async_api = fake_api
    monkeypatch.setitem(sys.modules, "playwright", fake_pkg)
    monkeypatch.setitem(sys.modules, "playwright.async_api", fake_api)

    b = get_browser()
    with pytest.raises(BrowserUnavailableError) as exc:
        await b._ensure()

    why = str(exc.value)
    assert "Chromium is not installed where this process looks for it" in why
    assert why.endswith(_expected_playwright_hint("install chromium")), "the fix closes the line"
    # The path Playwright searched, quoted back, and the knob that moves the
    # search: without them the message reads as "not installed" whichever of
    # the two it was, and a sandboxed HOME sends the reader to download a
    # browser they already have.
    assert "(/nowhere/chrome)" in why
    assert "PLAYWRIGHT_BROWSERS_PATH" in why
    assert "\n" not in why, "the panel shows this in one block, where a newline collapses to a space"


# Playwright's report when the browser process cannot load a library, trimmed
# from a real launch against a binary built to need one that is absent. Its
# logged command line carries the profile path, as every launch failure's does.
_LOADER_FAILURE = (
    "BrowserType.launch_persistent_context: Target page, context or browser has been closed\n"
    "Browser logs:\n\n"
    "<launching> /cache/chromium_headless_shell-1234/chrome-headless-shell-linux64/chrome-headless-shell "
    "--disable-field-trial-config --user-data-dir=/home/u/.raven/browser-profile --remote-debugging-pipe\n"
    "<launched> pid=4242\n"
    "[pid=4242][err] /cache/chromium_headless_shell-1234/chrome-headless-shell-linux64/chrome-headless-shell: "
    "error while loading shared libraries: libatk-1.0.so.0: cannot open shared object file: No such file or directory\n"
    "Call log:\n"
    "  - [pid=4242] <process did exit: exitCode=127, signal=null>\n"
)


def _boxed(*lines: str) -> str:
    """playwright-core 1.62's ``wrapInASCIIBox`` at padding 1: the frame its
    Linux dependency check puts around every report."""
    width = max(map(len, lines))
    rule = "\u2550" * (width + 2)
    rows = [f"\u2551 {line.ljust(width)} \u2551" for line in lines]
    return "\n".join(["\u2554" + rule + "\u2557", *rows, "\u255a" + rule + "\u255d"])


# Playwright's own Linux dependency check, in the shapes a real launch gives
# outside Docker. In playwright-core 1.62 only its linux-arm64 Chromium builds
# run it -- x64 builds unpack to a folder the check does not scan, so a missing
# library reaches the loader instead. When every missing library maps to an apt
# package it offers `install-deps`; when one does not, it lists the libraries
# and offers nothing.
_DEPENDENCY_REPORT = "BrowserType.launch_persistent_context: \n" + _boxed(
    "Host system is missing dependencies to run browsers.",
    "Please install them with the following command:",
    "",
    "    playwright install-deps",
    "",
    "Alternatively, use apt:",
    "    apt-get install libgtk-4-1",
    "",
    "<3 Playwright Team",
)


def _unmapped_report(*libraries: str) -> str:
    return "BrowserType.launch_persistent_context: \n" + _boxed(
        "Host system is missing dependencies to run browsers.",
        "Missing libraries:",
        *(f"    {library}" for library in libraries),
    )


# Its Windows check, as its source assembles the report: "dependencies!", and
# remedies of its own -- a Visual C++ runtime among them, which no install-deps
# line brings.
_WINDOWS_REPORT = (
    "BrowserType.launch_persistent_context: Host system is missing dependencies!\n\n"
    "Some of the Universal C Runtime files cannot be found on the system. You can fix\n"
    "that by installing Microsoft Visual C++ Redistributable for Visual Studio from:\n"
    "https://support.microsoft.com/en-us/help/2977003/the-latest-supported-visual-c-downloads\n\n"
    "Full list of missing libraries:\n"
    "    vcruntime140.dll\n"
)


def _playwright_whose_persistent_launch_fails(
    monkeypatch: pytest.MonkeyPatch, text: str, calls: list[str], profiles: list[str] | None = None
) -> None:
    """A playwright module whose persistent launch raises ``text``, and whose
    throwaway relaunch is recorded and then fails too. ``profiles``, when
    given, collects the directory each persistent launch was handed."""
    import sys
    import types

    class _Chromium:
        async def launch_persistent_context(self, user_data_dir: str, *args: Any, **kwargs: Any) -> Any:
            calls.append("persistent")
            if profiles is not None:
                profiles.append(user_data_dir)
            raise RuntimeError(text)

        async def launch(self, **kwargs: Any) -> Any:
            calls.append("throwaway")
            raise RuntimeError("the throwaway relaunch failed as well")

    class _Playwright:
        chromium = _Chromium()

        async def stop(self) -> None:
            pass

    class _Starter:
        async def start(self) -> _Playwright:
            return _Playwright()

    fake_api = types.ModuleType("playwright.async_api")
    fake_api.async_playwright = _Starter
    fake_pkg = types.ModuleType("playwright")
    fake_pkg.async_api = fake_api
    monkeypatch.setitem(sys.modules, "playwright", fake_pkg)
    monkeypatch.setitem(sys.modules, "playwright.async_api", fake_api)


def _playwright_with_working_launches(
    monkeypatch: pytest.MonkeyPatch,
    calls: list[str],
    *,
    fail_persistent: bool = False,
    persistent_error: Exception | None = None,
) -> None:
    import sys
    import types

    class _Context:
        def __init__(self) -> None:
            self.pages = [object()]
            self.closed = False

        def on(self, *_args: Any) -> None:
            pass

        async def route(self, *_args: Any) -> None:
            pass

        async def close(self) -> None:
            self.closed = True

    class _Browser:
        def __init__(self, context: _Context) -> None:
            self._context = context

        async def new_context(self, **_kwargs: Any) -> _Context:
            return self._context

        async def close(self) -> None:
            pass

    class _Chromium:
        async def launch_persistent_context(self, *_args: Any, **_kwargs: Any) -> _Context:
            calls.append("persistent")
            if fail_persistent:
                raise AssertionError("the held profile must not be launched")
            if persistent_error is not None:
                raise persistent_error
            return _Context()

        async def launch(self, **_kwargs: Any) -> _Browser:
            calls.append("throwaway")
            return _Browser(_Context())

    class _Playwright:
        chromium = _Chromium()

        async def stop(self) -> None:
            pass

    class _Starter:
        async def start(self) -> _Playwright:
            return _Playwright()

    fake_api = types.ModuleType("playwright.async_api")
    fake_api.async_playwright = _Starter
    fake_pkg = types.ModuleType("playwright")
    fake_pkg.async_api = fake_api
    monkeypatch.setitem(sys.modules, "playwright", fake_pkg)
    monkeypatch.setitem(sys.modules, "playwright.async_api", fake_api)


@pytest.mark.parametrize(
    ("report", "lacks"),
    [
        pytest.param(_LOADER_FAILURE, "the system library libatk-1.0.so.0 is missing", id="loader-refusal"),
        pytest.param(_DEPENDENCY_REPORT, "the host is missing system libraries it needs", id="dependency-check"),
        pytest.param(
            _unmapped_report("libgbm.so.1"),
            "the system library libgbm.so.1 is missing",
            id="dependency-check-unmapped-one",
        ),
        pytest.param(
            _unmapped_report("libatk-1.0.so.0", "libgbm.so.1"),
            "the system libraries libatk-1.0.so.0, libgbm.so.1 are missing",
            id="dependency-check-unmapped-two",
        ),
    ],
)
async def test_a_host_missing_a_library_is_told_so_and_given_install_deps(
    monkeypatch: pytest.MonkeyPatch, report: str, lacks: str
) -> None:
    """Installing Chromium again cannot fix a missing system library, so the
    reader is told what the host lacks and the command that supplies it. The
    dependency check's own text suggests `playwright install-deps`, which is
    why the not-installed reading used to claim it."""

    calls: list[str] = []
    _playwright_whose_persistent_launch_fails(monkeypatch, report, calls)

    with pytest.raises(BrowserUnavailableError) as exc:
        await get_browser()._ensure()

    why = str(exc.value)
    assert why.startswith(f"Chromium is installed but cannot start here: {lacks}.")
    assert why.endswith(_expected_playwright_hint("install-deps chromium"))
    assert "not installed" not in why
    assert "the user's step" in why, "a root install is the user's to make, not the model's"
    assert "\n" not in why, "the panel shows this in one block, where a newline collapses to a space"
    assert calls == ["persistent"], "no profile supplies a missing library, so nothing relaunches"


async def test_the_windows_dependency_report_keeps_its_own_remedies(monkeypatch: pytest.MonkeyPatch) -> None:
    """Windows names a runtime to install, not a package command, so its
    report reaches the reader whole rather than as the Linux advice."""
    calls: list[str] = []
    _playwright_whose_persistent_launch_fails(monkeypatch, _WINDOWS_REPORT, calls)

    with pytest.raises(BrowserUnavailableError) as exc:
        await get_browser()._ensure()

    why = str(exc.value)
    assert why.startswith("could not start Chromium: ")
    assert "Microsoft Visual C++ Redistributable" in why
    assert "vcruntime140.dll" in why
    assert "install-deps" not in why
    assert "Debian" not in why
    assert calls == ["persistent"]


@pytest.mark.parametrize(
    "failure",
    [
        "Failed to create a ProcessSingleton for your profile directory.",
        "Opening in existing browser session. This usually means that the profile is already in use by "
        "another instance of Chromium.",
        "The profile appears to be in use by another Chromium process (4242) on another computer (box).",
        "[err] SingletonLock: File exists",
        "Target page, context or browser has been closed\n[pid=4242] <process did exit: exitCode=0, signal=null>",
    ],
    ids=["singleton", "in-use", "in-use-elsewhere", "lock-file", "in-use-under-another-locale"],
)
async def test_a_failure_the_profile_may_be_behind_is_retried_once_on_a_throwaway_profile(
    monkeypatch: pytest.MonkeyPatch, failure: str
) -> None:
    """A profile another instance holds is what a throwaway profile gets past.
    The first four lines are Chromium's English words for that on Linux. Under
    another locale Chromium translates its line, Playwright's English rewrite
    of it does not fire, and the last line is all that is left: the second
    browser handed off to the first and exited cleanly. So a failure nobody
    recognises gets the relaunch too -- any failure but one no profile can
    fix."""
    calls: list[str] = []
    report = f"BrowserType.launch_persistent_context: {failure}\n--user-data-dir=/home/u/.raven/browser-profile"
    _playwright_whose_persistent_launch_fails(monkeypatch, report, calls)

    with pytest.raises(BrowserUnavailableError) as exc:
        await get_browser()._ensure()

    assert calls == ["persistent", "throwaway"]
    assert "the throwaway relaunch failed as well" in str(exc.value)


async def test_a_failure_with_no_message_is_retried_too(monkeypatch: pytest.MonkeyPatch) -> None:
    """A bare exception -- a timeout raised with no text -- says nothing about
    the profile either way, and the warning before the relaunch must not be
    what stops it."""
    calls: list[str] = []
    _playwright_whose_persistent_launch_fails(monkeypatch, "", calls)

    with pytest.raises(BrowserUnavailableError) as exc:
        await get_browser()._ensure()

    assert calls == ["persistent", "throwaway"]
    assert "the throwaway relaunch failed as well" in str(exc.value)


async def test_a_missing_browser_is_not_retried_on_a_throwaway_profile(monkeypatch: pytest.MonkeyPatch) -> None:
    """No profile puts a browser at the path Playwright resolved, so the
    reader hears about the path rather than about a relaunch that failed."""
    calls: list[str] = []
    _playwright_whose_persistent_launch_fails(
        monkeypatch, "BrowserType.launch_persistent_context: Executable doesn't exist at /nowhere/chrome", calls
    )

    with pytest.raises(BrowserUnavailableError) as exc:
        await get_browser()._ensure()

    assert calls == ["persistent"]
    assert "Chromium is not installed where this process looks for it (/nowhere/chrome)" in str(exc.value)


async def test_the_profile_is_the_one_under_the_home_in_effect_at_launch(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Any
) -> None:
    """The suite hands every test its own HOME after this module is imported,
    so a profile path fixed at import was the runner's own: each real-browser
    test wrote its cookies into the profile its runner browses with, and
    parallel workers opened that one directory at once."""
    import sys

    calls: list[str] = []
    profiles: list[str] = []
    _playwright_whose_persistent_launch_fails(monkeypatch, _LOADER_FAILURE, calls, profiles)
    home = tmp_path / "home"
    # Windows expands ~ through USERPROFILE, where HOME is not read at all.
    monkeypatch.setenv("USERPROFILE" if sys.platform == "win32" else "HOME", str(home))

    with pytest.raises(BrowserUnavailableError):
        await get_browser()._ensure()

    assert profiles == [str(home / ".raven" / "browser-profile")]


async def test_a_profile_held_by_another_process_launches_a_throwaway(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Any
) -> None:
    monkeypatch.setenv("HOME", str(tmp_path))
    profile = _profile_dir()
    profile.mkdir(parents=True)
    calls: list[str] = []
    _playwright_with_working_launches(monkeypatch, calls, fail_persistent=True)
    b = get_browser()
    b._wire = lambda _page: None  # type: ignore[method-assign]

    with file_lock(_profile_lock_path(profile), blocking=False):
        await b._ensure()

    assert calls == ["throwaway"]
    assert b._profile_lock is None


async def test_a_failed_profile_launch_releases_the_lock_for_the_next_process(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Any
) -> None:
    monkeypatch.setenv("HOME", str(tmp_path))
    profile = _profile_dir()
    profile.mkdir(parents=True)
    calls: list[str] = []
    _playwright_with_working_launches(monkeypatch, calls, persistent_error=RuntimeError("profile busy"))
    b = get_browser()
    b._wire = lambda _page: None  # type: ignore[method-assign]

    await b._ensure()

    assert calls == ["persistent", "throwaway"]
    assert b._profile_lock is None
    lease = Browser()._acquire_profile_lock(profile)
    assert lease is not None
    lease.close()


async def test_the_profile_lock_is_released_with_the_browser(monkeypatch: pytest.MonkeyPatch, tmp_path: Any) -> None:
    monkeypatch.setenv("HOME", str(tmp_path))
    profile = _profile_dir()
    profile.mkdir(parents=True)
    calls: list[str] = []
    _playwright_with_working_launches(monkeypatch, calls, fail_persistent=False)
    b = get_browser()
    b._wire = lambda _page: None  # type: ignore[method-assign]

    await b._ensure()

    assert calls == ["persistent"]
    assert b._profile_lock is not None
    other = Browser()
    assert other._acquire_profile_lock(profile) is None

    await b.close()

    lease = other._acquire_profile_lock(profile)
    assert lease is not None
    lease.close()


async def test_a_live_browser_keeps_the_lock_its_first_launch_took(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Any
) -> None:
    """A second ``_ensure`` must reuse the page, not move a live Raven to
    the throwaway profile by releasing and re-taking the lock."""
    monkeypatch.setenv("HOME", str(tmp_path))
    calls: list[str] = []
    _playwright_with_working_launches(monkeypatch, calls)
    b = get_browser()
    b._wire = lambda _page: None  # type: ignore[method-assign]

    await b._ensure()
    lease = b._profile_lock
    assert lease is not None

    await b._ensure()

    assert calls == ["persistent"], "a live browser is not launched again"
    assert b._profile_lock is lease


async def test_a_profile_that_cannot_be_made_launches_a_throwaway(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Any
) -> None:
    """Browsing must survive an uncreatable profile directory, as it did
    before the lock was taken: the shared cookie jar is what is lost."""
    home = tmp_path / "home"
    home.mkdir()
    (home / ".raven").write_text("not a directory", encoding="utf-8")
    monkeypatch.setenv("HOME", str(home))
    calls: list[str] = []
    _playwright_with_working_launches(monkeypatch, calls)
    b = get_browser()
    b._wire = lambda _page: None  # type: ignore[method-assign]

    await b._ensure()

    assert calls == ["throwaway"]
    assert b._profile_lock is None


async def test_a_lock_file_that_cannot_be_opened_launches_a_throwaway(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Any
) -> None:
    monkeypatch.setenv("HOME", str(tmp_path))
    profile = _profile_dir()
    profile.mkdir(parents=True)
    _profile_lock_path(profile).mkdir()
    calls: list[str] = []
    _playwright_with_working_launches(monkeypatch, calls)
    b = get_browser()
    b._wire = lambda _page: None  # type: ignore[method-assign]

    await b._ensure()

    assert calls == ["throwaway"]
    assert b._profile_lock is None


async def test_the_profile_lock_is_released_when_closing_the_stream_fails(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Any
) -> None:
    monkeypatch.setenv("HOME", str(tmp_path))
    calls: list[str] = []
    _playwright_with_working_launches(monkeypatch, calls)
    b = get_browser()
    b._wire = lambda _page: None  # type: ignore[method-assign]
    await b._ensure()
    assert b._profile_lock is not None

    async def failing_stop_stream() -> None:
        raise RuntimeError("stream close failed")

    monkeypatch.setattr(b, "stop_stream", failing_stop_stream)
    with pytest.raises(RuntimeError):
        await b.close()

    assert b._profile_lock is None
    lease = Browser()._acquire_profile_lock(_profile_dir())
    assert lease is not None
    lease.close()


def test_the_profile_lock_sits_beside_the_profile(monkeypatch: pytest.MonkeyPatch, tmp_path: Any) -> None:
    """The location is what lets an older Raven and this one agree on the
    profile, so it is pinned here rather than derived through the helper."""
    monkeypatch.setenv("HOME", str(tmp_path))

    assert _profile_dir() == tmp_path / ".raven" / "browser-profile"
    assert _profile_lock_path(_profile_dir()) == tmp_path / ".raven" / "browser-profile.lock"


# ── tabs ────────────────────────────────────────────────────────────────


class _FakePage:
    def __init__(self, url: str = "about:blank", title: str = "") -> None:
        self.url = url
        self._title = title
        self._closed = False
        self._raven_loading = False

    def is_closed(self) -> bool:
        return self._closed

    async def title(self) -> str:
        return self._title

    async def close(self) -> None:
        self._closed = True

    async def bring_to_front(self) -> None:
        pass


class _FakeContext:
    def __init__(self, pages: list[Any]) -> None:
        self.pages = pages

    async def new_page(self) -> _FakePage:
        page = _FakePage("about:blank", f"tab{len(self.pages)}")
        self.pages.append(page)
        return page


class _OpeningContext(_FakeContext):
    """A context whose next new_page returns the page the test already made."""

    def __init__(self, pages: list[Any], opened: Any) -> None:
        super().__init__(pages)
        self._opened = opened

    async def new_page(self) -> Any:
        self.pages.append(self._opened)
        return self._opened


def _with_pages(b: Browser, pages: list[_FakePage], active: int = 0) -> None:
    b._s.context = _FakeContext(pages)
    b._s.page = pages[active]


async def test_tabs_lists_every_open_page_with_the_active_flag() -> None:
    b = get_browser()
    p1, p2 = _FakePage("https://a.test", "A"), _FakePage("https://b.test", "B")
    p2._raven_loading = True
    _with_pages(b, [p1, p2], active=1)

    tabs = await b.tabs()

    assert [(t["url"], t["active"], t["loading"]) for t in tabs] == [
        ("https://a.test", False, False),
        ("https://b.test", True, True),
    ]


async def test_a_tab_keeps_its_id_when_its_index_moves() -> None:
    """The id names the page, the index names a slot.

    A client reading only the strip cannot tell "the active tab was closed and
    a same-url neighbour took its slot" from "a background tab was closed":
    the active row's index and url are the same in both. The id is what
    separates them.
    """
    b = get_browser()
    p1, p2 = _FakePage("https://same.test", "A"), _FakePage("https://same.test", "A")
    _with_pages(b, [p1, p2], active=0)

    first = await b.tabs()
    second = await b.tabs()
    assert [t["id"] for t in first] == [t["id"] for t in second], "a listing must not renumber the strip"
    assert first[0]["id"] != first[1]["id"], "two tabs of one url are still two tabs"

    _with_pages(b, [p2], active=0)
    after = await b.tabs()

    assert after[0]["id"] == first[1]["id"], "the surviving page keeps the id it was listed with"
    assert after[0]["index"] == 0


async def test_tab_activate_switches_the_shared_page_and_restreams(monkeypatch: pytest.MonkeyPatch) -> None:
    b = get_browser()
    p1, p2 = _FakePage("https://a.test"), _FakePage("https://b.test")
    _with_pages(b, [p1, p2], active=0)
    streams: list[str] = []

    async def restream() -> None:
        streams.append("restream")

    monkeypatch.setattr(b, "_restream", restream)
    monkeypatch.setattr(b, "_state", lambda error=None, page=None: _fake_state(b))

    await b.tab_activate(1)

    assert b._s.page is p2
    assert streams == ["restream"]


async def test_tab_close_of_the_active_tab_moves_to_a_neighbour(monkeypatch: pytest.MonkeyPatch) -> None:
    b = get_browser()
    p1, p2 = _FakePage("https://a.test"), _FakePage("https://b.test")
    _with_pages(b, [p1, p2], active=1)

    async def restream() -> None:
        pass

    monkeypatch.setattr(b, "_restream", restream)
    monkeypatch.setattr(b, "_state", lambda error=None, page=None: _fake_state(b))

    await b.tab_close(1)

    assert p2._closed is True
    assert b._s.page is p1


async def test_tab_close_of_the_last_tab_closes_the_browser(monkeypatch: pytest.MonkeyPatch) -> None:
    b = get_browser()
    p1 = _FakePage("https://a.test")
    _with_pages(b, [p1], active=0)
    closed: list[bool] = []

    async def full_close() -> None:
        closed.append(True)
        b._s.context = None
        b._s.page = None

    monkeypatch.setattr(b, "close", full_close)

    out = await b.tab_close(0)

    assert closed == [True]
    assert out["started"] is False


async def _fake_state(b: Browser) -> dict[str, Any]:
    return {"url": b._s.page.url if b._s.page else "", "title": "", "started": True, "headful": False}


async def test_tabs_rpc_lists_without_starting_a_browser() -> None:
    out = await rpc_browser.browser_tabs({"action": "list"})

    assert out["ok"] is True
    assert out["tabs"] == []
    assert out["started"] is False


def _favicon_tabs(monkeypatch: pytest.MonkeyPatch, urls: list[str]) -> None:
    async def tabs() -> list[dict[str, Any]]:
        return [{"index": i, "url": url, "title": "", "active": i == 0} for i, url in enumerate(urls)]

    monkeypatch.setattr(get_browser(), "tabs", tabs)


@pytest.fixture
def icon_requests(monkeypatch: pytest.MonkeyPatch) -> list[httpx.Request]:
    from io import BytesIO

    from PIL import Image

    buf = BytesIO()
    Image.new("RGBA", (32, 32), "red").save(buf, format="ICO")
    requests: list[httpx.Request] = []

    async def serve(self: Any, request: httpx.Request) -> httpx.Response:
        requests.append(request)
        match request.url.port:
            case 8001:
                return httpx.Response(302, headers={"Location": "https://1.1.1.1/other"})
            case 8002:
                raise httpx.ReadTimeout("slow")
            case 8003:
                return httpx.Response(200, stream=httpx.ByteStream(b"bad image"))
            case 8004:
                return httpx.Response(404)
            case _:
                return httpx.Response(200, stream=httpx.ByteStream(buf.getvalue()))

    monkeypatch.setattr(httpx.AsyncHTTPTransport, "handle_async_request", serve)
    return requests


async def test_favicon_converts_and_caches_only_while_open(
    monkeypatch: pytest.MonkeyPatch, icon_requests: list[httpx.Request]
) -> None:
    _favicon_tabs(monkeypatch, ["https://8.8.8.8:443/page"])
    params = {"url": "https://8.8.8.8/ignored?query"}
    first = await rpc_browser.browser_favicon(params)
    assert first["found"]
    assert base64.b64decode(first["png"]).startswith(b"\x89PNG")
    assert await rpc_browser.browser_favicon(params) == first
    _favicon_tabs(monkeypatch, ["http://8.8.8.8/", "https://8.8.8.8:8000/"])
    assert not (await rpc_browser.browser_favicon(params))["ok"]
    assert [str(req.url) for req in icon_requests] == ["https://8.8.8.8/favicon.ico"]


@pytest.mark.parametrize("port", [8001, 8002, 8003, 8004, 8005])
async def test_favicon_caches_redirect_timeout_invalid_missing_or_oversize(
    monkeypatch: pytest.MonkeyPatch, icon_requests: list[httpx.Request], port: int
) -> None:
    url = f"https://8.8.8.8:{port}/"
    _favicon_tabs(monkeypatch, [url])
    if port == 8005:
        monkeypatch.setattr(rpc_browser, "FAVICON_MAX_BYTES", 10)
    for _ in range(2):
        out = await rpc_browser.browser_favicon({"url": url})
        assert out["ok"] and not out["found"] and out["png"] is None
    assert len(icon_requests) == 1


@pytest.mark.parametrize(
    "url",
    [
        "file:///a",
        "about:blank",
        "https://user@8.8.8.8/",
        "http://127.0.0.1/",
        "http://169.254.169.254/",
        "http://10.0.0.2/",
        "http://[::1]/",
    ],
)
async def test_favicon_refuses_unsafe_targets_before_connecting(
    monkeypatch: pytest.MonkeyPatch, icon_requests: list[httpx.Request], url: str
) -> None:
    _favicon_tabs(monkeypatch, [url])
    out = await rpc_browser.browser_favicon({"url": url})
    assert not out.get("png")
    assert icon_requests == []


# ── the verbs, on a fake page ──────────────────────────────────────────
#
# The real-Chromium suite (tests/integration/test_browser_tools_real_web.py)
# is the acceptance for these; it needs a browser and a desktop, so what the
# unit suite pins here is the branching around each verb: which page a call
# lands on, what an owner inherits, and what a failure reports.


class _FakeLocator:
    def __init__(self, page: "_ActingPage", ref: str) -> None:
        self._page = page
        self._ref = ref

    async def evaluate(self, js: str, **kw: Any) -> Any:
        return self._page.opens_tab

    async def click(self, **kw: Any) -> None:
        if self._page.raises:
            raise RuntimeError(self._page.raises)
        self._page.acts.append(("click", self._ref))

    async def fill(self, text: str, **kw: Any) -> None:
        self._page.acts.append(("fill", self._ref, text))


class _FakeMouse:
    def __init__(self, page: "_ActingPage") -> None:
        self._page = page

    async def click(self, x: float, y: float, **kw: Any) -> None:
        self._page.acts.append(("mouse_click", x, y))

    async def wheel(self, dx: float, dy: float) -> None:
        self._page.acts.append(("wheel", dx, dy))

    async def move(self, x: float, y: float) -> None:
        self._page.acts.append(("move", x, y))

    async def down(self, **kw: Any) -> None:
        self._page.acts.append(("down",))

    async def up(self, **kw: Any) -> None:
        self._page.acts.append(("up",))


class _FakeKeyboard:
    def __init__(self, page: "_ActingPage") -> None:
        self._page = page

    async def type(self, text: str) -> None:
        self._page.acts.append(("type", text))

    async def press(self, key: str) -> None:
        self._page.acts.append(("press", key))

    async def down(self, key: str) -> None:
        self._page.acts.append(("keydown", key))

    async def up(self, key: str) -> None:
        self._page.acts.append(("keyup", key))

    async def insert_text(self, text: str) -> None:
        self._page.acts.append(("insert", text))


class _ActingPage(_FakePage):
    """A page the acting verbs can be driven against."""

    def __init__(self, url: str = "https://a.test", title: str = "A") -> None:
        super().__init__(url, title)
        self.acts: list[tuple[Any, ...]] = []
        self.raises: str = ""
        self.opens_tab = False
        self.handlers: dict[str, list[Any]] = {}
        self.mouse = _FakeMouse(self)
        self.keyboard = _FakeKeyboard(self)

    def set_default_timeout(self, ms: int) -> None:
        pass

    def on(self, event: str, handler: Any) -> None:
        self.handlers.setdefault(event, []).append(handler)

    def locator(self, selector: str) -> _FakeLocator:
        return _FakeLocator(self, selector)

    async def goto(self, url: str, **kw: Any) -> None:
        if self.raises:
            raise RuntimeError(self.raises)
        self.url = url
        self.acts.append(("goto", url))

    async def go_back(self, **kw: Any) -> None:
        self.acts.append(("back",))

    async def go_forward(self, **kw: Any) -> None:
        self.acts.append(("forward",))

    async def reload(self, **kw: Any) -> None:
        if self.raises:
            raise RuntimeError(self.raises)
        self.acts.append(("reload",))

    async def wait_for_load_state(self, state: str, **kw: Any) -> None:
        self.acts.append(("settled", state))

    async def evaluate(self, js: str, *args: Any) -> Any:
        if self.raises:
            raise RuntimeError(self.raises)
        return {"url": self.url, "title": self._title, "text": "body text", "refs": []}

    async def screenshot(self, **kw: Any) -> bytes:
        self.acts.append(("shot", kw.get("full_page")))
        return b"\xff\xd8jpeg"


def _driving(b: Browser, pages: list[_FakePage], active: int = 0) -> None:
    """A driver whose pages are fakes and whose stream and history are inert."""
    _with_pages(b, pages, active=active)

    async def ensure() -> Any:
        return b._s.page

    async def restream() -> None:
        pass

    async def reach(page: Any = None) -> tuple[bool, bool]:
        return True, False

    async def settle() -> None:
        pass

    b._ensure = ensure  # type: ignore[method-assign]
    b._restream = restream  # type: ignore[method-assign]
    b._history_reach = reach  # type: ignore[method-assign]
    b._settle = settle  # type: ignore[method-assign]


async def test_goto_reports_the_page_it_landed_on_and_an_error_as_an_error() -> None:
    b = get_browser()
    page = _ActingPage()
    _driving(b, [page])

    out = await b.goto("https://ok.test/", owner="run:a")
    assert out["url"] == "https://ok.test/" and "error" not in out
    assert out["can_back"] is True and out["can_forward"] is False

    page.raises = "net::ERR_NAME_NOT_RESOLVED"
    bad = await b.goto("https://nope.test/", owner="run:a")
    assert bad["error"] == "net::ERR_NAME_NOT_RESOLVED"


async def test_a_refused_target_never_starts_a_browser() -> None:
    b = get_browser()
    page = _ActingPage()
    _driving(b, [page])

    out = await b.goto("file:///etc/passwd", owner="run:a")

    assert "error" in out
    assert page.acts == [], "the refusal must come before the page is touched"


class _PoliceRoute:
    def __init__(self, url: str, page: Any) -> None:
        self.request = SimpleNamespace(
            url=url,
            is_navigation_request=lambda: True,
            frame=SimpleNamespace(page=page),
        )
        self.continued = False
        self.aborted: str | None = None

    async def continue_(self) -> None:
        self.continued = True

    async def abort(self, reason: str) -> None:
        self.aborted = reason


async def test_a_refusal_is_reported_on_the_page_it_happened_to() -> None:
    """Acting is per page now, so the refusal has to be too: a state read for
    page B that carries page A's refused navigation describes a click B never
    made, and B's own click is what the reader is looking at."""
    b = get_browser()
    page_a, page_b = _ActingPage("https://a.test", "A"), _ActingPage("https://b.test", "B")
    _driving(b, [page_a, page_b], active=1)
    route = _PoliceRoute("http://169.254.169.254/latest/meta-data/", page_a)

    await b._police(route)

    assert route.aborted == "blockedbyclient"
    assert "error" not in await b._state(page=page_b), "page B must not inherit page A's refusal"
    assert "error" not in await b.state(), "the panel's active tab is page B"
    first = await b._state(page=page_a)
    assert "link-local" in first["error"]
    assert "error" not in await b._state(page=page_a), "a refusal describes one navigation, not a condition"


async def test_a_caller_that_waits_too_long_is_told_the_page_is_busy(monkeypatch: pytest.MonkeyPatch) -> None:
    """The queue and the work are told apart.

    One page's lock serialises its own navigation and actions, so a caller
    that waits is queued rather than slow -- and the tool's ceiling counts the
    wait together with the work. A queued caller used to be cancelled with
    nothing said while the holder carried on; now the wait ends in a sentence
    that names what it was waiting for.
    """
    from raven.browser.driver import BrowserBusyError

    b = get_browser()
    page = _ActingPage()
    _driving(b, [page])
    monkeypatch.setattr(driver_module, "LOCK_WAIT_TIMEOUT_S", 0.05)
    lock = driver_module._act_lock(page)

    await lock.acquire()
    try:
        with pytest.raises(BrowserBusyError) as caught:
            await asyncio.wait_for(b.goto("https://busy.test/", owner="run:a"), timeout=1.0)
    finally:
        lock.release()

    assert type(caught.value) is BrowserBusyError
    assert str(caught.value) == "the browser page is busy: waited 0.05s for the page lock"


async def test_a_wait_that_gave_up_leaves_the_page_lock_free(monkeypatch: pytest.MonkeyPatch) -> None:
    """A caller that walked away from the queue must not take the lock with it.

    The wait is bounded, so a caller can now leave the queue while the lock is
    held. If the abandoned wait kept the lock, every later call would queue
    behind a caller that was never going to come.
    """
    from raven.browser.driver import BrowserBusyError

    b = get_browser()
    page = _ActingPage()
    _driving(b, [page])
    monkeypatch.setattr(driver_module, "LOCK_WAIT_TIMEOUT_S", 0.05)
    lock = driver_module._act_lock(page)

    await lock.acquire()
    try:
        with pytest.raises(BrowserBusyError):
            await asyncio.wait_for(b.goto("https://busy.test/", owner="run:a"), timeout=1.0)
    finally:
        lock.release()

    out = await b.goto("https://ok.test/", owner="run:a")

    assert "error" not in out
    assert page.acts == [("goto", "https://ok.test/")]


async def test_a_timed_out_waiter_does_not_block_the_next_caller(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(driver_module, "LOCK_WAIT_TIMEOUT_S", 0.05)
    lock = asyncio.Lock()
    acquired = asyncio.Event()
    release = asyncio.Event()

    async def holder() -> None:
        async with driver_module._locked(lock):
            acquired.set()
            await release.wait()

    async def waiter() -> None:
        async with driver_module._locked(lock):
            pass

    task = asyncio.create_task(holder())
    try:
        await asyncio.wait_for(acquired.wait(), timeout=1.0)
        with pytest.raises(driver_module.BrowserBusyError):
            await asyncio.wait_for(waiter(), timeout=1.0)
    finally:
        release.set()
        await asyncio.wait_for(task, timeout=1.0)
    await asyncio.wait_for(waiter(), timeout=1.0)
    assert not lock.locked()


async def test_the_wait_for_the_page_lock_is_written_down(monkeypatch: pytest.MonkeyPatch) -> None:
    """A queue nobody can see is a queue nobody can explain.

    The wait and the work it delayed are the two halves of a slow call, so
    both go to the log: the wait says the page was held by somebody else, the
    hold says how long the holder kept it.
    """
    from loguru import logger

    lines: list[str] = []
    sink = logger.add(lambda message: lines.append(message.record["message"]), level="INFO")
    try:
        b = get_browser()
        page = _ActingPage()
        _driving(b, [page])
        monkeypatch.setattr(driver_module, "LOCK_WAIT_LOG_S", 0.0)

        await b.goto("https://ok.test/", owner="run:a")
    finally:
        logger.remove(sink)

    assert any(
        line.startswith("browser: waited ")
        and "s for the page lock and held it for " in line
        and line.endswith("(tab 0)")
        for line in lines
    ), lines


class _ScriptedClock:
    """A monotonic clock the test advances by hand, one call at a time."""

    def __init__(self, *values: float) -> None:
        self._values = list(values)

    def monotonic(self) -> float:
        return self._values.pop(0)


async def test_the_completed_wait_logs_the_two_durations_from_one_clock(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The wait and the hold are one clock's two readings, not wall time.

    Pinning both numbers here keeps the log honest about which side was slow;
    a test that sleeps cannot tell a formatting change from a scheduling
    delay.
    """
    from loguru import logger

    lines: list[str] = []
    sink = logger.add(lambda message: lines.append(message.record["message"]), level="INFO")
    try:
        clock = _ScriptedClock(100.0, 100.4, 102.9)
        monkeypatch.setattr(driver_module, "time", SimpleNamespace(monotonic=clock.monotonic))
        monkeypatch.setattr(driver_module, "LOCK_WAIT_LOG_S", 0.0)
        async with driver_module._locked(asyncio.Lock(), tab=3):
            pass
    finally:
        logger.remove(sink)

    assert "browser: waited 0.4s for the page lock and held it for 2.5s (tab 3)" in lines, lines


async def test_the_abandoned_wait_logs_its_duration_from_the_same_clock(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A timed-out queue is a failure, so its wait is always worth a line.

    The elapsed value comes from the clock the bound was measured with; the
    exception keeps the configured bound in its sentence, not the elapsed one.
    """
    from loguru import logger

    lines: list[str] = []
    sink = logger.add(lambda message: lines.append(message.record["message"]), level="INFO")
    lock = asyncio.Lock()
    await lock.acquire()
    try:
        clock = _ScriptedClock(200.0, 200.3)
        monkeypatch.setattr(driver_module, "time", SimpleNamespace(monotonic=clock.monotonic))
        monkeypatch.setattr(driver_module, "LOCK_WAIT_TIMEOUT_S", 0.01)

        async def wait() -> None:
            async with driver_module._locked(lock, tab=2):
                pass

        with pytest.raises(driver_module.BrowserBusyError) as caught:
            await asyncio.wait_for(wait(), timeout=1.0)
    finally:
        lock.release()
        logger.remove(sink)

    assert "browser: waited 0.3s for the page lock and gave up (tab 2)" in lines, lines
    assert str(caught.value) == "the browser page is busy: waited 0.01s for the page lock"


async def test_a_caller_that_waits_for_the_page_lock_then_completes() -> None:
    """A real wait is only a delay; the bound is not a refusal of every wait.

    Once the holder lets go, the queued call owns the page and runs to the
    end. A caller turned away after a successful wait would make the queue
    unusable for exactly the callers it is supposed to serve.
    """
    b = get_browser()
    page = _ActingPage()
    _driving(b, [page])
    waited = asyncio.Event()

    class _ObservedLock(asyncio.Lock):
        async def acquire(self) -> bool:
            if self.locked():
                waited.set()
            return await super().acquire()

    lock = _ObservedLock()
    page._raven_act_lock = lock
    await lock.acquire()
    call = asyncio.create_task(b.goto("https://after-wait.test/", owner="run:a"))
    try:
        await asyncio.wait_for(waited.wait(), timeout=1.0)
    finally:
        lock.release()

    out = await asyncio.wait_for(call, timeout=1.0)

    assert waited.is_set(), "the call must have queued behind the held lock"
    assert "error" not in out
    assert page.acts == [("goto", "https://after-wait.test/")]


async def test_the_abandoned_wait_is_written_down(monkeypatch: pytest.MonkeyPatch) -> None:
    """A caller that walked away from the queue is queue evidence too.

    The completed wait is logged beside the hold it delayed; the wait that
    never became a turn must not vanish, or a saturated page leaves no record
    of the callers it refused.
    """
    from loguru import logger

    lines: list[str] = []
    sink = logger.add(lambda message: lines.append(message.record["message"]), level="INFO")
    try:
        b = get_browser()
        page = _ActingPage()
        _driving(b, [page])
        monkeypatch.setattr(driver_module, "LOCK_WAIT_TIMEOUT_S", 0.05)
        lock = driver_module._act_lock(page)
        await lock.acquire()
        try:
            with pytest.raises(driver_module.BrowserBusyError):
                await asyncio.wait_for(b.goto("https://busy.test/", owner="run:a"), timeout=1.0)
        finally:
            lock.release()
    finally:
        logger.remove(sink)

    assert any(
        line.startswith("browser: waited ") and "for the page lock and gave up" in line and line.endswith("(tab 0)")
        for line in lines
    ), lines


async def test_a_busy_popup_after_an_act_is_told_apart_from_a_busy_queue(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The second lock is taken after the action, so the error says so.

    A first acquisition can fail with nothing run; a popup settle cannot.
    The distinct type is what lets the tool stop a retry that would repeat
    the click, key or submit.
    """
    b = get_browser()
    page = _ActingPage()
    _driving(b, [page])
    monkeypatch.setattr(driver_module, "LOCK_WAIT_TIMEOUT_S", 0.05)
    lock = driver_module._act_lock(page)

    await lock.acquire()
    try:
        with pytest.raises(driver_module.BrowserBusyAfterActError) as caught:
            await asyncio.wait_for(b._landed_state(page), timeout=1.0)
    finally:
        lock.release()

    assert isinstance(caught.value, driver_module.BrowserBusyError)
    assert str(caught.value) == "the browser page is busy: waited 0.05s for the page lock"


async def test_a_new_tab_created_before_a_busy_navigation_is_named_as_such(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """``tab_new`` creates the tab before the navigation takes its lock.

    A first acquisition that times out therefore leaves an open tab.
    Reporting it as "before the action" would invite a retry of the tab call,
    which opens a second tab; the error has to name both phases instead.
    """
    b = get_browser()
    page = _ActingPage()
    created = _ActingPage("about:blank", "new")
    lock = driver_module._act_lock(created)
    calls: list[str] = []

    class _CreatingContext(_FakeContext):
        async def new_page(self) -> _ActingPage:
            calls.append("new")
            await lock.acquire()
            self.pages.append(created)
            return created

    _driving(b, [page])
    b._s.context = _CreatingContext([page])
    monkeypatch.setattr(driver_module, "LOCK_WAIT_TIMEOUT_S", 0.05)
    try:
        with pytest.raises(driver_module.BrowserBusyTabCreatedError) as caught:
            await asyncio.wait_for(b.tab_new("https://busy.test/", owner="run:a"), timeout=1.0)
    finally:
        lock.release()

    assert calls == ["new"]
    assert b._s.context.pages == [page, created]
    assert created.acts == []
    assert created.url == "about:blank"
    assert b._s.owners["run:a"].page is created
    assert isinstance(caught.value, driver_module.BrowserBusyError)
    assert "new tab was created" in str(caught.value)
    assert "navigation requested by this call has not started" in str(caught.value)


async def test_a_new_tab_is_navigated_after_the_panel_moves_to_another(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The navigation follows the page this call created, not the new front tab.

    ``tab_new`` focuses the new tab, and focusing yields. A panel switch that
    lands in that gap must not move the navigation that follows to the page
    the reader is now looking at.
    """
    b = get_browser()
    first = _ActingPage("https://a.test", "A")
    created = _ActingPage("about:blank", "new")
    _driving(b, [first])
    b._s.context = _OpeningContext([first], created)
    focus = b._focus

    async def focus_then_switch(page: Any) -> None:
        await focus(page)
        b._s.page = first

    monkeypatch.setattr(b, "_focus", focus_then_switch)

    out = await b.tab_new("https://new.test/", owner=None)

    assert created.acts == [("goto", "https://new.test/")]
    assert first.acts == []
    assert b._s.page is first, "the concurrent switch is not undone"
    assert out["url"] == "https://new.test/"


async def test_a_new_tab_is_navigated_after_its_owner_is_rebound(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A rebind in the focus gap must not redirect the navigation that follows.

    The created page stays this call's target even when another call has
    already moved the owner's binding; the binding is left where that call
    put it, not silently taken back.
    """
    b = get_browser()
    first = _ActingPage("https://a.test", "A")
    created = _ActingPage("about:blank", "new")
    _driving(b, [first])
    b._s.context = _OpeningContext([first], created)
    focus = b._focus

    async def focus_then_rebind(page: Any) -> None:
        await focus(page)
        b._s.owners["run:a"] = _Owner(first, time.monotonic())

    monkeypatch.setattr(b, "_focus", focus_then_rebind)

    out = await b.tab_new("https://new.test/", owner="run:a")

    assert created.acts == [("goto", "https://new.test/")]
    assert first.acts == []
    assert b._s.owners["run:a"].page is first
    assert out["url"] == "https://new.test/"


async def test_a_new_tab_created_after_a_switch_still_reports_the_created_tab(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A switch or rebind during focus must not hide the created tab on failure.

    The navigation still targets the page this call created. When its lock
    wait then times out, the error names the created tab; it does not claim
    the whole operation did not start, and the recovery prompt is separate.
    """
    b = get_browser()
    first = _ActingPage("https://a.test", "A")
    created = _ActingPage("about:blank", "new")
    _driving(b, [first])
    b._s.context = _OpeningContext([first], created)
    lock = driver_module._act_lock(created)
    await lock.acquire()
    focus = b._focus

    async def focus_then_switch(new_page: Any) -> None:
        await focus(new_page)
        b._s.page = first
        b._s.owners["run:a"] = _Owner(first, time.monotonic())

    monkeypatch.setattr(b, "_focus", focus_then_switch)
    monkeypatch.setattr(driver_module, "LOCK_WAIT_TIMEOUT_S", 0.05)
    try:
        with pytest.raises(driver_module.BrowserBusyTabCreatedError) as caught:
            await asyncio.wait_for(b.tab_new("https://busy.test/", owner="run:a"), timeout=1.0)
    finally:
        lock.release()

    assert b._s.context.pages == [first, created]
    assert created.acts == []
    assert first.acts == []
    assert b._s.page is first
    assert b._s.owners["run:a"].page is first
    assert "new tab was created" in str(caught.value)
    assert "navigation requested by this call has not started" in str(caught.value)


def test_the_lock_wait_bound_is_one_acquisition_below_the_tool_ceiling() -> None:
    """45 s bounds one acquisition, not the whole call.

    A popup settle takes a second lock after the opener's, and both waits are
    drawn from that one 45 s share, so a call's queueing cannot spend the
    tool's 90 s ceiling by itself; the ceiling still applies to the whole call.
    The bound must stay 45 s and below that ceiling, or a single queue ends as
    the generic timeout this bound exists to replace.
    """
    from raven.agent.tools.browser import BrowserNavigateTool

    assert driver_module.LOCK_WAIT_TIMEOUT_S == 45.0
    assert driver_module.LOCK_WAIT_LOG_S == 1.0
    assert BrowserNavigateTool.timeout_seconds == 90.0
    assert driver_module.LOCK_WAIT_TIMEOUT_S < BrowserNavigateTool.timeout_seconds


async def test_a_second_acquisition_waits_only_what_the_call_has_left() -> None:
    """One call draws every wait from one share, not one share per lock.

    A popup settle takes a second lock after the opener's. A fresh bound there
    would let a call spend the tool's ceiling on queueing alone, and the
    cancellation it ends in says nothing about the action that already ran.
    The deadline handed in is what bounds the second wait.
    """
    from raven.browser.driver import BrowserBusyError

    lock = asyncio.Lock()
    await lock.acquire()
    try:
        deadline = time.monotonic() + 0.02
        with pytest.raises(BrowserBusyError) as caught:
            async with driver_module._locked(lock, tab=0, deadline=deadline):
                pass
    finally:
        lock.release()

    text = str(caught.value)
    assert not lock.locked()
    assert text.startswith("the browser page is busy: waited ")
    assert text.endswith("s for the page lock")
    assert "waited 45s" not in text, "the share left, not the configured bound"


async def test_a_call_whose_share_is_spent_still_takes_a_free_lock() -> None:
    """An exhausted share must not refuse a lock nobody holds.

    The settle of an act that queued away its whole share arrives with no time
    left. A free page must still be read back rather than reported as held by
    a call that does not exist.
    """
    lock = asyncio.Lock()

    async with driver_module._locked(lock, deadline=time.monotonic() - 1.0):
        assert lock.locked()

    assert not lock.locked()


async def test_a_spent_share_does_not_queue_behind_a_woken_waiter() -> None:
    """A released lock with a woken waiter must not absorb a spent share.

    ``Lock.release`` clears the held flag before the woken waiter resumes, so
    ``locked()`` is false while that waiter is still queued. A spent share must
    not enter an unbounded acquire behind it: the settle after an act reports
    the after-act busy at once instead of waiting for the tool ceiling.

    The window is reached with real tasks rather than by writing the lock's
    internals: a second caller queues behind the holder, the holder releases
    without yielding, and the spent share then arrives in that gap.
    """
    from raven.browser.driver import BrowserBusyAfterActError

    b = get_browser()
    page = _ActingPage()
    _driving(b, [page])
    lock = driver_module._act_lock(page)

    await lock.acquire()
    inside: asyncio.Event = asyncio.Event()

    async def queued() -> None:
        async with driver_module._locked(lock):
            inside.set()
            await asyncio.sleep(0)

    waiter = asyncio.create_task(queued())
    # One yield lets the waiter reach its acquire and join the queue; it cannot
    # take the lock, which this task holds.
    await asyncio.sleep(0)
    # Released here, with no yield in between: the waiter is woken but has not
    # resumed, which is exactly the state the spend must not be queued behind.
    lock.release()

    started = time.monotonic()
    with pytest.raises(BrowserBusyAfterActError) as caught:
        await asyncio.wait_for(b._landed_state(page, deadline=started - 1.0), timeout=0.5)

    assert "queue share is spent" in str(caught.value)
    assert time.monotonic() - started < 0.5
    await asyncio.wait_for(waiter, timeout=1.0)
    assert inside.is_set(), "the woken waiter must still get the lock"
    assert not lock.locked()


async def test_a_spent_share_reports_the_settle_as_after_the_act() -> None:
    """What runs out on the settle is after the action, and says so.

    ``click`` hands ``_landed_state`` the share it has left. When that is spent
    and the landed page is held, the answer is the after-act error -- the one
    that stops a retry -- not the pre-action busy error.
    """
    from raven.browser.driver import BrowserBusyAfterActError

    b = get_browser()
    page = _ActingPage()
    _driving(b, [page])
    lock = driver_module._act_lock(page)

    await lock.acquire()
    try:
        with pytest.raises(BrowserBusyAfterActError) as caught:
            await b._landed_state(page, deadline=time.monotonic() - 1.0)
        assert "queue share is spent" in str(caught.value)
    finally:
        lock.release()

    assert "error" not in await b._landed_state(page, deadline=time.monotonic() - 1.0)


async def test_a_spent_share_logs_the_reason_instead_of_a_zero_wait() -> None:
    """A queue that ran out is not a wait of 0 s, and the log says which.

    The model-facing sentence already names the spent share; the same give-up
    used to be logged as ``waited 0.0s`` because the second acquisition had no
    time left to wait.
    """
    from loguru import logger

    from raven.browser.driver import BrowserBusyAfterActError

    lines: list[str] = []
    sink = logger.add(lambda message: lines.append(message.record["message"]), level="INFO")
    b = get_browser()
    page = _ActingPage()
    _driving(b, [page])
    lock = driver_module._act_lock(page)
    await lock.acquire()
    try:
        with pytest.raises(BrowserBusyAfterActError):
            await b._landed_state(page, deadline=time.monotonic() - 1.0)
    finally:
        lock.release()
        logger.remove(sink)

    assert any("queue share is spent" in line for line in lines), lines
    assert not any("waited 0.0s" in line for line in lines), lines


async def test_a_popup_click_draws_both_waits_from_one_deadline(monkeypatch: pytest.MonkeyPatch) -> None:
    """The click and the settle after it share the call's one share.

    Two independent bounds would let a popup call queue for twice the share and
    be cancelled as a generic timeout with the click already sent.
    """
    seen: list[float | None] = []
    real = driver_module._locked

    @asynccontextmanager
    async def recording(lock: Any, *, tab: int | None = None, deadline: float | None = None) -> Any:
        seen.append(deadline)
        async with real(lock, tab=tab, deadline=deadline):
            yield

    b = get_browser()
    opener = _ActingPage("https://a.test", "A")
    popup = _ActingPage("https://b.test", "B")
    _driving(b, [opener])
    b._s.context.pages.append(popup)
    b._s.owners["run:a"] = _Owner(opener, time.monotonic())

    async def adopt() -> None:
        b._s.owners["run:a"] = _Owner(popup, time.monotonic())

    b._settle = adopt  # type: ignore[method-assign]
    monkeypatch.setattr(driver_module, "_locked", recording)

    await b.click(x=1, y=1, owner="run:a")

    assert len(seen) == 2, seen
    assert seen[0] is not None
    assert seen[1] == seen[0], "the settle starts from the opener's share, not a new one"


async def test_open_rpc_reports_a_busy_page_as_an_error(monkeypatch: pytest.MonkeyPatch) -> None:
    """A queue timeout is the panel's error too, not a crashed call.

    ``browser.open`` is the reader's door to the same page; a held lock that
    outlasts the wait must come back as the same sentence the agent gets.
    """
    b = get_browser()
    page = _ActingPage()
    _driving(b, [page])
    monkeypatch.setattr(driver_module, "LOCK_WAIT_TIMEOUT_S", 0.05)
    lock = driver_module._act_lock(page)
    await lock.acquire()
    try:
        out = await asyncio.wait_for(rpc_browser.browser_open({"url": "https://busy.test/"}), timeout=1.0)
    finally:
        lock.release()

    assert out == {"ok": False, "error": "the browser page is busy: waited 0.05s for the page lock"}


async def test_history_moves_go_where_they_are_asked() -> None:
    b = get_browser()
    page = _ActingPage()
    _driving(b, [page])

    for direction, act in (("back", ("back",)), ("forward", ("forward",)), ("reload", ("reload",))):
        page.acts.clear()
        await b.go(direction, owner="run:a")
        assert page.acts == [act]

    page.raises = "boom"
    assert (await b.go("reload", owner="run:a"))["error"] == "boom"


async def test_click_takes_a_ref_a_point_or_neither() -> None:
    b = get_browser()
    page = _ActingPage()
    _driving(b, [page])

    await b.click(ref="ref_3", owner="run:a")
    assert ("click", '[data-raven-ref="ref_3"]') in page.acts

    await b.click(x=10, y=20, owner="run:a")
    assert ("mouse_click", 10, 20) in page.acts

    out = await b.click(owner="run:a")
    assert out["error"] == "click needs a ref or x/y"

    page.raises = "element is not visible"
    assert (await b.click(ref="ref_3", owner="run:a"))["error"] == "element is not visible"


async def test_typing_fills_a_ref_types_into_focus_and_submits() -> None:
    b = get_browser()
    page = _ActingPage()
    _driving(b, [page])

    await b.type_text("Ada", ref="ref_1", owner="run:a")
    assert ("fill", '[data-raven-ref="ref_1"]', "Ada") in page.acts

    page.acts.clear()
    await b.type_text("loose text", owner="run:a")
    assert page.acts == [("type", "loose text")]

    page.acts.clear()
    await b.type_text("query", submit=True, owner="run:a")
    assert ("press", "Enter") in page.acts and ("settled", "domcontentloaded") in page.acts


async def test_press_and_scroll_report_the_page_afterwards() -> None:
    b = get_browser()
    page = _ActingPage()
    _driving(b, [page])

    out = await b.press("Escape", owner="run:a")
    assert ("press", "Escape") in page.acts and out["url"] == page.url

    out = await b.scroll(dx=0, dy=400, owner="run:a")
    assert ("wheel", 0, 400) in page.acts and "error" not in out


async def test_a_readers_raw_input_needs_no_owner_and_no_readback() -> None:
    b = get_browser()
    page = _ActingPage()
    _driving(b, [page])

    await b.mouse("move", x=5, y=6)
    await b.mouse("down")
    await b.mouse("up")
    await b.mouse("wheel", dx=1, dy=2)
    await b.key_event("a", action="down")
    await b.key_event("a", action="up")

    assert page.acts == [("move", 5, 6), ("down",), ("up",), ("wheel", 1, 2), ("keydown", "a"), ("keyup", "a")]


async def test_a_snapshot_failure_is_a_state_with_an_error() -> None:
    b = get_browser()
    page = _ActingPage()
    _driving(b, [page])
    page.raises = "Execution context was destroyed"

    out = await b.snapshot(owner="run:a")

    assert out["error"] == "Execution context was destroyed"


async def test_a_screenshot_is_base64_and_leaves_the_front_tab_alone() -> None:
    b = get_browser()
    first, second = _ActingPage("https://a.test", "A"), _ActingPage("https://b.test", "B")
    _driving(b, [first, second], active=1)
    b._s.owners["run:a"] = _Owner(first, time.monotonic())

    shot = await b.screenshot(quality=70, owner="run:a")

    assert base64.b64decode(shot) == b"\xff\xd8jpeg"
    assert b._s.page is second, "a read must not move what the panel shows"


async def test_an_owner_keeps_its_tab_and_can_hand_it_back() -> None:
    b = get_browser()
    first, second = _ActingPage("https://a.test", "A"), _ActingPage("https://b.test", "B")
    _driving(b, [first, second])

    assert b.url_for("run:a") == "https://a.test", "an unbound owner reads the active tab"
    b._s.owners["run:a"] = _Owner(second, time.monotonic())
    assert b.url_for("run:a") == "https://b.test"

    b.release("run:a")
    assert b.url_for("run:a") == "https://a.test"
    assert not second.is_closed(), "releasing a binding leaves the tab open"


async def test_a_popup_moves_the_owner_that_opened_it() -> None:
    b = get_browser()
    opener, popup = _ActingPage("https://a.test", "A"), _ActingPage("https://p.test", "P")

    async def opened_by() -> Any:
        return opener

    popup.opener = opened_by  # type: ignore[attr-defined]
    _driving(b, [opener])
    b._s.owners["run:a"] = _Owner(opener, time.monotonic())
    b._s.context.pages.append(popup)

    await b._adopt(popup)

    assert b._s.owners["run:a"].page is popup
    assert b._s.page is popup


async def test_the_touch_stamp_is_the_readers_and_not_an_owners() -> None:
    b = get_browser()
    page = _ActingPage()
    _driving(b, [page])
    # A Windows monotonic tick is ~15.6 ms, so a stamp taken right before an act
    # can equal it; a second back keeps every act clearly after `when`.
    when = time.monotonic() - 1.0

    await b.click(x=1, y=1, owner="run:a")
    assert b.touched_since(when) is False, "an owner's act is not the reader's hand"

    await b.mouse("move", x=2, y=2)
    assert b.touched_since(when) is True


async def test_a_tab_whose_title_cannot_be_read_is_still_listed() -> None:
    b = get_browser()
    page = _ActingPage("https://a.test", "A")

    async def no_title() -> str:
        raise RuntimeError("Execution context was destroyed")

    page.title = no_title  # type: ignore[method-assign]
    _driving(b, [page])

    tabs = await b.tabs()

    assert tabs == [{"id": 0, "index": 0, "url": "https://a.test", "title": "", "active": True, "loading": False}]


async def test_the_tab_verbs_open_switch_and_close(monkeypatch: pytest.MonkeyPatch) -> None:
    b = get_browser()
    first, second = _ActingPage("https://a.test", "A"), _ActingPage("https://b.test", "B")
    _driving(b, [first, second])

    opened = _ActingPage("about:blank", "")

    async def new_page() -> Any:
        b._s.context.pages.append(opened)
        return opened

    b._s.context.new_page = new_page  # type: ignore[attr-defined]

    await b.tab_new(owner="run:a")
    assert b._s.owners["run:a"].page is opened
    assert b._s.page is opened

    switched = await b.tab_activate(1, owner="run:a")
    assert b._s.page is second and "error" not in switched

    closed = await b.tab_close(1, owner="run:a")
    assert second.is_closed() and "error" not in closed

    assert (await b.tab_activate(9, owner="run:a"))["error"] == "no tab 9"
    assert (await b.tab_close(9, owner="run:a"))["error"] == "no tab 9"


async def test_the_tab_limit_answers_rather_than_opening_the_twenty_first() -> None:
    b = get_browser()
    pages = [_ActingPage(f"https://{i}.test") for i in range(driver_module.MAX_TABS)]
    _driving(b, pages)

    out = await b.tab_new()

    assert "tab limit reached" in out["error"]


async def test_a_refused_tab_action_answers_ok_false_but_a_page_refusal_does_not() -> None:
    """The panel reads an ok:false tab answer as the transient note.

    ``browser.tabs`` used to answer ok:true with the driver's state error, so
    the panel dropped a tab-limit, invalid-index, held-tab or user's-tab
    refusal. The driver marks only its own tab-action refusals; a page-level
    refused navigation on a successful action stays ok:true and is not folded
    into the tab answer.
    """
    b = get_browser()
    pages = [_ActingPage(f"https://{i}.test") for i in range(driver_module.MAX_TABS)]
    _driving(b, pages)

    refused = await rpc_browser.browser_tabs({"action": "new"})

    assert refused["ok"] is False
    assert "tab limit reached" in refused["error"]

    pages[0]._raven_refused = "the page refused a navigation"
    activated = await rpc_browser.browser_tabs({"action": "activate", "index": 0})

    assert activated["ok"] is True
    assert activated["error"] == "the page refused a navigation"


async def test_a_stream_that_cannot_restart_after_a_tab_switch_says_so_and_carries_on() -> None:
    """The reader loses the live view, not the session: a failed restream is
    logged where a raise would have taken the tab switch down with it."""
    b = get_browser()
    page = _ActingPage()
    _with_pages(b, [page])
    started: list[int] = []

    async def start_stream(sink: Any, **kw: Any) -> None:
        started.append(1)
        raise RuntimeError("target closed")

    b.start_stream = start_stream  # type: ignore[method-assign]
    b._s.on_frame = lambda *a: None

    await b._restream()

    assert started == [1]


async def test_stopping_a_stream_that_is_already_gone_is_not_an_error() -> None:
    b = get_browser()
    page = _ActingPage()
    _with_pages(b, [page])

    class _Cdp:
        async def send(self, method: str, params: Any = None) -> Any:
            raise RuntimeError("session closed")

        async def detach(self) -> None:
            raise RuntimeError("session closed")

    b._s.cdp = _Cdp()

    await b.stop_stream()

    assert b._s.cdp is None and b._s.on_frame is None


async def test_an_owner_cannot_close_the_users_unheld_tab() -> None:
    """An unowned tab is the reader's, not idle: the panel's tab may hold a
    login the user was asked to complete, and closing the last tab closes the
    whole browser -- an auto-approved call must never take it out silently."""
    b = get_browser()
    users, own = _ActingPage("https://login.test", "L"), _ActingPage("https://b.test", "B")
    _driving(b, [users, own], active=0)
    b._s.owners["run:a"] = _Owner(own, time.monotonic())

    refused = await b.tab_close(0, owner="run:a")

    assert "user's tab" in refused["error"]
    assert not users.is_closed()

    allowed = await b.tab_close(1, owner="run:a")
    assert own.is_closed() and "error" not in allowed

    by_reader = await b.tab_close(0)
    assert users.is_closed() and "error" not in by_reader


async def test_a_read_that_must_open_a_tab_leaves_the_panel_alone() -> None:
    """The delegation case: the active tab is held by another owner, so the
    reader-owner's first snapshot has to open its own tab -- and the panel must
    not follow it. The context's "page" event fires for that tab exactly as it
    does for a popup, so this drives the un-stubbed adoption path."""
    b = get_browser()
    held = _ActingPage("https://parent.test", "P")
    _driving(b, [held])
    b._s.owners["run:parent"] = _Owner(held, time.monotonic())
    streams: list[str] = []

    async def restream() -> None:
        streams.append("restream")

    b._restream = restream  # type: ignore[method-assign]

    class _SpawningContext(_FakeContext):
        async def new_page(self) -> Any:
            page = _ActingPage("about:blank", "")
            self.pages.append(page)
            b._on_new_page(page)
            return page

    b._s.context = _SpawningContext([held])

    out = await b.snapshot(owner="run:child")
    for task in list(b._s.adopting):
        await task

    assert not out.get("error")
    assert b._s.page is held, "a read must not move what the panel shows"
    assert streams == [], "a read must not restream the panel"
    assert b._s.owners["run:child"].page is not held, "the read got its own tab"


async def test_an_acting_owner_that_opens_a_tab_still_fronts_it() -> None:
    b = get_browser()
    held = _ActingPage("https://parent.test", "P")
    _driving(b, [held])
    b._s.owners["run:parent"] = _Owner(held, time.monotonic())
    streams: list[str] = []

    async def restream() -> None:
        streams.append("restream")

    b._restream = restream  # type: ignore[method-assign]

    class _SpawningContext(_FakeContext):
        async def new_page(self) -> Any:
            page = _ActingPage("about:blank", "")
            self.pages.append(page)
            b._on_new_page(page)
            return page

    b._s.context = _SpawningContext([held])

    page = await b._page_for("run:child", act=True)
    for task in list(b._s.adopting):
        await task

    assert b._s.page is page and page is not held
    assert streams == ["restream"], "an act fronts the new tab exactly once"


@pytest.mark.parametrize(
    ("bindings", "lands_on"),
    [
        pytest.param({}, "front", id="front-tab-is-the-readers"),
        pytest.param({"run:other": ("front", 0)}, "new", id="front-tab-held-by-another-owner"),
        pytest.param({"run:x": ("mine", 0)}, "mine", id="caller-holds-its-own-tab"),
        pytest.param({"run:x": ("mine", "idle")}, "front", id="caller-idled-out-front-tab-free"),
        pytest.param(
            {"run:x": ("mine", "idle"), "run:other": ("front", 0)}, "new", id="caller-idled-out-front-tab-held"
        ),
        pytest.param({"run:x": ("mine", "closed")}, "front", id="callers-tab-was-closed"),
        pytest.param({"run:other": ("front", "idle")}, "front", id="front-tab-held-by-an-idled-out-owner"),
    ],
)
async def test_the_url_reported_for_an_owner_is_where_its_call_lands(
    bindings: dict[str, tuple[str, Any]], lands_on: str
) -> None:
    """The permission gate keys an acting call on ``url_for`` before the call
    runs, so the site a person approves is the site acted on only if this
    report and ``_page_for`` pick the same page. One case per branch of that
    choice; a call that must open a tab of its own is reported empty, since no
    site describes a page nobody has opened yet."""
    b = get_browser()
    pages = {"mine": _FakePage("https://mine.test/"), "front": _FakePage("https://bank.test/")}
    _driving(b, [pages["mine"], pages["front"]], active=1)
    b._wire = lambda page: None  # type: ignore[method-assign]
    for owner, (name, age) in bindings.items():
        if age == "closed":
            pages[name]._closed = True
        seen = time.monotonic() - (driver_module.OWNER_IDLE_S + 1 if age == "idle" else 0)
        b._s.owners[owner] = _Owner(pages[name], seen)
    before = set(map(id, pages.values()))

    reported = b.url_for("run:x")
    landed = await b._page_for("run:x")

    if lands_on == "new":
        assert id(landed) not in before, "the call opened a tab of its own"
        assert reported == ""
    else:
        assert landed is pages[lands_on]
        assert reported == landed.url


class _GatedPage(_ActingPage):
    """A page whose goto holds until the test releases it."""

    def __init__(self, url: str = "https://a.test", title: str = "A") -> None:
        super().__init__(url, title)
        self.hold = asyncio.Event()

    async def goto(self, url: str, **kw: Any) -> None:
        self.acts.append(("goto-start", url))
        await self.hold.wait()
        self.url = url
        self.acts.append(("goto-end", url))


async def _started(coro: Any) -> asyncio.Task:
    task = asyncio.ensure_future(coro)
    await asyncio.sleep(0.05)
    return task


async def test_two_owners_on_different_tabs_act_at_the_same_time() -> None:
    """One agent's navigation must not hold another agent's click.

    The act lock is the page's, not the driver's: two tabs have nothing to
    serialize between them, and the single lock it used to be made a
    30-second goto freeze a reader's click for the whole wait (#1393).
    """
    b = get_browser()
    pA, pB = _GatedPage("https://a.test", "A"), _GatedPage("https://b.test", "B")
    pB.hold.set()
    _driving(b, [pA, pB])
    b._s.owners["run:a"] = _Owner(pA, time.monotonic())
    b._s.owners["run:b"] = _Owner(pB, time.monotonic())

    first = await _started(b.goto("https://x.test/", owner="run:a"))
    assert ("goto-start", "https://x.test/") in pA.acts, "the first act did not reach its page"
    second = await _started(b.goto("https://y.test/", owner="run:b"))

    assert second.done(), "the second tab's act waited on the first tab's hold"
    pA.hold.set()
    await asyncio.wait({first}, timeout=2)
    assert first.done()
    assert pB.acts == [("goto-start", "https://y.test/"), ("goto-end", "https://y.test/")]


async def test_two_owners_on_one_tab_still_act_one_at_a_time() -> None:
    """Per page is per act, not no lock: one tab is still one act at a time."""
    b = get_browser()
    page = _GatedPage()
    _driving(b, [page])
    b._s.owners["run:a"] = _Owner(page, time.monotonic())
    b._s.owners["run:b"] = _Owner(page, time.monotonic())

    first = await _started(b.goto("https://x.test/", owner="run:a"))
    assert ("goto-start", "https://x.test/") in page.acts
    second = await _started(b.goto("https://y.test/", owner="run:b"))

    assert not second.done(), "one page is one act at a time"
    page.hold.set()
    await asyncio.wait({first, second}, timeout=2)
    assert first.done() and second.done()
    assert page.acts == [
        ("goto-start", "https://x.test/"),
        ("goto-end", "https://x.test/"),
        ("goto-start", "https://y.test/"),
        ("goto-end", "https://y.test/"),
    ]


class _SettleGatedPage(_ActingPage):
    """A page whose load wait holds until the test releases it."""

    def __init__(self, url: str = "https://p.test", title: str = "P") -> None:
        super().__init__(url, title)
        self.settle_started = asyncio.Event()
        self.settle_hold = asyncio.Event()

    async def wait_for_load_state(self, state: str, **kw: Any) -> None:
        self.settle_started.set()
        await self.settle_hold.wait()
        self.acts.append(("settled", state))


async def test_a_popup_is_settled_under_its_own_act_lock() -> None:
    """Adoption moves the owner to the popup, so the settle that follows is an
    act on the popup's page: it must serialize with every other act there, or
    another agent's click runs inside the settle and the readback reports a
    page two acts are mutating at once."""
    b = get_browser()
    opener = _ActingPage("https://a.test", "A")
    popup = _SettleGatedPage()
    _driving(b, [opener])
    b._s.context.pages.append(popup)
    b._s.owners["run:a"] = _Owner(opener, time.monotonic())
    b._s.owners["run:b"] = _Owner(popup, time.monotonic())

    async def adopt() -> None:
        b._s.owners["run:a"] = _Owner(popup, time.monotonic())

    b._settle = adopt  # type: ignore[method-assign]

    clicked = await _started(b.click(x=1, y=1, owner="run:a"))
    assert popup.settle_started.is_set(), "the click never settled on the popup"
    other = await _started(b.scroll(dy=1, owner="run:b"))

    assert not other.done(), "an act on the popup ran while its own settle held the lock"
    popup.settle_hold.set()
    await asyncio.wait({clicked, other}, timeout=2)
    assert clicked.done() and other.done()


async def test_a_popup_settle_does_not_hold_the_openers_lock() -> None:
    """The opener and the popup are different pages with different locks.

    Taking the popup's while the opener's is held would order the two locks
    one way here and the other way for an act that starts on the popup, which
    is how two tabs deadlock. So the opener's lock is released before the
    popup's is taken, and an act on the opener can still run.
    """
    b = get_browser()
    opener = _ActingPage("https://a.test", "A")
    popup = _SettleGatedPage()
    _driving(b, [opener])
    b._s.context.pages.append(popup)
    b._s.owners["run:a"] = _Owner(opener, time.monotonic())
    b._s.owners["run:c"] = _Owner(opener, time.monotonic())

    async def adopt() -> None:
        b._s.owners["run:a"] = _Owner(popup, time.monotonic())

    b._settle = adopt  # type: ignore[method-assign]

    clicked = await _started(b.click(x=1, y=1, owner="run:a"))
    assert popup.settle_started.is_set(), "the click never settled on the popup"
    other = await _started(b.scroll(dy=1, owner="run:c"))

    assert other.done(), "the opener's lock was still held while the popup settled"
    popup.settle_hold.set()
    await asyncio.wait({clicked}, timeout=2)
    assert clicked.done()


async def test_a_tool_reports_a_busy_popup_settle_as_not_retryable(monkeypatch: pytest.MonkeyPatch) -> None:
    """The tool's guard must see the driver's real after-act error.

    A real click lands on the popup whose lock is held, so the driver raises
    the after-act busy error and the tool must not offer the retry that would
    repeat the click.
    """
    from raven.agent.tools import browser as tools_mod
    from raven.agent.tools.browser import BrowserClickTool

    b = get_browser()
    opener = _ActingPage("https://a.test", "A")
    popup = _SettleGatedPage()
    _driving(b, [opener])
    b._s.context.pages.append(popup)
    b._s.owners["run:a"] = _Owner(opener, time.monotonic())
    monkeypatch.setattr(driver_module, "LOCK_WAIT_TIMEOUT_S", 0.05)
    monkeypatch.setattr(tools_mod, "current_owner", lambda: "run:a")

    async def adopt() -> None:
        b._s.owners["run:a"] = _Owner(popup, time.monotonic())

    b._settle = adopt  # type: ignore[method-assign]
    lock = driver_module._act_lock(popup)
    await lock.acquire()
    try:
        out = await BrowserClickTool().execute(x=1, y=1)
    finally:
        lock.release()

    assert out.ok is False
    assert out.retryable is False
    assert "already ran" in out.model_text


class _TornFrame:
    """A frame whose page is already gone: reading it raises."""

    @property
    def page(self) -> Any:
        raise RuntimeError("frame is gone")


async def test_a_refusal_on_a_torn_down_frame_aborts_without_a_page() -> None:
    """The refusal is still delivered when the frame cannot name its page.

    The page is only where the refusal is recorded; the abort has to happen
    either way, or a navigation to a blocked address hangs until it times out.
    """
    b = get_browser()
    page = _ActingPage()
    _driving(b, [page])
    route = _PoliceRoute("http://169.254.169.254/latest/meta-data/", page)
    route.request.frame = _TornFrame()

    await b._police(route)

    assert route.aborted == "blockedbyclient"
    assert "error" not in await b._state(page=page), "no page could be blamed for the refusal"


async def test_a_settle_that_fails_reports_the_error_on_the_page() -> None:
    """A load wait that throws is the act's error, not a silent success.

    `_settled_state` is the readback every submitting act ends on; dropping its
    exception would tell the caller the page is fine when the load never
    finished.
    """
    b = get_browser()
    page = _ActingPage()
    _driving(b, [page])

    async def boom(state: str, **kw: Any) -> None:
        raise RuntimeError("load blew up")

    page.wait_for_load_state = boom  # type: ignore[method-assign]

    out = await b.press("Enter", owner="run:a")

    assert "load blew up" in out["error"]
    assert out["url"] == "https://a.test"


async def test_typing_that_lands_on_a_popup_reads_the_popup() -> None:
    """A submit that opens a popup ends on the popup, not the page it left.

    `_landed` reports the owner's page after the settle; when adoption moved
    it, the readback has to follow, or the caller is told the opener's state
    for a page it never submitted on.
    """
    b = get_browser()
    opener = _ActingPage("https://a.test", "A")
    popup = _ActingPage("https://p.test", "P")
    _driving(b, [opener])
    b._s.context.pages.append(popup)

    async def adopt() -> None:
        b._s.owners["run:a"] = _Owner(popup, time.monotonic())

    b._settle = adopt  # type: ignore[method-assign]

    out = await b.type_text("hi", submit=True, owner="run:a")

    assert out["url"] == "https://p.test"
    assert ("settled", "domcontentloaded") in popup.acts


async def test_press_that_lands_on_a_popup_reads_the_popup() -> None:
    """The same landing rule for a bare key press: the readback follows the
    popup the owner was adopted to, not the page the press started on."""
    b = get_browser()
    opener = _ActingPage("https://a.test", "A")
    popup = _ActingPage("https://p.test", "P")
    _driving(b, [opener])
    b._s.context.pages.append(popup)

    async def adopt() -> None:
        b._s.owners["run:a"] = _Owner(popup, time.monotonic())

    b._settle = adopt  # type: ignore[method-assign]

    out = await b.press("Enter", owner="run:a")

    assert out["url"] == "https://p.test"
    assert ("settled", "domcontentloaded") in popup.acts
