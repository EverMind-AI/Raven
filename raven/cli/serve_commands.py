"""Typer subcommands: `raven serve` and `raven web` — the gateway, and the page.

`serve` runs the shared RPC stack (the same engine assembly `raven tui` builds,
see ``raven/rpc/bootstrap.py``) behind an aiohttp WebSocket at ``/rpc``, so a
browser-based front end reaches the same runtime the terminal does. It holds the
terminal, which is what a service manager or a second machine's client wants.

`web` is what a person types. It opens the page in a browser, and it attaches to
the gateway already running rather than starting a second one -- two engines on
one agent home would race over the same sessions and the same store. The file
``serve`` writes for exactly this (``serve.json``: port and token, 0600) is how
the two find each other, and the nonce that authenticates the browser is minted
by the running process, so the token never reaches the page.

A page in a browser tab outlives the terminal that opened it, so the engine
behind it has to as well: `web` leaves a resident gateway (detached, its own
session, logging to ``web.log``) under a supervisor that brings it back if it
dies. That child is `raven gateway` wherever it can be: it serves this same page
on its own loop (``_gateway_page.mount_page``) and, unlike standalone `serve`,
also runs the IM channel adapters -- so what the entrances page offers is
reachable from the page instead of being a switch nothing acts on. Where a
gateway already holds the instance lock (channels there, page separate --
``gateway.page.enabled = false``), the child is `serve` instead, since a second
gateway cannot start at all; the page then reaches those adapters over
``gateway.live_probe``. A page whose engine is gone is worse than one that never opened -- the tab
is still there, still looks live, and every send fails. `raven web --stop` is how
you end it, and `--foreground` is the old behaviour for someone debugging.

A page is served from ``RAVEN_UI_DIST``, the wheel's packaged copy when one is
present, the checkout's Rune bundle when one is built, or the checkout's
``ui-web/dist`` fallback; with none built, ``/`` answers with a short notice
and the WebSocket endpoint stays live. `web` refuses instead, because the page
is the whole point of it.

``ui-web/`` is one front end, not two: the desktop window is a browser view of the
same page a browser gets, so nothing here distinguishes them and nothing should.
"""

from __future__ import annotations

import asyncio
import hmac
import os
import secrets
import shutil
import subprocess
import webbrowser
from collections.abc import Callable
from contextlib import suppress
from pathlib import Path
from typing import Any, Optional

import typer

from raven.providers.litellm_setup import warm_up_in_background
from raven.rpc.serve_control import SERVE
from raven.utils import asyncio_runner as bounded_asyncio
from raven.utils.heap import start_trimmer

# The repository's source tree, and the copy inside an installed wheel. The two
# names differ on purpose: `ui-web/` is what this repository calls the legacy
# React page's sources, `raven/ui/dist` is the installed layout the build hook
# writes (the Rune web bundle when built, else the React page) and
# `_install_guard` reads back out of the RECORD.
_UI_DIR = Path(__file__).resolve().parent.parent.parent / "ui-web"
_RUNE_WEB_DIST = Path(__file__).resolve().parent.parent.parent / "desktop" / "rune" / "target" / "web"
_PACKAGED_UI_DIST = Path(__file__).resolve().parent.parent / "ui" / "dist"
_WEB_DEV_ORIGIN = "http://127.0.0.1:5173"

SERVED_PAGE_SURFACE = "page"
"""What this host calls itself in a trace. See ``raven.tracing.set_surface``.

Not "web": that name belonged to the retired web channel, a different front end on its
own channel, and two different things under one label is worse than no label.
"""


def looks_like_raven(pid: int) -> Optional[bool]:
    """Whether ``pid`` runs a Raven resident, or None if its argv is unreadable.

    Kept as a name here for the same reason ``_pid_alive`` is: the identity
    probe is one name the tests pin, and the platform question itself belongs
    to ``utils.processes``.
    """
    from raven.utils.processes import raven_identity as _check

    return _check(pid)


def port_strict() -> bool:
    """Whether this launch must reclaim its exact port rather than probe forward.

    Set by the two callers that relaunch under an open browser tab -- the web
    supervisor's second attempt onwards, and ``system.upgrade`` -- because a tab
    is pointed at a port and coming back on another one strands it as surely as
    not coming back at all. Read here rather than at each site so the page mount
    inside the gateway and standalone `raven serve` cannot disagree about it.
    """
    import os

    return os.environ.get("RAVEN_SERVE_PORT_STRICT", "").strip().lower() in {"1", "true", "yes", "on"}


def resolve_ui_dist() -> Optional[Path]:
    """Locate the built ui page: explicit override, wheel copy, then source tree.

    The wheel's copy is the Rune wasm bundle when the wheel was built with one
    (``hatch_build`` maps ``desktop/rune/target/web`` to ``raven/ui/dist``),
    falling back to the legacy React build. In a source checkout the Rune
    bundle built by ``make build`` is preferred and ``ui-web/dist`` is the
    legacy fallback; a Rune directory missing its JS or wasm is ignored.
    ``RAVEN_UI_DIST`` names a built page directly, so a source checkout can
    point the Gateway at either build without repackaging the wheel. An
    override that does not hold a page resolves to None rather than falling
    through to another front end.

    A source-tree page older than what it is built from is reported here on
    every resolve, because every path that serves or opens the page resolves
    it once -- `raven serve`, the gateway's page mount and `raven web` alike --
    and the terminal is where the rebuild happens.
    """
    override = os.environ.get("RAVEN_UI_DIST", "").strip()
    if override:
        candidate = Path(override).expanduser()
        return candidate if (candidate / "index.html").exists() else None
    for candidate in (_PACKAGED_UI_DIST, _RUNE_WEB_DIST, _UI_DIR / "dist"):
        if not (candidate / "index.html").exists():
            continue
        if candidate == _RUNE_WEB_DIST and not (
            (candidate / "app.js").is_file() and (candidate / "app_bg.wasm").is_file()
        ):
            continue
        if page_behind_sources(candidate):
            from loguru import logger

            logger.warning(
                "the built page is older than ui-web/src, i18n/messages.json or ui-shared; "
                "run `make build-ui` to rebuild it"
            )
        return candidate
    return None


_PAGE_SOURCE_SKIP = frozenset({"test", "__snapshots__", "__golden__"})
_PAGE_BUILD_FILES = ("build.py", "vite.config.ts", "package.json", "package-lock.json", "icon/raven.svg")


def page_behind_sources(dist: Optional[Path]) -> bool:
    """Whether the source-tree page was built before its inputs last changed.

    Only the checkout's own ``ui-web/dist`` can fall behind: the wheel's copy
    ships beside the code it was built with. Judged by mtime, the way make
    would -- a pull that touches ``ui-web/src`` or one of the shared catalogues
    leaves those files newer than ``dist/index.html`` until the next build. The
    build's own files count too (the assembler, the bundler config, the
    dependency lock, the icon it copies): a pull that moves only those changes
    the page as surely as a source edit. Tests, the test harness layer and
    snapshots are left out: they change without changing the page.
    """
    if dist is None or dist != _UI_DIR / "dist":
        return False
    try:
        built = (dist / "index.html").stat().st_mtime
    except OSError:
        return False
    inputs = [
        _UI_DIR.parent / "i18n" / "messages.json",
        *(_UI_DIR.parent / "ui-shared").glob("*.json"),
        *(_UI_DIR / name for name in _PAGE_BUILD_FILES),
    ]
    inputs.extend(
        path
        for path in (_UI_DIR / "src").rglob("*")
        if path.is_file() and ".test." not in path.name and not _PAGE_SOURCE_SKIP.intersection(path.parts)
    )
    newest = 0.0
    for path in inputs:
        with suppress(OSError):
            newest = max(newest, path.stat().st_mtime)
    return newest > built


def _state_path() -> Path:
    """Where the running gateway leaves its port and token.

    Through the one resolver rather than reading the variable again: this file
    is how ``raven web`` finds the engine, so the two disagreeing is the exact
    failure it exists to prevent -- a state file written cwd-relative while the
    agent home is elsewhere, and a second engine started on top of the first.
    """
    from raven.config.loader import raven_home

    return raven_home() / "serve.json"


def _stored_cookie() -> Optional[str]:
    """The session cookie the last gateway used, if one was recorded.

    Read back so a restart does not sign out every open tab. The supervisor
    exists to restart the gateway, and a fresh cookie on each start meant that
    doing its job logged the user out -- residency the user could not see,
    because their tab showed "not authenticated" either way.
    """
    import json

    try:
        data = json.loads(_state_path().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    cookie = data.get("cookie") if isinstance(data, dict) else None
    return cookie if isinstance(cookie, str) and cookie else None


def adopt_stored_cookie(gateway: object) -> None:
    """Carry the previous gateway's cookie into this one.

    Env wins: ``RAVEN_SERVE_COOKIE`` is how ``system.upgrade`` hands the exact
    session to its replacement, and how tests pin one.

    Durability is the point and also the cost. The cookie used to die with the
    process, which made it revocable by accident rather than by policy; it now
    outlives a restart, so a value that leaks -- cookies ignore port, so any
    other 127.0.0.1 listener the browser talks to receives it -- stays usable
    until the file is deleted. The shared token in the same file is strictly
    more powerful (it mints nonces), so this does not widen what losing
    serve.json costs; it only lengthens the life of the weaker credential.
    """
    import os

    if os.environ.get("RAVEN_SERVE_COOKIE"):
        return
    stored = _stored_cookie()
    if stored:
        gateway.session_cookie = stored  # type: ignore[attr-defined]


def _write_serve_state(port: int, token: str, cookie: str = "", boot_id: str = "") -> Optional[Path]:
    """Persist {port, token, cookie, pid, boot_id} to ~/.raven/serve.json, 0600 from creation.

    ``raven web`` reads it to mint a fresh auth nonce against the running serve
    (POST /auth/nonce with the token) instead of starting a second engine
    instance. ``cookie`` is what keeps an open tab signed in across a restart;
    see :func:`adopt_stored_cookie`. ``boot_id`` is the same process's
    ``WsGateway.boot_id``, the value its ``/health`` names: it is how the probe
    tells the record's writer from an older process the OS handed its pid to.

    The mode is applied at the temp file's creation, not by a chmod afterwards:
    writing the token first and narrowing the mode second leaves it
    world-readable for the span in between, which is exactly long enough for
    anything watching the directory. ``atomic_replace(mode=0o600)`` holds that
    guarantee and additionally makes the swap tear-proof.
    """
    import json
    import os

    from raven.utils.atomic_io import atomic_replace

    try:
        path = _state_path()
        state: dict[str, object] = {"port": port, "token": token, "pid": os.getpid()}
        if cookie:
            state["cookie"] = cookie
        if boot_id:
            state["boot_id"] = boot_id
        atomic_replace(path, json.dumps(state), mode=0o600)
        return path
    except OSError:
        return None


_UPDATE_FIRST_CHECK_S = 90.0
"""When the announcer first looks, covering the boot-time race: the page asks
``system.version`` before the launch refresh's daemon thread has finished, so a
release that landed since the last cache write would otherwise wait a day."""

_UPDATE_POLL_BETA_S = 60.0
"""How often a resident gateway re-checks on the beta channel.

A beta lands whenever a maintainer runs ``make beta``, and every tester it is
for is on another machine with no inbound path -- so this poll is the only thing
that carries a build to them, and its interval is how long they wait. It is
affordable at a minute because the check is a conditional request against a
23-byte pointer that answers 304 while nothing has changed (see
``beta_channel.read_pointer``), against a registry that is ours."""

_UPDATE_POLL_STABLE_S = 30 * 60.0
"""How often it re-checks on the stable channel. Deliberately left slow.

A stable release lands on a cadence of days, and its check reads GitHub's
release-page redirect rather than our own registry -- so a minute would spend
someone else's budget, from every install behind a shared egress, to learn
nothing 43,000 times a month. The cached path shows a notice one launch late and
a resident gateway has no next launch, which is what this interval is for; it
does not need to be the beta channel's."""

_UPDATE_BACKOFF_CEILING_S = 30 * 60.0
"""Where the failure backoff stops growing.

Consecutive failures double the delay from the channel's own cadence up to this,
so a gateway that is offline, or a registry that has started refusing, settles
at the stable cadence instead of retrying every minute for as long as it stays
up. One answer -- even a 304 -- puts it straight back."""

_UPDATE_BACKOFF_STEPS = 5
"""Doublings after which the delay is at the ceiling anyway (60s << 30min), so
the exponent stops there rather than growing all week in an offline process."""


def _update_poll_seconds() -> float:
    """The cadence for the channel this install is on, read per tick.

    Per tick and not once at startup: joining or leaving the beta channel is a
    file appearing or being deleted, and a resident gateway that outlives the
    change should follow it without a restart.
    """
    from raven.updates import beta_channel

    return _UPDATE_POLL_BETA_S if beta_channel.is_active() else _UPDATE_POLL_STABLE_S


def _update_delay(failures: int) -> float:
    """How long to wait before the next check, given consecutive failures.

    Each failure doubles the channel's cadence, to a ceiling of
    ``_UPDATE_BACKOFF_CEILING_S`` (30 minutes) -- so the beta channel's minute
    degrades 1, 2, 4, 8, 16, 30 and stays there, and the stable channel's half
    hour is already at the ceiling and never grows. ``failures=0`` is the plain
    cadence, which is what one answer restores.
    """
    return min(_update_poll_seconds() * 2**failures, _UPDATE_BACKOFF_CEILING_S)


async def _announce_updates(broadcast, stop: asyncio.Event) -> None:
    """Tell every open tab when a newer build lands, instead of waiting for a reload.

    The page learns about updates from ``system.version``, which it asks once at
    boot -- correct for a process that restarts, invisible for one that stays up
    for days. This pushes the same fact over the socket the page already holds;
    the client shows the same banner either way.

    Announces each version once. A tab that connects later still learns of it,
    because the check writes the cache ``system.version`` reads.

    On the beta channel this loop is the whole delivery mechanism -- a tester's
    gateway hears about a build no other way -- so it runs on that channel's
    minute cadence and backs off only when the registry stops answering.
    """
    from importlib import metadata

    from raven.updates.update_notice import Checked, check_now

    try:
        current = metadata.version("raven")
    except Exception:
        return

    announced: str | None = None
    failures = 0
    delay = _UPDATE_FIRST_CHECK_S
    while not stop.is_set():
        try:
            await asyncio.wait_for(stop.wait(), timeout=delay)
            return
        except asyncio.TimeoutError:
            pass
        try:
            checked = await asyncio.to_thread(check_now, current)
        except Exception:
            checked = Checked(None, reached=False)
        failures = 0 if checked.reached else min(failures + 1, _UPDATE_BACKOFF_STEPS)
        delay = _update_delay(failures)
        latest = checked.latest
        if latest is None or latest == announced:
            continue
        announced = latest
        try:
            await broadcast({"method": "system.update_available", "params": {"latest_version": latest}})
        except Exception:
            announced = None


class _ServedStack:
    """The RPC stack this process serves, and the one build a loop-less start owes.

    A gateway that came up with no model configured has no agent loop, and the
    wiring a turn needs is assembled with it -- so the process is not serving
    turns and cannot until something builds what was skipped. ``config.set``
    asks for that through :meth:`ensure` once the config on disk can support it.

    Only that state is reachable here. Such a process owns no cron, no plugin
    services, no memory backend and no MCP transports, so there is nothing
    running to preserve and no process-global singleton for a second assembly
    to collide with. That is what makes this a one-shot build rather than the
    gateway's generation swap (``gateway_commands._request_swap``), which has
    to keep generation N serving while N+1 comes up.
    """

    def __init__(self, gateway: Any) -> None:
        self._gateway = gateway
        self._building = asyncio.Lock()
        self.current: Any = None

    async def start(self) -> Any:
        """Assemble the first stack and bind it to the transport."""
        from raven.rpc.bootstrap import build_rpc_stack

        self.current = await build_rpc_stack(self._gateway.broadcast, ensure_stack=self.ensure, credential_cards=True)
        self._gateway.dispatcher = self.current.dispatcher
        return self.current

    async def ensure(self) -> bool:
        """Build the stack this process started without; True when it has one.

        The stack left behind is dropped rather than torn down: its teardown
        ends by closing the browser and the ACP pool, and both are
        process-global -- the new stack's now. A first-run stack owns nothing
        else, so there is nothing else to release.

        The replacement is handed the emitter it replaces: a subscription lives
        there, and the page re-subscribes only when its socket reconnects.
        """
        from raven.rpc.bootstrap import build_rpc_stack

        if self.current.agent_loop is not None:
            return True
        async with self._building:
            # Asked again under the lock: two writes can both find no loop.
            if self.current.agent_loop is not None:
                return True
            nxt = await build_rpc_stack(
                self._gateway.broadcast,
                emitter=self.current.emitter,
                ensure_stack=self.ensure,
                credential_cards=True,
            )
            if nxt.agent_loop is None:
                return False
            self.current = nxt
            self._gateway.dispatcher = nxt.dispatcher
            return True


async def _serve_main(port: int, open_browser: bool) -> None:

    from aiohttp import web
    from loguru import logger

    from raven.cli._console_feature import register_console_feature
    from raven.rpc.transports.ws import WsGateway, build_app, pick_port

    register_console_feature()
    # Startup tests replace this background warm-up to keep provider
    # initialization out of the serving probe.
    warm_up_in_background()  # pragma: no cover
    start_trimmer()  # pragma: no cover

    # Declared before anything can emit a span. The page runs on the terminal's
    # channel by design (one session pool), so `channel.id` cannot tell the two
    # apart in a trace and this is what does.
    from raven.tracing import set_surface

    set_surface(SERVED_PAGE_SURFACE)

    gateway = WsGateway()
    # Before anything can hand the value out: a tab opened against the previous
    # gateway holds this cookie, and re-minting it here is what made every
    # restart -- including the supervisor's own -- log the user out.
    adopt_stored_cookie(gateway)
    # A relaunch after `system.upgrade` must reclaim the exact port the open
    # browser is pointed at, so it asks for strict mode rather than letting the
    # probe wander to the next free port.
    bound_port = await pick_port(port, strict=port_strict())
    gateway.port = bound_port

    # The OAuth redirect deliberately does NOT follow this port. It is baked
    # into the registration an authorization server keeps, and this port moves:
    # `pick_port` probes forward when the preferred one is taken, and a moved
    # redirect invalidates the registration, which re-authorizes a plugin the
    # user already authorized. mcp_oauth owns a fixed loopback port instead;
    # the /oauth/callback route below stays for registrations made under the
    # old scheme, which still point at a gateway port.

    served = _ServedStack(gateway)
    stack = await served.start()

    dist = resolve_ui_dist()
    app = build_app(
        gateway,
        dist,
        # Read per request, not once: a first run assembles its stack after the
        # app is built, and a store captured here would leave that process with
        # no download surface for the rest of its life.
        deliverables=lambda: served.current.deliverables,
        agent_loop_factory=lambda: served.current.agent_loop,
        page_behind=lambda: page_behind_sources(dist),
    )
    runner = web.AppRunner(app)
    await runner.setup()
    site = web.TCPSite(runner, "127.0.0.1", bound_port)
    await site.start()

    stop = asyncio.Event()
    SERVE.arm(bound_port, gateway.session_token, gateway.session_cookie, stop)

    # Refresh the cached latest release once per launch, in the background. Only
    # `raven tui` did this before, so someone who only ever runs the gateway
    # never learned a newer version existed (see cli/update_notice.py).
    try:
        from raven.updates.update_notice import maybe_refresh_async

        maybe_refresh_async()
    except Exception as exc:  # never let a version check keep the gateway down
        logger.debug("serve: update check skipped ({})", exc)

    # The deck template gallery's covers, drawn now rather than on the click that
    # opens the gallery; a no-op without the engine or once the cache is warm.
    from raven.rpc import deck_templates

    deck_templates.warm_covers_in_background()  # pragma: no cover

    base_url = f"http://127.0.0.1:{bound_port}"
    typer.echo(f"raven serve listening on {base_url} (rpc: {base_url}/rpc)")
    state_path = _write_serve_state(bound_port, gateway.session_token, gateway.session_cookie, gateway.boot_id)
    if stack.build_error is not None:
        typer.echo(f"warning: agent loop failed to build ({stack.build_error.message}); chat turns will error")
    if open_browser:
        auth_url = f"{base_url}/auth#{gateway.mint_nonce()}"
        typer.echo(f"opening browser: {base_url}")
        _open(auth_url)

    announcer = asyncio.create_task(_announce_updates(gateway.broadcast, stop))

    try:
        await stop.wait()
    except asyncio.CancelledError:
        pass
    finally:
        logger.info("serve: shutting down")
        announcer.cancel()
        from raven.rpc import deck_templates as _deck_templates  # pragma: no cover

        _deck_templates.stop_warming()  # pragma: no cover
        SERVE.disarm()
        if state_path is not None:
            state_path.unlink(missing_ok=True)
        try:
            await served.current.teardown()
        finally:
            await runner.cleanup()


INCOMPLETE_INSTALL_EXIT = 75
"""Exit status for "this environment is not one to serve from" (EX_TEMPFAIL).

For an *external* supervisor -- the GUI shell, which respawns unconditionally
and is the thing that loses this race. `_supervise` below deliberately does not
read it: a permanently incomplete installation should exhaust its crash-loop
counter and stop, and the transient case never reaches the counter because
`_refuse_incomplete_install` sleeps through the window first."""

_UPGRADE_WAIT_S = 300.0
"""How long a start that landed inside an upgrade waits it out.

Not an immediate exit. ``_supervise`` gives up after ``_CRASH_LOOP_GIVE_UP``
failures faster than ``_HEALTHY_RUN_S``, and an install window is comfortably
short enough to burn through all five -- so a process that refuses instantly
would turn a ten-second upgrade into a supervisor that has stopped trying.
Sitting out the window in one process costs nothing and ends in one refusal.
Sized like ``PARENT_EXIT_TIMEOUT_S``: the same install is at the other end."""

_UPGRADE_POLL_S = 1.0


def _refuse_incomplete_install(label: str = "raven serve") -> None:
    """Stop before binding a port if this environment is not whole.

    ``label`` names the caller in the refusal, because both surfaces that serve
    the page reach this: `raven serve` standalone, and `raven gateway`, which is
    the one `raven web` actually supervises.

    ``build_app`` chooses the page route once, so a serve that starts while uv
    is still writing the environment does not merely start slowly -- it answers
    ``/`` with the placeholder until it is restarted, on an installation that
    finished correctly seconds later. The process cannot fix that by waiting and
    carrying on either: it has already imported half of the old build, and the
    rest would come off disk from the new one. Refusing is the only answer that
    stays correct, and it gives a supervisor something honest to retry.
    """
    import time

    from raven.updates.install_guard import inspect_install

    fault = inspect_install()
    if fault is None:
        return

    if fault.reason == "upgrading":
        typer.echo(f"{label}: {fault.detail}; waiting for it to finish", err=True)
        deadline = time.monotonic() + _UPGRADE_WAIT_S
        while time.monotonic() < deadline:
            time.sleep(_UPGRADE_POLL_S)
            fault = inspect_install()
            if fault is None or fault.reason != "upgrading":
                break

    if fault is None:
        # The upgrade landed while this process waited, and the installation is
        # sound -- but not for this process to run. It already holds half of the
        # build that was replaced, and every import still to come would load off
        # disk from the other one.
        typer.echo(f"{label}: the upgrade finished; start Raven again to run it.", err=True)
    elif fault.reason == "upgrading":
        typer.echo(
            f"{label}: the upgrade has not finished; not starting on a half-written installation.",
            err=True,
        )
    else:
        typer.echo(f"{label}: {fault.detail}; not starting.", err=True)
        typer.echo(
            "Repair it by rerunning the installer: curl -fsSL https://raven.evermind.ai/install.sh | sh",
            err=True,
        )
    raise typer.Exit(INCOMPLETE_INSTALL_EXIT)


def _configured_agent_home() -> Path:
    """The agent home ``build_engine`` resolves against, read without config side effects.

    Deliberately not ``load_config``: a load runs the config migrations, which
    rewrite the file when it is behind the watermark, and raises for a file that
    fails schema validation. A launch-directory check must not mutate a user's
    config, nor fail with a schema error that has nothing to do with the
    directory, merely because ``raven serve`` was started.

    Only the raw workspace value is read here, and only its resolution is
    shared: that value is handed to ``Config.workspace_path`` so the default
    follows ``RAVEN_HOME`` and an explicitly configured path is expanded the
    same way. A blank value is not treated as unset: it resolves to the current
    directory exactly as ``Config.workspace_path`` does, because treating it as
    unset would check one home while the engine ran on another. A
    present-but-unreadable or malformed file falls back to the default home
    rather than failing the start.
    """
    import json

    from raven.config.loader import get_config_path
    from raven.config.schema import Config

    path = get_config_path()
    if path.exists():
        with suppress(OSError, ValueError):
            raw = json.loads(path.read_text(encoding="utf-8"))
            agents = raw.get("agents") if isinstance(raw, dict) else None
            defaults = agents.get("defaults") if isinstance(agents, dict) else None
            workspace = defaults.get("workspace") if isinstance(defaults, dict) else None
            if isinstance(workspace, str):
                return Config.model_validate({"agents": {"defaults": {"workspace": workspace}}}).workspace_path
    return Config().workspace_path


def _refuse_unusable_launch_dir(label: str = "raven serve") -> None:
    """Refuse a launch directory ``validate_override`` would reject.

    ``serve`` roots sessions at ``Path.cwd()``, so the workdir contract's
    answer for that directory is the answer to whether it may serve at all.
    The message is the validation's own reason: a turn in a refused directory
    would not necessarily fail on its first dispatch, and promising that would
    be a consequence this check cannot keep. It also names a directory the
    session could actually use, so the refusal is actionable.
    """
    from raven.agent.workdir import default_channel_root, validate_override

    agent_home = _configured_agent_home()
    try:
        validate_override(Path.cwd(), agent_home)
    except ValueError as exc:
        home = Path(agent_home).expanduser()
        if not home.is_absolute():
            home = home.resolve()
        suggested = default_channel_root(home)
        typer.echo(
            f"{label}: {exc}; start it from a project directory instead (for example, {suggested}).",
            err=True,
        )
        raise typer.Exit(1) from None


def _run(port: int, open_browser: bool) -> None:
    _refuse_incomplete_install()
    _refuse_unusable_launch_dir()
    try:
        bounded_asyncio.run(_serve_main(port, open_browser))
    except KeyboardInterrupt:
        typer.echo("raven serve stopped")


_PID_MAX = 0x7FFFFFFF
"""Largest pid both platforms can name: ``pid_t`` is signed 32-bit, ``DWORD`` unsigned."""


def _recorded_pid(value: object) -> int:
    """The pid a record names, or 0 when it names one this build cannot check.

    A pid is optional -- older records carry none -- and a value that is not a
    usable number is read the same way rather than discarding the record: the
    port and token are still the file's, and refusing them would turn a corrupt
    field into "no gateway running", which starts a second engine beside a live
    one. Values outside the pid range become 0: ``os.kill`` and ``OpenProcess``
    raise on them instead of answering, so there is nothing to check.
    """
    try:
        pid = int(value or 0)
    except (TypeError, ValueError, OverflowError):
        return 0
    return pid if 0 < pid <= _PID_MAX else 0


def _read_serve_record() -> Optional[tuple[int, str, int, str]]:
    """The port, token, pid and boot id this state file names, or None if it names nothing.

    No claim is made about the pid: the caller decides what a live one is worth.
    The gateway lock proves liveness on its own (``_gateway_hosted_page``), and
    the attach probe reads the same fact out of the pid itself. A pid the file
    does not carry, or carries in a form this build cannot use, is 0: nothing to
    check, exactly as records without one have always been read.
    """
    import json

    try:
        data = json.loads(_state_path().read_text(encoding="utf-8"))
        port, token = int(data["port"]), str(data["token"])
    except (OSError, ValueError, OverflowError, KeyError, TypeError):
        return None
    if port <= 0 or not token:
        return None
    boot = data.get("boot_id")
    return port, token, _recorded_pid(data.get("pid")), boot if isinstance(boot, str) else ""


def _read_serve_state() -> Optional[tuple[int, str, int, str]]:
    """The port, token, pid and boot id of the gateway recorded as running, if any.

    The counterpart of ``_write_serve_state``, which has been writing this file
    for a relauncher to read since before there was one. Absent, unreadable or
    malformed all mean the same thing here -- nothing to attach to -- because the
    caller's next move is the same either way.

    A record whose pid is gone is read the same way. The file outlives the
    gateway that wrote it whenever the stop could not run that gateway's
    teardown -- on Windows ``raven web --stop`` terminates the process, and the
    loop's SIGTERM handler is not available there. Its port is then answered by
    the next generation while that one boots, so trusting its token would post
    the previous generation's secret to the fresh gateway and be refused: a live
    engine reported as refusing the recorded token, when the recorded token
    simply was not its own. The next generation writes its own record, and that
    one names a pid that is alive.

    The pid is a filter, not an identity: a live one can be a number the OS has
    since handed to somebody else, which is why the boot id travels with it to
    ``_attach``.
    """
    record = _read_serve_record()
    if record is None:
        return None
    port, token, pid, boot = record
    if pid > 0 and not _pid_alive(pid):
        return None
    return port, token, pid, boot


class _AttachRefusedError(RuntimeError):
    """The gateway refused a sign-in link for a reason the operator can act on.

    Deliberately not an ``OSError``: aiohttp rewrites those raised while a
    connection is being created into its own ``ClientOSError``, which the probe
    below reads as a transport failure and reports as "did not answer".
    """


async def _attach(
    port: int,
    token: str,
    boot_id: str = "",
    *,
    _retry: bool = True,
    dev_instance: str | None = None,
    persistent: bool = False,
) -> Optional[str]:
    """A sign-in URL against the gateway on ``port``, or None if it is gone.

    Health first, and the answer has to name this service: a stale file can point
    at a port something else has since taken, and handing that stranger our token
    is worse than starting a second gateway. The running process issues a
    separate browser credential. Only an explicit request for a persistent
    link can return anything other than a one-time nonce.

    A recorded ``boot_id`` must match the answering process's own. That is the
    part a later process cannot inherit when it is handed a dead gateway's pid:
    the pid answers "is something there", the boot id answers "is it the process
    that wrote this token". A record without one -- written before boot ids
    existed -- is read as before; a record that has one requires the answer to
    name it.

    The generation can also change between the two requests. The record is read
    again after a refused nonce, and one more attach is tried if it now names a
    different port or token. A refusal from the recorded generation itself is
    still reported rather than worked around: without a changed record there is
    no evidence that starting a second engine would not leave two.
    """
    import aiohttp

    base = f"http://127.0.0.1:{port}"
    timeout = aiohttp.ClientTimeout(total=2)
    trace = aiohttp.TraceConfig()
    verified = False

    async def only_verified_connection(_session: Any, _context: Any, _params: Any) -> None:
        if verified:
            # A deliberate refusal rather than a transport failure: the nonce has
            # to be minted over the connection whose health answer was verified,
            # and a connection this process had to open again carries no such
            # proof. Raised as the refusal the caller already reports, so it is
            # not folded into the generic "did not answer".
            command = "web --print-persistent-url" if persistent else "web-dev --print-url"
            raise _AttachRefusedError(
                f"the gateway closed the verified connection before minting a sign-in link; run `raven {command}` again"
            )

    health_headers = {}
    expected = None
    if dev_instance is not None or persistent:
        from raven.rpc.transports.ws import dev_proof_key

        challenge = secrets.token_hex(16)
        health_headers["X-Raven-Dev-Challenge"] = challenge
        expected = hmac.digest(dev_proof_key(token), f"g:{boot_id}:{challenge}".encode(), "sha256").hex()
        trace.on_connection_create_start.append(only_verified_connection)
    try:
        async with aiohttp.ClientSession(timeout=timeout, trace_configs=[trace]) as session:
            async with session.get(f"{base}/health", headers=health_headers, allow_redirects=False) as health:
                if health.status != 200:
                    return None
                proof = health.headers.get("X-Raven-Dev-Gateway-Proof", "")
                if expected is not None and (not proof.isascii() or not hmac.compare_digest(proof, expected)):
                    return None
                answered = await health.json()
                if not isinstance(answered, dict) or answered.get("service") != "raven-serve":
                    return None
                if boot_id and answered.get("boot_id") != boot_id:
                    return None
                verified = True
            headers = {"X-Raven-Token": token}
            if dev_instance is not None:
                headers["X-Raven-Dev-Instance"] = dev_instance
            if persistent:
                headers["X-Raven-Persistent"] = "1"
            async with session.post(f"{base}/auth/nonce", headers=headers, allow_redirects=False) as minted:
                if persistent and minted.status == 409:
                    raise PermissionError("start the gateway with a fixed RAVEN_SERVE_TOKEN to enable persistent links")
                if minted.status != 200:
                    fresh = _read_serve_state()
                    if _retry and fresh is not None:
                        fresh_port, fresh_token, _fresh_pid, fresh_boot = fresh
                        if (fresh_port, fresh_token) != (port, token):
                            return await _attach(
                                fresh_port,
                                fresh_token,
                                fresh_boot,
                                _retry=False,
                                dev_instance=dev_instance,
                                persistent=persistent,
                            )
                    # A live gateway of ours that will not mint: the recorded
                    # token is not its token. Starting a second engine would
                    # leave two, so this is reported rather than worked around.
                    raise PermissionError(f"the gateway on port {port} refused the recorded token")
                result = await minted.json()
                if persistent:
                    # Older gateways ignore the new header and return a nonce.
                    login = result.get("login_token") if isinstance(result, dict) else None
                    if not isinstance(login, str) or not login:
                        raise PermissionError("the running gateway does not support persistent sign-in links")
                    return f"{base}/auth#{login}"
                return f"{base}/auth#{result['nonce']}"
    except (aiohttp.ClientError, asyncio.TimeoutError, ValueError, KeyError):
        return None


def _print_persistent_url() -> None:
    """Ask the running gateway for a reusable link without starting a second engine."""
    target = _read_serve_state()
    if target is not None:
        port, token, _pid, boot_id = target
        try:
            url = asyncio.run(_attach(port, token, boot_id, persistent=True))
        except (_AttachRefusedError, PermissionError) as exc:
            typer.echo(f"error: {exc}", err=True)
            raise typer.Exit(1) from None
        if url is not None:
            typer.echo(url)
            return
    typer.echo("error: no running Raven gateway answered for this home", err=True)
    raise typer.Exit(1)


def _attached_url() -> Optional[str]:
    """Auth URL for the gateway already running, or None if there is not one.

    Owns the loop for the probe so ``_web`` stays synchronous: starting a gateway
    runs a loop of its own, and the two must not nest.
    """
    target = _read_serve_state()
    if target is None:
        return None
    port, token, _pid, boot_id = target
    return asyncio.run(_attach(port, token, boot_id))


def _gateway_hosted_page() -> Optional[tuple[int, str]]:
    """The (port, token) of a page a live `raven gateway` hosts, or None.

    Three facts have to line up: the gateway lock says a gateway is running,
    serve.json says a page is served, and the two pids match. The pid match is
    what keeps this narrow -- a stale serve.json left by a killed standalone
    serve does not turn a page-less gateway into "already hosting", and a
    standalone serve running beside a gateway keeps its own file and its own
    life (the gateway checks the same three facts the other way before
    mounting, and yields -- see ``_gateway_page._standalone_serve_owner``).
    Either of those cases reads as None, and starting is then correct.
    """
    import time

    from raven.gateway.lock import read_status

    status = read_status(now=time.time())
    if status is None or status.pid <= 0:
        return None
    record = _read_serve_record()
    # The lock is the liveness proof here: it is held by the process whose pid
    # it names, so a record naming that pid needs no separate `_pid_alive`
    # check -- the equality against the lock holder already answers what that
    # check would ask.
    if record is None:
        return None
    port, token, pid, _boot = record
    if pid != status.pid:
        return None
    return port, token


# ---------------------------------------------------------------------------
# The resident gateway.
#
# A browser tab is not a foreground process. It survives the terminal that
# opened it, a laptop lid, and a reboot's worth of "restore my tabs" -- so the
# engine behind it has to survive at least the first two, and be restartable
# rather than merely absent for the third. `web` therefore leaves a supervisor
# behind instead of holding the terminal itself:
#
#     raven web  ->  detached `raven web --supervise`  ->  `raven gateway` (child)
#
# ...or `raven serve` as the child where a gateway already holds the lock; see
# `_gateway_launch`, which decides that per launch.
#
# The supervisor exists for one reason a plain detached gateway cannot cover: a
# gateway that dies takes the page with it while the page still looks live, and
# every send fails from then on. Two processes is the price of the page staying
# true.
# ---------------------------------------------------------------------------

_RESTART_CEILING_S = 30.0
"""Longest wait between restarts. Backoff climbs to here and stays."""

_HEALTHY_RUN_S = 20.0
"""A run this long counts as having worked, which resets the backoff.

Below it the gateway is failing at startup -- a port it cannot bind, a config it
cannot load -- and retrying at speed would only fill the log."""

_CRASH_LOOP_GIVE_UP = 5
"""Consecutive failures faster than ``_HEALTHY_RUN_S`` before the supervisor
stops trying. Something is broken that restarting cannot fix, and a process
respawning forever is worse than one that stopped and said why."""


def _web_state_path() -> Path:
    from raven.config.loader import raven_home

    return raven_home() / "web.json"


def _web_log_path() -> Path:
    from raven.config.loader import raven_home

    return raven_home() / "web.log"


def _write_web_state(port: int, surface: Optional[str] = None) -> None:
    """Record this supervisor's pid, so ``--stop`` has something to stop.

    Separate from ``serve.json``: that one names the gateway, this one names what
    keeps bringing the gateway back. Stopping the gateway alone would just make
    the supervisor start another.

    ``surface`` names this launch's child; it can change between restarts, and
    the terminal that started ``raven web`` reads it back to say which engine runs.
    """
    import json
    import os

    from raven.utils.atomic_io import atomic_replace

    record = {"pid": os.getpid(), "port": port}
    if surface is not None:
        record["surface"] = surface
    try:
        atomic_replace(_web_state_path(), json.dumps(record))
    except OSError as exc:
        typer.echo(f"warning: could not record the supervisor at {_web_state_path()}: {exc}")


def _read_web_surface() -> Optional[str]:
    """The engine the supervisor last launched, if it said so."""
    import json

    try:
        value = json.loads(_web_state_path().read_text(encoding="utf-8")).get("surface")
    except (OSError, ValueError, TypeError):
        return None
    return value if value in _SURFACE_COST else None


def _read_web_state() -> Optional[int]:
    """The pid of the running supervisor, or None if there is not one.

    A recorded pid that is not ours is the same answer as no file at all: the
    file is removed on a clean exit only, so a killed supervisor leaves one
    behind -- and a pid the kernel has since recycled to somebody else is not
    a supervisor, however alive. An unreadable command line proves neither,
    so a live supervisor with an unknown identity still counts.
    """
    import json

    try:
        pid = int(json.loads(_web_state_path().read_text(encoding="utf-8"))["pid"])
    except (OSError, ValueError, KeyError, TypeError):
        return None
    return pid if pid > 0 and _pid_alive(pid) and looks_like_raven(pid) is not False else None


def _pid_alive(pid: int) -> bool:
    """Whether ``pid`` is still running.

    Kept as a name here because ``_gateway_page`` imports it and the stop tests
    patch it; the platform question itself belongs to one place.
    """
    from raven.utils.pid import pid_alive

    return pid_alive(pid)


def _live_gateway_pid() -> Optional[int]:
    """The pid of the gateway holding this instance's lock, or None.

    The lock is the authority: an OS-held flock dies with its holder, where a
    pid is handed to somebody else. Failure reads as no gateway rather than as
    "maybe one": acting on maybe is what signals a process that only inherited
    a number.
    """
    import time

    try:
        from raven.gateway.lock import read_status

        status = read_status(time.time())
    except Exception:
        return None
    return status.pid if status is not None and status.pid > 0 else None


def _gateway_lock_label() -> str:
    """Who holds the instance lock, named so a fallback line can explain itself."""
    holder = _live_gateway_pid()
    return f"a gateway (pid {holder})" if holder is not None else "a gateway"


def _drop_stale_serve_state(recorded: int) -> None:
    """Say why a recorded pid proved not to be raven's, and clear its file.

    The leftover is how the refusal loop starts: named at removal here, so the
    message a later command prints has the removal as its explanation rather
    than a file having quietly vanished.
    """
    typer.echo(
        f"removing the stale record in {_state_path()}: pid {recorded} is no longer a raven process",
        err=True,
    )
    _state_path().unlink(missing_ok=True)


def _recorded_is_ours(recorded: int) -> Optional[bool]:
    """Whether the pid a state file names is still the raven process it was.

    The instance lock answers for the page-hosting gateway it guards; the
    command line names everything else that keeps the ``-m raven`` module
    shape. Probing the recorded port's ``/health`` instead would catch any
    raven already listening there, which on a developer's machine returns a
    live gateway's own pid as "the stale file's owner" -- a second alias for
    the same wrong answer, not an identity.
    """
    holder = _live_gateway_pid()
    if holder is not None and holder == recorded:
        return True
    return looks_like_raven(recorded)


def _gateway_holds_the_lock() -> bool:
    """Whether a `raven gateway` is already running for this instance.

    Unreadable reads as yes, which is the safer way round: taken for no when the
    answer is yes, the page child tries for a lock it cannot have and never opens
    a page at all, while taken for yes when the answer is no the page opens on an
    engine without channels -- which is exactly where this surface was before,
    and something a person can put right with one `raven gateway`.
    """
    import time

    try:
        from raven.gateway.lock import read_status

        return read_status(time.time()) is not None
    except Exception:
        return True


def _gateway_launch(port: int) -> tuple[list[str], str]:
    """The command that serves the page, and the engine it names.

    ``gateway`` rather than ``serve`` where it can be. Both serve the page -- the
    gateway hosts it on its own loop (see ``_gateway_page.mount_page``) -- but
    only the gateway runs the IM channel adapters, and standalone `raven serve`
    builds no ``ChannelManager`` at all. Left on ``serve``, everything the
    entrances page offers was unreachable from the page: no adapter to start, so
    no sign-in code could ever be minted, and every enabled entrance read "state
    unknown" forever.

    ``--page-port`` pins the page to the port the open tab is on and mounts it
    even where ``gateway.page.enabled`` was turned off, since a process started
    for the page's sake with no page is doing nothing anybody asked for.

    Where a gateway already holds the lock, ``serve`` is the only thing that CAN
    run: a second gateway exits on the lock, and a supervisor would spend its
    crash budget discovering that. ``gateway.page.enabled = false`` is a
    supported way to run -- channels in the gateway, page separate -- and in it
    the page reaches the adapters over ``gateway.live_probe``, which finds the
    incumbent through the same lock. So this is not a downgrade: it is the shape
    that configuration asked for.

    The engine travels beside the argv because the caller has to know which one
    it is about to run: the launch-directory check applies to ``serve`` only,
    and both the supervisor messages and the parent's pre-flight check need the
    answer before a child exists. Re-read on every launch rather than decided
    once, so a child that lost a race for the lock comes back the other way
    instead of retrying into the same wall.

    Through ``-m raven`` rather than ``sys.argv[0]``: the console script may have
    been invoked by a name that is a shim, a symlink or a relative path that only
    resolved in the caller's working directory, and the supervisor outlives that
    directory. The interpreter running this process is the one thing that is
    certain to still be there.

    ``-P`` because ``-m`` puts the working directory first on ``sys.path``: a
    page started from inside a source checkout would otherwise run that
    checkout's ``raven`` on the installed environment's dependencies, and the
    supervisor, which keeps that directory for as long as the page is up,
    would do it again on every restart.
    """
    import sys

    if _gateway_holds_the_lock():
        return [sys.executable, "-P", "-m", "raven", "serve", "--port", str(port)], "serve"
    return [sys.executable, "-P", "-m", "raven", "gateway", "--page-port", str(port)], "gateway"


_SURFACE_COST = {
    "gateway": "IM channel adapters run; sessions group by channel",
    "serve": "no IM channel adapters; sessions use this directory",
}


def _surface_line(surface: str) -> str:
    """One line naming the engine and what choosing it costs.

    For ``serve`` the decision was forced: a gateway already holds the instance
    lock, so this engine runs without channel adapters and roots sessions at
    this directory rather than by channel. Both are said here because neither is
    visible from the engine's name alone.
    """
    if surface == "serve":
        return (
            f"raven web: raven serve -- no IM channel adapters "
            f"({_gateway_lock_label()} already holds the instance lock); "
            f"sessions use {Path.cwd().resolve()}"
        )
    return f"raven web: raven {surface} -- {_SURFACE_COST[surface]}"


def _spawn_supervisor(port: int) -> None:
    """Start the detached supervisor, with its output going to ``web.log``.

    ``start_new_session`` is what makes it resident: without its own session the
    supervisor stays in the terminal's process group and takes the same SIGHUP
    the shell does when the window closes -- taking the page's engine with it.

    ``-P`` for the reason ``_gateway_launch`` gives: this is the process that
    keeps the working directory it was started from.
    """
    import subprocess
    import sys

    log = _web_log_path()
    log.parent.mkdir(parents=True, exist_ok=True)
    handle = open(log, "a", encoding="utf-8")  # noqa: SIM115 - handed to the child, closed with it
    try:
        subprocess.Popen(  # noqa: S603 - argv is this interpreter plus literals
            [
                sys.executable,
                "-P",
                "-m",
                "raven",
                "web",
                "--supervise",
                "--port",
                str(port),
            ],
            stdout=handle,
            stderr=handle,
            stdin=subprocess.DEVNULL,
            start_new_session=(sys.platform != "win32"),
        )
    finally:
        handle.close()


def supervise_from_argv(argv: list[str]) -> bool:
    """Be the supervisor for the argv `raven web` and `system.upgrade` start it with; False for any other.

    The entry point asks this before it imports the command table, which a
    supervisor never uses. Only that exact shape -- ``web --supervise --port N``
    with N in ASCII digits -- is taken, and it reaches ``_web`` as the ``web``
    command hands it on; any other argv is left to the table to parse as before.
    """
    if len(argv) != 4 or argv[:3] != ["web", "--supervise", "--port"]:
        return False
    if not (argv[3].isascii() and argv[3].isdecimal()):
        return False
    try:
        _web(int(argv[3]), foreground=False, stop=False, supervise=True, print_url=False)
    except typer.Exit as exc:
        raise SystemExit(exc.exit_code) from None
    return True


def _bound_port_of(proc: object, timeout_s: float = 15.0) -> Optional[int]:
    """The port this gateway process bound, read out of the file it writes.

    Matched on pid, not merely on the file existing: a gateway that was killed
    leaves its ``serve.json`` behind, and adopting that stale port would send
    every restart at a port this run never had.
    """
    import json
    import time

    deadline = time.monotonic() + timeout_s
    pid = getattr(proc, "pid", None)
    while time.monotonic() < deadline:
        if getattr(proc, "poll", lambda: 0)() is not None:
            return None
        try:
            data = json.loads(_state_path().read_text(encoding="utf-8"))
            if int(data["pid"]) == pid:
                return int(data["port"])
        except (OSError, ValueError, KeyError, TypeError):
            pass
        time.sleep(0.25)
    return None


def _supervise(port: int) -> None:
    """Run the page's engine, and keep running it, until it exits cleanly or is stopped.

    A zero exit is a decision, not a fault: ``system.upgrade`` shuts the gateway
    down on purpose after spawning its replacement, and ``--stop`` and a plain
    Ctrl-C do the same. Restarting on those would fight the thing that asked to
    stop, so only a non-zero exit is treated as a death worth undoing.
    """
    import os
    import signal
    import subprocess
    import sys
    import time

    # Python installs no SIGTERM handler, so the default disposition kills the
    # process where it stands and no `finally` unwinds -- which is how
    # `raven web --stop` left `web.json` behind pointing at a dead pid. Raising
    # KeyboardInterrupt turns the signal into the exit path the loop already
    # handles, so the state file is removed by the same code Ctrl-C uses.
    def _on_term(_signum: int, _frame: object) -> None:
        raise KeyboardInterrupt

    with suppress(ValueError):  # not the main thread: nothing to install
        signal.signal(signal.SIGTERM, _on_term)

    delay = 1.0
    fast_failures = 0
    target = port
    proc = None
    group = None
    try:
        # Recorded inside the guard rather than before it. The handler above is
        # armed the moment it is installed, so a SIGTERM arriving between the
        # write and this `try` raised KeyboardInterrupt where no `finally` could
        # see it -- leaving behind the very stale `web.json` this function
        # exists to prevent. `raven web` followed straight away by `--stop` is
        # exactly that timing.
        _, surface = _gateway_launch(port)
        # Before the first state write: a refused launch must not leave a
        # web.json behind for the parent to attach to.
        if surface == "serve":
            _refuse_unusable_launch_dir("raven web")
        _write_web_state(port, surface)
        print(f"raven web: supervising the page's engine on port {port} (pid {os.getpid()})", flush=True)
        while True:
            started = time.monotonic()
            argv, surface = _gateway_launch(target)
            if surface == "serve":
                _refuse_unusable_launch_dir("raven web")
            _write_web_state(target, surface)
            print(_surface_line(surface), flush=True)
            try:
                proc = subprocess.Popen(  # noqa: S603 - see _gateway_launch
                    argv,
                    # A session of its own, so the tree is the gateway's to keep
                    # and this supervisor's to end. Sharing one group, the only
                    # group-wide signal available to the cleanup below is the one
                    # that also reaches this process: `_stop_child` could kill the
                    # gateway's pid and nothing else, and a descendant that
                    # ignores SIGTERM outlived both the stop and `web.json`.
                    start_new_session=(sys.platform != "win32"),
                )
            except OSError as exc:
                print(f"raven web: could not start {surface}: {exc}", flush=True)
                return
            group = _owned_group(proc)
            # The port it asked for is not always the port it got: the first
            # launch probes forward past whatever else holds 18792. Restarting on
            # the preferred port would then bind a different one from the open
            # tab's, so the port it actually bound is what the restart aims at.
            bound = _bound_port_of(proc)
            if bound is not None and bound != target:
                print(f"raven web: the {surface} bound port {bound}", flush=True)
                target = bound
            try:
                code = proc.wait()
            except KeyboardInterrupt:
                return
            ran = time.monotonic() - started
            if code == 0:
                print(f"raven web: the {surface} exited cleanly; not restarting it", flush=True)
                return
            if ran >= _HEALTHY_RUN_S:
                delay, fast_failures = 1.0, 0
            else:
                fast_failures += 1
                delay = min(delay * 2, _RESTART_CEILING_S)
            if fast_failures >= _CRASH_LOOP_GIVE_UP:
                print(
                    f"raven web: the {surface} failed {fast_failures} times without staying up "
                    f"(last exit {code}); giving up. Run `raven {surface}` to see why.",
                    flush=True,
                )
                return
            # Strict from the second attempt on: the browser is pointed at a
            # port, and coming back on a different one strands the open tab just
            # as surely as not coming back at all.
            os.environ["RAVEN_SERVE_PORT_STRICT"] = "1"
            print(
                f"raven web: the {surface} exited {code} after {ran:.1f}s; restarting in {delay:.0f}s",
                flush=True,
            )
            try:
                time.sleep(delay)
            except KeyboardInterrupt:
                return
    except KeyboardInterrupt:
        # The stop can land anywhere in the loop, not only in the two waits
        # above: learning the bound port polls for up to fifteen seconds after
        # every launch, and `raven web` followed by `--stop` lands right there.
        return
    finally:
        # A second SIGTERM would raise out of this block half done, and the
        # `raven web --stop` that sent the first one also signals the gateway;
        # from here on the only signal that ends this process is SIGKILL.
        with suppress(ValueError):
            signal.signal(signal.SIGTERM, signal.SIG_IGN)
        _stop_child(proc, group)
        # Only now: `web.json` is how the next `raven web` knows a supervisor is
        # up, so removing it while the gateway still held the lock is what let a
        # second supervisor start beside it -- one whose gateway could only come
        # up on `serve`, with no channels.
        _web_state_path().unlink(missing_ok=True)
        sys.stdout.flush()


def _owned_group(proc: object) -> Optional[int]:
    """The process group ``proc`` leads, read while it is certainly alive.

    Read at spawn rather than at stop: the stop has to reach this group after
    the gateway itself has exited and been reaped, when its pid no longer says
    which group it led. ``None`` where there are no groups, and for a group the
    child does not lead or that is this process's own -- signalling either would
    reach somebody else's processes, the supervisor's included.
    """
    import os
    import sys

    if sys.platform == "win32":  # pragma: no cover - no process groups
        return None
    pid = getattr(proc, "pid", None)
    if not isinstance(pid, int) or pid <= 0:
        return None
    try:
        group = os.getpgid(pid)
    except OSError:
        return None
    return group if group == pid and group != os.getpgrp() else None


def _group_gone(group: int, deadline: float) -> bool:
    """Whether every process in ``group`` is gone by ``deadline``."""
    import os
    import time

    while True:
        try:
            os.killpg(group, 0)
        except ProcessLookupError:
            return True
        except OSError:
            return False
        if time.monotonic() >= deadline:
            return False
        time.sleep(_STOP_POLL_S)


def _stop_child(proc: object, group: Optional[int] = None) -> None:
    """End the gateway this supervisor started and everything in its group.

    The gateway leads a session of its own (see the ``Popen`` in
    ``_supervise``), and anything it started without one is in that group with
    it. So the gateway exiting is not the end of the stop: a descendant that
    ignored SIGTERM outlives a gateway that honoured it, holding the port or
    the lock after ``web.json`` is gone and the stop reported a success. The
    group is settled on every path. A gateway killed here is killed with its
    group in one SIGKILL, and the group is then waited out. A gateway that
    stopped here or was already gone leaves its group SIGTERM first, then
    SIGKILL once ``_CHILD_STOP_S`` from the start of the stop has run out -- a
    single budget for the gateway and its group together, so the whole stop
    fits inside the wait ``--stop`` gives the supervisor.
    """
    import os
    import signal
    import subprocess
    import time

    deadline = time.monotonic() + _CHILD_STOP_S
    if proc is not None and getattr(proc, "poll", lambda: 0)() is None:
        with suppress(OSError):
            proc.terminate()  # type: ignore[attr-defined]
        try:
            proc.wait(timeout=_CHILD_STOP_S)  # type: ignore[attr-defined]
        except subprocess.TimeoutExpired:
            print(f"raven web: the gateway ignored SIGTERM for {_CHILD_STOP_S:.0f}s; killing it", flush=True)
            if group is not None:
                with suppress(OSError):
                    os.killpg(group, signal.SIGKILL)
            else:
                with suppress(OSError):
                    proc.kill()  # type: ignore[attr-defined]
            with suppress(subprocess.TimeoutExpired):
                proc.wait(timeout=_KILL_WAIT_S)  # type: ignore[attr-defined]
            if group is not None:
                # The group is already SIGKILLed, and the budget spent. A member
                # the gateway orphaned stays in the group until init reaps it, so
                # it gets the kill wait rather than a SIGTERM round with none.
                _group_gone(group, time.monotonic() + _KILL_WAIT_S)
                return
    if group is None:
        return
    try:
        os.killpg(group, signal.SIGTERM)
    except OSError:
        return
    if _group_gone(group, deadline):
        return
    print("raven web: the gateway's own processes ignored SIGTERM; killing them", flush=True)
    with suppress(OSError):
        os.killpg(group, signal.SIGKILL)
    _group_gone(group, time.monotonic() + _KILL_WAIT_S)


_STOP_WAIT_S = 20.0
"""How long ``--stop`` waits for a signalled process to actually be gone.

Per signalled process, not per command: the supervisor and the gateway are
stopped in sequence, so a stop that has to wait out both can take twice this.
Generous on purpose. Exceeding it means a process ignored SIGTERM, which is a
thing to report rather than to paper over with a longer sleep; the cost of
waiting is paid only when something is genuinely wedged."""

_STOP_POLL_S = 0.05

_KILL_WAIT_S = 5.0
"""How long ``--stop`` waits after SIGKILL before calling a process unkillable.

SIGKILL cannot be caught or ignored, so this only has to cover the kernel
reaping the group; a process still there after it is stuck in the kernel, which
no signal fixes and a relaunch must not paper over."""

_CHILD_STOP_S = 15.0
"""How long a stopping supervisor gives its gateway before killing it.

Shorter than ``_STOP_WAIT_S`` on purpose: the supervisor finishes stopping its
own child, and removes ``web.json`` only after that child is gone, inside the
wait ``--stop`` gives the supervisor. The other way round, ``--stop`` would
escalate against a supervisor that was about to finish cleanly."""


def _await_exit(pid: int, timeout_s: float) -> bool:
    """Whether ``pid`` is gone within ``timeout_s`` seconds from now.

    A duration, and the deadline derived from it here, so that two waits cannot
    share one: the caller signals the supervisor and the gateway in sequence, so
    a single stamp handed to both charges the second for however long the first
    took -- down to no wait at all -- while the failure it prints still names the
    whole budget.
    """
    import time

    deadline = time.monotonic() + timeout_s
    while _pid_alive(pid):
        if time.monotonic() >= deadline:
            return False
        time.sleep(_STOP_POLL_S)
    return True


def _force_kill(pid: int) -> None:
    """SIGKILL ``pid``, and its whole process group when it leads one.

    The group is what makes this a stop rather than an orphaning: the supervisor
    runs in a session of its own (``_spawn_supervisor``), so its pid is its
    group's id, and the gateway it starts -- with whatever that gateway started
    without a session of its own -- is in the group. Killing the supervisor's pid
    alone would leave the gateway holding the lock with nothing supervising it.

    Only a group the target leads, and never the caller's own: a gateway run
    from a terminal is in that shell's job group, and signalling the group of a
    process that does not lead one signals whatever else the shell put there.
    """
    import os
    import signal
    import sys

    if sys.platform == "win32":  # pragma: no cover - no process groups, no SIGKILL
        os.kill(pid, signal.SIGTERM)
        return
    try:
        group = os.getpgid(pid)
    except OSError:
        group = None
    if group == pid and group != os.getpgrp():
        os.killpg(group, signal.SIGKILL)
    else:
        os.kill(pid, signal.SIGKILL)


def _stop_one(label: str, pid: int, unresponsive: list[str]) -> None:
    """SIGTERM, wait out the grace, then SIGKILL the group and wait again.

    ``unresponsive`` collects what outlived both, which is reported by the
    caller: at that point a relaunch would land beside a live gateway.
    """
    import os
    import signal

    os.kill(pid, signal.SIGTERM)
    if _await_exit(pid, _STOP_WAIT_S):
        return
    typer.echo(f"{label} (pid {pid}) still running after {_STOP_WAIT_S:.0f}s; killing its process group")
    try:
        _force_kill(pid)
    except ProcessLookupError:
        return
    if not _await_exit(pid, _KILL_WAIT_S):
        unresponsive.append(f"{label} (pid {pid})")


def _stop_resident() -> bool:
    """Stop the supervisor and the gateway it keeps up. True if anything stopped.

    Refused or incomplete stops raise an error even if the other process stopped.

    The supervisor goes first, and by SIGTERM rather than SIGKILL, so its
    ``finally`` removes ``web.json``. Killing the gateway first would only prove
    the supervisor works.

    Each signal is then waited out rather than fired and forgotten, because a
    signal delivered is not a process gone and the difference is visible to the
    very next command. The gateway's lock is an ``flock`` the kernel holds until
    that process exits, and ``_gateway_launch`` reads that lock to choose between
    ``gateway`` and ``serve``. A caller that stops and relaunches back to back --
    ``raven web --stop && raven web --foreground``, which is what install.sh
    runs -- would otherwise read the lock of the process it just signalled, come
    up on ``serve``, and serve the page from an engine with no ``ChannelManager``
    for the whole session: no adapter to start, no sign-in code mintable, every
    enabled entrance reading "state unknown". Waiting on the pid is what settles
    it, and it settles the lock too, since the kernel drops the ``flock`` when
    the holder dies.

    Waiting for the supervisor before signalling the gateway also replaces a
    0.4s guess at how long it takes to stop restarting things.

    A process that outlives its grace is killed with its process group
    (``_stop_one``) rather than reported and left: the gateway ignores a second
    SIGTERM once its teardown has begun, so a stop that only reports leaves the
    wedged gateway holding the lock, and the next ``raven web`` starts a second
    supervisor whose gateway can only come up on ``serve``, without channels.
    A ``web.json`` the killed supervisor could not remove is removed here, once
    its pid is gone.
    """
    stopped = False
    unresponsive: list[str] = []
    failed: list[str] = []

    supervisor = _read_web_state()
    if supervisor is not None and not _may_signal("supervisor", supervisor):
        failed.append(f"supervisor (pid {supervisor})")
        supervisor = None
    if supervisor is not None:
        try:
            _stop_one("supervisor", supervisor, unresponsive)
            stopped = True
        except ProcessLookupError:
            # Gone is stopped: the process exited between the read and the
            # signal. What this stop cannot honestly claim is an OSError --
            # a live pid it was not allowed to touch is still running.
            stopped = True
        except OSError as exc:
            typer.echo(f"warning: could not stop the supervisor (pid {supervisor}): {exc}")
            failed.append(f"supervisor (pid {supervisor})")
        if not _pid_alive(supervisor):
            _web_state_path().unlink(missing_ok=True)

    gateway = _read_serve_pid()
    if gateway is not None and gateway != supervisor:
        if not _may_signal("gateway", gateway):
            failed.append(f"gateway (pid {gateway})")
        else:
            try:
                _stop_one("gateway", gateway, unresponsive)
                stopped = True
            except ProcessLookupError:
                stopped = True
            except OSError as exc:
                typer.echo(f"warning: could not stop the gateway (pid {gateway}): {exc}")
                failed.append(f"gateway (pid {gateway})")
    if not stopped and not unresponsive:
        # The stop signalled nothing, so the only honest "done" left to offer
        # is clearing a leftover neither the lock nor the liveness probe will
        # vouch for; a record that might still be somebody's gateway stays.
        recorded = _recorded_serve_pid()
        if recorded is not None and _live_gateway_pid() is None and not _pid_alive(recorded):
            _state_path().unlink(missing_ok=True)

    if unresponsive:
        # Reported, not swallowed: a relaunch from here lands on `serve` and the
        # page comes up without channels, which is worse than refusing to start.
        typer.echo(f"error: still running after SIGKILL: {', '.join(unresponsive)}")
    if failed:
        typer.echo(f"error: raven web not fully stopped: {', '.join(failed)}; resolve the warnings before restarting")
    if unresponsive or failed:
        raise typer.Exit(1)
    return stopped


def _may_signal(label: str, pid: int) -> bool:
    """State readers retain an uncertain identity; stopping requires proof."""
    if _recorded_is_ours(pid) is True:
        return True
    record = _web_state_path() if label == "supervisor" else _state_path()
    typer.echo(
        f"warning: not stopping the {label} (pid {pid}): its identity could not be confirmed; its record is kept. "
        f"Restore process access, or after confirming the record is stale, remove {record} and retry. "
        "Do not signal an unverified PID."
    )
    return False


def _recorded_serve_pid() -> Optional[int]:
    """The bare pid the state file names, with no claim made about it."""
    import json

    try:
        pid = int(json.loads(_state_path().read_text(encoding="utf-8"))["pid"])
    except (OSError, ValueError, KeyError, TypeError):
        return None
    return pid if pid > 0 else None


def _read_serve_pid() -> Optional[int]:
    """The live recorded pid unless its identity is proven to be foreign.

    Alive was never the question -- a pid the kernel has since handed to
    somebody else answers that exactly as a live gateway does, and reading
    either as "our gateway" is what refused every ``raven web`` and signed the
    stop of an unrelated process. What makes the record ours is decidable:
    the instance lock for a page-hosting gateway, the command line for
    anything that keeps the module shape. A record proven to name a foreign
    process is said once and removed. An unreadable identity keeps its record
    and continues to prevent a second engine from starting beside it.
    """
    pid = _recorded_serve_pid()
    if pid is None or not _pid_alive(pid):
        return None
    if _recorded_is_ours(pid) is False:
        _drop_stale_serve_state(pid)
        return None
    return pid


_ATTACH_PATIENCE_S = 150.0
"""Ceiling on the wait for a gateway that is starting for the first time.

A fresh install has to byte-compile its whole dependency set before the
gateway can bind, which is minutes of work on a cold cache -- measured at 28s
here, against a window that used to be 25s. Giving up three seconds early told
the first-run reader "the gateway did not come up" about a gateway that was
seconds from listening, and left them with a supervisor they did not know was
running. The ceiling is generous because the wait already ends the moment the
gateway answers, and because the alternative failure is far more expensive to
diagnose than a longer wait is to sit through.
"""

_ATTACH_SLOW_NOTICE_S = 8.0
"""When to admit out loud that this is taking a while."""


def _await_attach(
    timeout_s: float = _ATTACH_PATIENCE_S,
    *,
    gone: Optional[Callable[[], bool]] = None,
    err: bool = False,
) -> Optional[str]:
    """Poll until the freshly started gateway answers, then mint an auth URL.

    Polls the recorded state each time rather than reading it once: the port is
    not known until the gateway has bound one and written it down, and on a
    contended port that is not the port that was asked for.

    The wait is abandoned as soon as whatever was supposed to bring the page up
    is known to be gone: nothing is coming, and a process that already exited
    will not start a gateway by being waited on. Two callers, two ways to know:

    - supervised: ``web.json``, and only once the supervisor has been SEEN alive.
      It records its own pid after it starts, so reading its absence too early
      would abandon the wait on a supervisor that simply has not written itself
      down yet.
    - foreground (``gone``): the child's own exit. There is no supervisor state
      to watch there, so without this the wait sat out its full ceiling on a
      child that had already died -- two minutes and a half of a terminal that
      had printed the error and then said nothing.

    ``err`` sends the slow notice to stderr, where it belongs when stdout is a
    machine-read URL (``--print-url``).
    """
    import time

    started = time.monotonic()
    deadline = started + timeout_s
    said_slow = False
    seen_supervisor = False
    while time.monotonic() < deadline:
        target = _read_serve_state()
        if target is not None:
            port, token, _pid, boot_id = target
            try:
                url = asyncio.run(_attach(port, token, boot_id))
            except PermissionError:
                raise
            if url is not None:
                return url
        if gone is not None:
            if gone():
                return None
        elif _read_web_state() is not None:
            seen_supervisor = True
        elif seen_supervisor:
            return None
        if not said_slow and time.monotonic() - started > _ATTACH_SLOW_NOTICE_S:
            typer.echo(
                "still starting (a first run compiles its dependencies; this can take a minute)...",
                err=err,
            )
            said_slow = True
        time.sleep(0.3)
    return None


async def _verify_web_dev(key: bytes) -> str | None:
    """Check that the loopback origin is running Vite for this Raven session."""
    import aiohttp

    challenge = secrets.token_hex(16)
    timeout = aiohttp.ClientTimeout(total=2)
    try:
        async with aiohttp.ClientSession(timeout=timeout) as session:
            async with session.get(
                f"{_WEB_DEV_ORIGIN}/__raven_dev_proof?{challenge}", allow_redirects=False
            ) as response:
                proof = response.headers.get("X-Raven-Dev-Proof", "")
                instance = response.headers.get("X-Raven-Dev-Instance", "")
                if response.status != 204 or len(instance) != 32 or not all(c in "0123456789abcdef" for c in instance):
                    return None
                expected = hmac.digest(key, f"v:{instance}:{challenge}".encode(), "sha256").hex()
                return instance if proof.isascii() and hmac.compare_digest(proof, expected) else None
    except (aiohttp.ClientError, asyncio.TimeoutError):
        return None


def _web_dev(*, print_url: bool = False) -> None:
    """``raven web-dev`` -- the page from source, against the gateway already up.

    Vite serves ``src/page.html`` with the stylesheet and the module entry
    spliced into build.py's two markers, and proxies backend routes to the
    gateway this command resolves. The browser redeems the
    one-time nonce at the dev origin so the gateway sets that port's session
    cookie.

    Nothing here builds: the dist page is the artifact, and this is a developer
    path over the same source. It holds the terminal, because a dev server is
    something you watch and stop with Ctrl-C, not a resident service.
    """
    if not (_UI_DIR / "package.json").exists():
        typer.echo(f"error: no ui-web source tree at {_UI_DIR}; web-dev needs the repository checkout", err=print_url)
        raise typer.Exit(1)

    target = _read_serve_state()
    if target is None:
        typer.echo(
            "error: no gateway is running. `raven web-dev` proxies the page's "
            "backend routes to a live `raven serve`, so start one first: `raven web`.",
            err=print_url,
        )
        raise typer.Exit(1)

    port, token, _pid, boot_id = target
    if not boot_id:
        typer.echo("error: restart the Raven gateway before running `raven web-dev`", err=True)
        raise typer.Exit(1)
    from raven.rpc.transports.ws import dev_proof_key

    proof_key = dev_proof_key(token)
    if print_url:
        instance = asyncio.run(_verify_web_dev(proof_key))
        if instance is None:
            typer.echo("error: start `raven web-dev` for this gateway before requesting a sign-in link", err=True)
            raise typer.Exit(1)
        try:
            attached = asyncio.run(_attach(port, token, boot_id, _retry=False, dev_instance=instance))
        except (_AttachRefusedError, PermissionError) as exc:
            typer.echo(f"error: {exc}", err=True)
            raise typer.Exit(1) from None
        if attached is None:
            typer.echo(f"error: the Raven gateway on port {port} did not answer", err=True)
            raise typer.Exit(1)
        typer.echo(f"{_WEB_DEV_ORIGIN}/auth#{attached.partition('#')[2]}")
        return

    npm = shutil.which("npm")
    if npm is None:
        typer.echo("error: npm is not on PATH; web-dev runs ui-web's Vite dev server")
        raise typer.Exit(1)

    if not (_UI_DIR / "node_modules").exists():
        typer.echo(f"installing ui-web's dependencies first (npm ci in {_UI_DIR})...")
        try:
            subprocess.run([npm, "ci"], cwd=_UI_DIR, check=True)  # noqa: S603 - npm from PATH
        except subprocess.CalledProcessError as exc:
            typer.echo(f"error: npm ci failed with exit code {exc.returncode}")
            raise typer.Exit(1) from None

    typer.echo(f"dev page on {_WEB_DEV_ORIGIN}/, proxying to the gateway on port {port}")
    typer.echo("Once Vite is ready, run `raven web-dev --print-url` for a sign-in link.")
    typer.echo("Ctrl-C stops it. Nothing is written to dist; rebuild for `raven web` as usual.")
    try:
        subprocess.run(  # noqa: S603 - npm from PATH
            [npm, "run", "dev"],
            cwd=_UI_DIR,
            check=True,
            env={
                **os.environ,
                "RAVEN_WEB_DEV_GATEWAY_PORT": str(port),
                "RAVEN_WEB_DEV_BOOT_ID": boot_id,
                "RAVEN_WEB_DEV_PROOF_KEY": proof_key.hex(),
            },
        )
    except KeyboardInterrupt:
        pass
    except subprocess.CalledProcessError as exc:
        raise typer.Exit(exc.returncode or 1) from None


def _web(
    port: int,
    *,
    foreground: bool = False,
    stop: bool = False,
    supervise: bool = False,
    print_url: bool = False,
) -> None:
    """``raven web`` -- open the page against a gateway that stays up.

    ``print_url`` is the desktop shell's mode: make sure the gateway is up, print
    the one-time sign-in URL on stdout, and open nothing. Everything else the
    command has to say goes to stderr, so stdout is the URL and only the URL.
    """

    def say(message: str) -> None:
        typer.echo(message, err=print_url)

    if print_url and (stop or foreground or supervise):
        typer.echo(
            "error: --print-url cannot be combined with --stop, --foreground or --supervise",
            err=True,
        )
        raise typer.Exit(2)

    if stop:
        if _stop_resident():
            typer.echo("raven web stopped")
        else:
            typer.echo("nothing to stop; no resident gateway is recorded as running")
        return

    if resolve_ui_dist() is None:
        say("No page is built. Run `make build`, or install raven from a release wheel.")
        raise typer.Exit(1)

    if supervise:
        _supervise(port)
        return

    try:
        url = _attached_url()
    except PermissionError as exc:
        say(f"error: {exc}; stop it and run `raven web` again")
        raise typer.Exit(1) from None

    if url is not None:
        if print_url:
            typer.echo(url)
            return
        say(f"attaching to the engine already running: {url.split('/auth#')[0]}")
        _open(url)
        return

    if foreground:
        # No supervisor and no detachment: the point of --foreground is to see
        # the gateway's own output and to have Ctrl-C mean what it says.
        #
        # Through the same child the supervisor runs, not an in-process serve.
        # Building the standalone stack here left --foreground on the one engine
        # that has no ChannelManager, so the page it opened was the inert
        # entrances page this change exists to fix -- with the fix applying only
        # to the detached path, which is not the one anybody debugging uses.
        _run_foreground(port)
        return

    # A supervisor with no gateway answering means the gateway is between
    # restarts, so waiting is the right move -- starting a second supervisor
    # would leave two racing to own the same port.
    if _read_web_state() is None:
        # No supervisor, yet the process that last wrote serve.json is alive and
        # did not answer the attach above: a gateway wedged or still tearing
        # down, holding the lock. A supervisor started beside it can only run
        # `serve`, the engine with no channels -- the second supervisor this
        # refusal exists to prevent. `--stop` kills it; this does not guess.
        lingering = _read_serve_pid()
        if lingering is not None:
            if _recorded_is_ours(lingering) is None:
                say(
                    f"error: the recorded gateway (pid {lingering}) is alive but its identity cannot be read; "
                    f"restore process access, or after confirming the record is stale, remove {_state_path()} "
                    "and retry. Do not signal an unverified PID."
                )
                raise typer.Exit(1)
            say(
                f"error: a gateway (pid {lingering}) is still running but not answering; "
                "run `raven web --stop`, then `raven web`"
            )
            raise typer.Exit(1)
        # The same directory check the supervisor will make, made here first.
        # The supervisor's refusal is written and then removed inside the few
        # milliseconds before the first poll, so the wait below would otherwise
        # sit out its whole patience on a decision already taken -- and the
        # reason would be on disk only. Anything other than serve is not this
        # check's business: the gateway runs on the channel's directories.
        _, surface = _gateway_launch(port)
        if surface == "serve":
            _refuse_unusable_launch_dir("raven web")
        _spawn_supervisor(port)
    try:
        url = _await_attach(err=True) if print_url else _await_attach()
    except PermissionError as exc:
        say(f"error: {exc}; run `raven web --stop`, then `raven web`")
        raise typer.Exit(1) from None
    if url is None:
        say(f"the gateway did not come up; see {_web_log_path()}")
        raise typer.Exit(1)
    if print_url:
        typer.echo(url)
        return
    surface = _read_web_surface()
    if surface is not None:
        say(_surface_line(surface))
    say(f"raven is running at {url.split('/auth#')[0]} (stop it with `raven web --stop`)")
    _open(url)


def _run_foreground(port: int) -> None:
    """Hold the terminal while the page's own child engine runs.

    Foreground semantics are the child's, and they survive being a child: its
    output is this terminal's (stdio is inherited, not piped), and Ctrl-C reaches
    it because it shares this process group. What this function adds is the
    browser, opened once the child has bound a port and written it down -- the
    same wait `raven web` does for a supervised one.
    """
    import subprocess

    _refuse_incomplete_install()
    argv, surface = _gateway_launch(port)
    if surface == "serve":
        _refuse_unusable_launch_dir("raven web")
    typer.echo(_surface_line(surface))
    try:
        proc = subprocess.Popen(argv)  # noqa: S603 - see _gateway_launch
    except OSError as exc:
        typer.echo(f"could not start the engine: {exc}")
        raise typer.Exit(1) from None
    try:
        # Watches the child, because there is no supervisor state to watch: a
        # child that dies before writing serve.json -- a lost lock race, a config
        # it cannot load, an import that fails -- otherwise left this wait to sit
        # out its whole ceiling with the error already on screen.
        url = _await_attach(gone=lambda: proc.poll() is not None)
        if url is None and proc.poll() is None:
            typer.echo("the engine did not come up")
        elif url is not None:
            _open(url)
        proc.wait()
    except KeyboardInterrupt:
        # The signal already reached the child; waiting is how this process
        # outlives it long enough to not orphan it.
        with suppress(KeyboardInterrupt):
            proc.wait()
        typer.echo("raven web stopped")
    if proc.returncode:
        raise typer.Exit(proc.returncode)


def _open(url: str) -> None:
    """Print the sign-in link, then hand it to a browser.

    Printed every time, because ``webbrowser.open`` answers True whenever it ran
    something: VS Code's ``browser.sh`` exits 0 whatever happened, and a machine
    with no display hands the URL to a console browser that has no JavaScript
    and so never redeems it. Printed first, because a console browser holds the
    terminal until it is quit.
    """
    typer.echo(f"sign in with this link (it works once): {url}")
    if not webbrowser.open(url):
        typer.echo("could not open a browser automatically; open the link above")


def register(app: typer.Typer) -> None:
    # Two verbs, and the second is not another way to be running -- it is how you
    # avoid being run twice. `serve` is the gateway: it starts an engine and holds
    # the terminal, which is what a launchd job or a second machine's client
    # wants. `web` is the page: it attaches to the engine already running when
    # there is one, and only starts an engine when there is not.
    @app.command("serve")
    def serve(
        port: int = typer.Option(18792, "--port", help="Preferred port; probes forward if taken."),
        open_browser: bool = typer.Option(False, "--open", help="Open the served page in a browser."),
    ) -> None:
        """Run the headless Raven gateway (WebSocket RPC, plus a page when one is built)."""
        # A `raven gateway` with the page mounted is already this engine, and
        # a second engine on the same agent home would race it over the same
        # sessions and the same store. Attach instead of starting; anything
        # short of a live, ours, pid-matched page falls through to a normal
        # standalone start.
        hosted = _gateway_hosted_page()
        if hosted is not None:
            try:
                url = asyncio.run(_attach(*hosted))
            except PermissionError as exc:
                typer.echo(f"error: {exc}; stop the gateway or remove {_state_path()}, then retry")
                raise typer.Exit(1) from None
            if url is not None:
                base = url.split("/auth#")[0]
                typer.echo(f"the running raven gateway already hosts the page at {base}; not starting a second engine")
                if open_browser:
                    _open(url)
                return
        _run(port, open_browser)

    @app.command("web")
    def web(
        port: int = typer.Option(
            18792,
            "--port",
            help="Port to start on when nothing is running. A gateway already up keeps its own port.",
        ),
        stop: bool = typer.Option(False, "--stop", help="Stop the resident gateway and its supervisor."),
        foreground: bool = typer.Option(
            False,
            "--foreground",
            help="Hold the terminal instead of leaving a resident gateway (no restart on failure).",
        ),
        print_url: bool = typer.Option(
            False,
            "--print-url",
            help="Print the one-time sign-in URL on stdout and open nothing (for the native desktop app).",
        ),
        print_persistent_url: bool = typer.Option(
            False,
            "--print-persistent-url",
            help="Print a reusable sign-in link for a running gateway started with a fixed RAVEN_SERVE_TOKEN. Keep it private.",
        ),
        supervise: bool = typer.Option(
            False,
            "--supervise",
            hidden=True,
            help="Internal: be the supervisor. `raven web` starts this for you, detached.",
        ),
    ) -> None:
        """Open Raven in a browser, on a gateway that stays up after you close the terminal."""
        if print_persistent_url:
            if stop or foreground or supervise or print_url:
                typer.echo("error: --print-persistent-url cannot be combined with another web mode", err=True)
                raise typer.Exit(2)
            _print_persistent_url()
            return
        _web(port, foreground=foreground, stop=stop, supervise=supervise, print_url=print_url)

    @app.command("web-dev")
    def web_dev(
        print_url: bool = typer.Option(False, "--print-url", help="Print a fresh sign-in URL for the dev page."),
    ) -> None:
        """Serve the page from ui-web/src through Vite, against the gateway already running.

        Its own command rather than an option on `web`: `--dev` is a name the
        page commands gave up on purpose (#948), and `web`'s options are all
        about the resident gateway this one does not start.
        """
        _web_dev(print_url=print_url)


__all__ = ["SERVE", "register", "resolve_ui_dist"]
