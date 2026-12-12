"""`system.*` RPC handlers — handshake, ping, version.

These handlers are invoked by the dispatcher with a plain `params: dict` and
must return a plain `result: dict`. Validation uses Pydantic v2 models from
`raven/rpc/models.py` when available; otherwise we inline a lightweight
semver guard so the dispatcher can be tested standalone.
"""

from __future__ import annotations

import importlib.metadata as _md
import os
import re
import shlex
import sys
import time
from pathlib import Path
from typing import TYPE_CHECKING, Any

from loguru import logger

from raven.rpc import LOCAL_CHANNEL
from raven.rpc.connection import TASK_BOARD_DELTA_CAPABILITY, declare_task_board_delta
from raven.rpc.errors import ConfigValidationError
from raven.rpc.folder_dialog import folder_dialog_available
from raven.trajectory import policy as trajectory_policy

if TYPE_CHECKING:
    from raven.rpc.dispatcher import Dispatcher


# ----------------------------------------------------------------------------
# Versioning
# ----------------------------------------------------------------------------
# server_version: the IPC bridge protocol implementation version. Bumped when
#   we ship a new wire-compatible release.
# schema_version: matches OpenRPC `info.version` in `rpc-schema/openrpc.json`.
# raven_version: the raven package version (from installed metadata).
SERVER_VERSION = "0.1.0"
SCHEMA_VERSION = "0.1.0"
SERVER_CAPABILITIES = [
    "jsonrpc-2.0",
    "subscriptions",
    "cli-dispatch",
    "model.options.selection_only",
    TASK_BOARD_DELTA_CAPABILITY,
]
# Announced while the trajectory policy is on, which it is by default. A page
# reads the announcement at the handshake only, so one that does not see it
# there has nothing to ask the trajectory surface and never polls it.
TRAJECTORY_CAPABILITY = "trajectory-v1"
# Announced while a bug report receiver is configured and its URL is valid, so
# the page offers "Report a problem" only where an upload can go somewhere.
BUGREPORT_CAPABILITY = "bugreport-v1"
# Announced while this host has a folder dialog to open (`fs.pick_dir`), so the
# page offers that dialog only where one can come up and walks the gateway's
# folders in the page everywhere else. A Windows host never announces it: its
# dialog opens behind the browser (raven.rpc.folder_dialog).
FOLDER_DIALOG_CAPABILITY = "folder-dialog-v1"
_bugreport_url_warned = False

# Lenient semver: <major>.<minor>.<patch> with optional `-prerelease` / `+build`.
_SEMVER_RE = re.compile(r"^\d+\.\d+\.\d+(?:-[0-9A-Za-z.-]+)?(?:\+[0-9A-Za-z.-]+)?$")


def _raven_version() -> str:
    try:
        return _md.version("raven")
    except _md.PackageNotFoundError:
        # Editable install in CI may not register metadata; fall back to a
        # well-known sentinel rather than crashing the handshake.
        return "0.0.0+unknown"


# ----------------------------------------------------------------------------
# Handlers
# ----------------------------------------------------------------------------


async def system_hello(params: dict, *, channel: str = LOCAL_CHANNEL) -> dict:
    """`system.hello` — initial handshake. Validates client_version semver.

    Spec: §3.7 `system.hello` — errors -32011 if client_version invalid.

    ``channel`` is the routing tag this dispatcher's turns run on, and the prefix
    of the default session key handed back here. It must match the
    ``default_channel`` given to ``register_turn_methods`` on the same
    dispatcher: a client is told one thing at handshake and its turns run on the
    other, and nothing else in the process notices.

    ``surface`` (optional) names the front end behind this connection -- the
    vocabulary the trace layer already uses (``"tui"``, ``"page"``, ``"shell"``).
    It is recorded on the connection's own state, never process-wide: one
    gateway serves the page, the shell, and relayed terminals at once, and each
    connection's turns must carry its own name. Declaring changes no session
    key -- the page and the terminal keep sharing the ``tui`` pool.
    """
    client_version = params.get("client_version")
    if not isinstance(client_version, str) or not client_version:
        raise ConfigValidationError(
            "client_version is required",
            data={"field": "client_version", "reason": "missing"},
        )
    if not _SEMVER_RE.match(client_version):
        raise ConfigValidationError(
            f"client_version '{client_version}' is not a valid semver",
            data={"field": "client_version", "value": client_version},
        )

    surface = params.get("surface")
    if surface is not None:
        from raven.rpc.connection import SURFACE_RE, declare_surface

        if not isinstance(surface, str) or not SURFACE_RE.match(surface):
            raise ConfigValidationError(
                "surface must be a short lowercase token (e.g. 'tui', 'page', 'shell')",
                data={"field": "surface", "value": surface},
            )
        declare_surface(surface)

    client_capabilities = params.get("client_capabilities", []) or []
    declare_task_board_delta(
        isinstance(client_capabilities, list) and TASK_BOARD_DELTA_CAPABILITY in client_capabilities
    )
    # pid distinguishes concurrent `raven tui` processes sharing one log file.
    logger.info(
        "rpc: handshake — pid={} client_version={} client_capabilities={} surface={}",
        os.getpid(),
        client_version,
        client_capabilities,
        surface,
    )
    return {
        "server_version": SERVER_VERSION,
        "server_capabilities": server_capabilities(),
        "session": {
            "default_channel": channel,
            "default_session_key": f"{channel}:default",
        },
        # The host's OS family, not the client's: reveal-in-file-manager runs
        # where the gateway runs, so the wording has to match that machine.
        "platform": "mac" if sys.platform == "darwin" else "windows" if sys.platform.startswith("win") else "linux",
    }


def server_capabilities() -> list[str]:
    capabilities = list(SERVER_CAPABILITIES)
    if trajectory_policy.current().enabled():
        capabilities.append(TRAJECTORY_CAPABILITY)
    if bug_report_receiver_configured():
        capabilities.append(BUGREPORT_CAPABILITY)
    if folder_dialog_available():
        capabilities.append(FOLDER_DIALOG_CAPABILITY)
    return capabilities


def bug_report_receiver_configured() -> bool:
    """A non-empty, valid upload URL; an invalid one is logged once per process."""
    global _bugreport_url_warned
    from raven.trajectory.upload import UploadConfigError, resolve_upload_url

    try:
        return bool(resolve_upload_url())
    except UploadConfigError as exc:
        if not _bugreport_url_warned:
            _bugreport_url_warned = True
            logger.warning("bug reports are off: {}", exc)
        return False


async def system_ping(params: dict) -> dict:
    """`system.ping` — RTT probe. Returns server timestamp in ms."""
    return {
        "pong": True,
        "server_time_ms": int(time.time() * 1000),
    }


#: The tail is read from the end of the file, never the whole file: a sink that
#: has grown past its rotation size is not re-read in full to answer a
#: twenty-line request, and no client can make this read proportional to the
#: log's size.
_LOG_TAIL_MAX_BYTES = 256 * 1024


def _tail_text(path: Path, limit: int) -> str:
    """The last ``limit`` lines of ``path``, read from the end; empty when unreadable."""
    try:
        with path.open("rb") as fh:
            fh.seek(0, os.SEEK_END)
            size = fh.tell()
            window_start = max(0, size - _LOG_TAIL_MAX_BYTES)
            fh.seek(window_start)
            data = fh.read()
    except OSError:
        return ""
    lines = data.decode("utf-8", errors="replace").splitlines()
    if window_start > 0 and lines:
        # The window's first line is cut mid-line unless it began exactly on a
        # newline; dropping it keeps a fragment from reading as a whole line.
        lines = lines[1:]
    return "\n".join(lines[-limit:])


async def system_logs(params: dict) -> dict:
    """`system.logs` — the tail of this host's own runtime log file.

    The surface that asks is the TUI's ``/logs``, which once paged a placeholder
    because the in-process-RPC path has no child-process stdout to tail. The
    records it wants are the ones loguru already writes, so this answers from
    the file this process's sink writes (``get_log_file``) rather than from a
    name guessed here: an embedded ``raven tui`` answers from ``tui.log``,
    while the gateway a TUI attaches to answers from ``gateway.log``, where its
    engine's records are -- the attached TUI's own ``tui.log`` holds only the
    relay's. The path stays on the Python side, under ``get_logs_dir``, which
    already follows ``--config`` instances, rather than in each client's
    expansion of ``RAVEN_HOME``.

    A host that logs to no file, or whose file does not exist yet, answers
    empty text rather than an error: the caller already has an honest line for
    "nothing to show".
    """
    import asyncio

    from raven.config.paths import get_log_file

    raw = params.get("lines", 20)
    if isinstance(raw, bool) or not isinstance(raw, int):
        raise ConfigValidationError(
            "lines must be an integer",
            data={"field": "lines", "reason": "wrong_type"},
        )
    limit = min(80, max(1, raw))
    log_path = get_log_file()
    if log_path is None:
        return {"path": "", "text": ""}
    text = await asyncio.to_thread(_tail_text, log_path, limit)
    return {"path": str(log_path), "text": text}


def _cached_update() -> tuple[bool, str] | None:
    """`(available, latest_version)` from the update-check cache, or None.

    Reads the same cache the TUI status bar reads, and stays silent under the
    same conditions (opted out, no cache yet, install that cannot self-upgrade).
    """
    try:
        from raven.updates.update_notice import read_cache, update_notice

        if update_notice(_raven_version()) is None:
            return None
        cache = read_cache() or {}
        latest = cache.get("latest_version")
        return (True, latest) if isinstance(latest, str) else None
    except Exception:
        return None


async def _announce_update(send_frame: Any, latest: str) -> None:
    """Push ``system.update_available`` to every client ``send_frame`` reaches.

    The same notification ``serve_commands._announce_updates`` sends on its poll,
    frame for frame, because it is the same fact arriving by a different route.
    """
    try:
        await send_frame({"method": "system.update_available", "params": {"latest_version": latest}})
    except Exception:
        logger.debug("rpc: could not announce {} to open clients", latest)


async def system_version(params: dict, *, send_frame: Any = None) -> dict:
    """`system.version` — versions for diagnostics, plus any pending upgrade.

    ``check: true`` fetches the latest release before answering, off the event
    loop. The cached answer can be a poll interval old, and a reader acting on a
    version number needs it to be the number they will get -- so the served page
    asks with ``check: true`` twice over: once behind the settings button, and
    once on every boot, after its first paint has already gone out on the cached
    answer. Anything tuning this path (a throttle, a spinner, a quota guard) is
    tuning something that runs per page load, not one button.

    A check that finds a newer build also announces it on ``send_frame`` when the
    transport wired one. Without that, whatever asked for the check is the only
    thing that learns the answer -- so one window's settings button would refresh
    the cache while every other window on the same gateway kept showing the old
    version until it happened to ask again.

    Announcing a version the poll already announced is harmless: the client
    writes one element's text (``showUpNote`` in ``ui-web/src/live/210-update-notice.js``), so a repeat
    lands on the banner already on screen. That is why this path keeps no memory
    of what the announcer has sent -- sharing that state across two schedules
    would buy nothing a re-rendered banner does not already give.
    """
    result = {
        "server_version": SERVER_VERSION,
        "schema_version": SCHEMA_VERSION,
        "raven_version": _raven_version(),
    }
    checked = params.get("check") is True
    if checked:
        import asyncio

        try:
            from raven.updates.update_notice import check_for_update

            await asyncio.to_thread(check_for_update, _raven_version())
        except Exception:
            pass
    pending = _cached_update()
    if pending is not None:
        result["update_available"], result["latest_version"] = pending
        if checked and send_frame is not None:
            await _announce_update(send_frame, result["latest_version"])
    return result


#: The install is mid-replacement (uv swaps the environment before writing the
#: new one), so a metadata read failing here is an upgrade in flight, not a
#: broken install -- naming it as one invites a second upgrade into the gap.
_IN_PROGRESS_DETAIL = "An upgrade is already running; wait for it to finish."
#: Passed to _refuse when no command can work, or none can be named safely: sent
#: over the wire as an explicit null so the card hides the row per refusal,
#: rather than the client re-encoding which reasons mean that.
_NO_COMMAND = object()


def _on_windows() -> bool:
    return os.name == "nt"


def _checkout_recovery(checkout: str, windows: bool) -> str:
    """Update and reinstall the checkout at ``checkout``, from inside it.

    A bare `git pull` updates whichever repository the terminal is in, so the
    command moves into the checkout first. On Windows the installer replaces
    the environment this Raven runs from, and an executable that is still
    running cannot be deleted there, so the serving Raven is stopped first.
    POSIX replaces a running executable without complaint, and stopping the
    page there would only take it down before the install needs to.
    """
    from raven.updates import upgrade as _upgrade

    if windows:
        # PowerShell, which the installer needs anyway: -LiteralPath keeps
        # `[` and `]` from reading as wildcards, and a doubled quote is the only
        # escape a single-quoted string has -- for each of the four curly single
        # quotes PowerShell also reads as one, not only for the ASCII quote.
        literal = re.sub("(['\u2018\u2019\u201a\u201b])", r"\1\1", checkout)
        return (
            "raven web --stop\nSet-Location -LiteralPath '"
            + literal
            + "'\ngit pull\nif ($LASTEXITCODE -eq 0) { "
            + _upgrade.install_command(windows=True)
            + " }"
        )
    return f"cd {shlex.quote(checkout)}\ngit pull && {_upgrade.install_command(windows=False)}"


def _unsupervised_recovery(windows: bool) -> tuple[str, str]:
    """The sentence and the command for a gateway nothing would bring back."""
    lead = "This Raven was started by hand, so nothing would bring it back after an upgrade. "
    if windows:
        # `raven upgrade` returns as soon as its helper is started, and the
        # helper installs only after that: a `raven web` on the next line would
        # land in the middle of the install, so the start is left to the reader.
        return (
            lead + "Run `raven web --stop` to stop it, then `raven upgrade`. The upgrade carries on after "
            "that command returns; start Raven again with `raven web` only once it reports that it has finished.",
            "raven web --stop\nraven upgrade",
        )
    return (
        lead + "Run `raven web --stop` to stop it, `raven upgrade` to install the new release, then `raven web` "
        "to start it again: the upgrade does not stop Raven for you, and a `raven web` started beside the old "
        "one would only attach to it.",
        "raven web --stop\nraven upgrade\nraven web",
    )


async def system_upgrade(params: dict) -> dict:
    """`system.upgrade` — install the latest release and restart what serves the page.

    Two hosts, two restarts. Under standalone `raven serve` the helper waits for
    this process and brings back another `raven serve`. Under `raven gateway` --
    what `raven web` runs -- this process exits cleanly, its supervisor reads the
    zero exit as "stand down" and exits too, and the helper waits for *that*
    before it installs and brings back a fresh `raven web --supervise`: the same
    gateway, IM channels included, on the same port. Returns as soon as the
    helper owns the install; the shutdown is scheduled a beat later so this reply
    reaches the client first.
    """
    import asyncio

    from raven.rpc.serve_control import SERVE
    from raven.updates.upgrade import (
        EditableInstallError,
        UpgradeError,
        _is_editable_install,
        editable_checkout,
        plan_upgrade,
        spawn_detached_upgrade,
    )

    # The dispatcher only lifts `detail` into error.data when no data dict is
    # given, so every refusal carries its own reason AND its human sentence --
    # the GUI shows that sentence verbatim next to the fallback command.
    def _refuse(reason: str, detail: str, command: str | object | None = None) -> ConfigValidationError:
        data: dict[str, object] = {"reason": reason, "detail": detail}
        if command is _NO_COMMAND:
            # Explicitly none, sent as null: this refusal has no command it
            # can stand behind, and the card drops the row rather than fall
            # back to its default `raven upgrade` -- a wrong suggestion is
            # worse than none, and so is a dangling instruction to run one.
            data["command"] = None
        elif command is not None:
            # What the card copies instead of its default `raven upgrade`: the
            # recovery differs by reason, and a wrong suggestion is worse than
            # none.
            data["command"] = command
        return ConfigValidationError(detail, data=data)

    async def _refuse_checkout() -> ConfigValidationError:
        # A checkout tracks upstream `main`, so no release is ever "newer" for
        # it in the sense the button means; and both `raven upgrade` and the
        # page's default fallback refuse it. Name the steps that do work.
        try:
            command: str | object = _checkout_recovery(str(await asyncio.to_thread(editable_checkout)), _on_windows())
        except Exception:
            # Without the path, the only command left is a `git pull` in
            # whatever repository the terminal happens to be in.
            command = _NO_COMMAND
        return _refuse(
            "editable",
            "This Raven is a source checkout, so released upgrades do not apply to it. "
            "Update it with git, then reinstall.",
            command,
        )

    if not SERVE.running:
        raise _refuse("not_serving", "system.upgrade is only available while `raven serve` is running")

    # Classified before the gateway's process answers: no release upgrade
    # applies to a checkout whatever supervises the process, and the
    # unsupervised recovery's first command (`raven upgrade`) refuses a
    # checkout, so offering it there hands the reader a step that cannot work.
    # The probe is a metadata read in the same window the release lookup is
    # refused from, so it answers in progress rather than escaping as an
    # internal error whose card falls back to that withheld default.
    try:
        # A filesystem read (importlib.metadata walks candidate directories),
        # off the event loop for the same reason the release lookup below is.
        editable_install = await asyncio.to_thread(_is_editable_install)
    except _md.PackageNotFoundError as exc:
        raise _refuse("in_progress", _IN_PROGRESS_DETAIL) from exc
    except UpgradeError as exc:
        # Malformed direct_url.json reads the same as it does from the release
        # lookup below: the install is not upgradable from the page, and the
        # message says which file is at fault.
        raise _refuse("not_upgradable", str(exc), command=_NO_COMMAND) from exc
    except Exception:
        # Anything else the probe can hit -- an undecodable metadata file, a
        # filesystem read racing the in-flight install -- must not escape as an
        # internal error: its card falls back to the default `raven upgrade`
        # this branch exists to withhold. The probe only classifies a
        # checkout, so an unreadable probe is taken as none here; plan_upgrade
        # reads again and still refuses a checkout it finds. This clause
        # comes last on purpose: `PackageNotFoundError` and `UpgradeError`
        # are both `Exception` subclasses, and each has its own refusal.
        editable_install = False
    if editable_install:
        raise await _refuse_checkout()

    if SERVE.hosted_by_gateway:
        if SERVE.supervisor_pid is None:
            # Nothing would bring this gateway back: started by hand, or under
            # `raven web --foreground`. Starting a resident supervisor on the
            # reader's behalf would change how their Raven runs, so say so.
            raise _refuse("unsupervised", *_unsupervised_recovery(_on_windows()))
        busy = SERVE.busy()
        if busy is not None:
            # The restart cancels every turn, sub-agent and pending question on
            # this engine -- IM channels included, which the page cannot see.
            raise _refuse(
                "busy",
                "Raven is still working on a turn, a sub-agent or a pending question. "
                "Upgrading restarts it and would cut that off; let it finish first.",
            )
    try:
        # Network-bound and synchronous (httpx), so keep it off the event loop.
        plan = await asyncio.to_thread(plan_upgrade)
    except EditableInstallError as exc:
        # Reached when the probe above failed and was taken as "not a
        # checkout", and the engine's own read then found one: the same
        # answer, not a bare refusal whose card falls back to `raven upgrade`.
        raise await _refuse_checkout() from exc
    except UpgradeError as exc:
        raise _refuse("not_upgradable", str(exc)) from exc
    except _md.PackageNotFoundError as exc:
        # No metadata means the install is mid-replacement: uv removes the old
        # environment before writing the new one, and a first upgrade sits in
        # that gap for minutes while it byte-compiles. Reporting the raw lookup
        # failure reads as a broken install and invites a second upgrade into
        # the same gap, so name what is actually happening.
        raise _refuse("in_progress", _IN_PROGRESS_DETAIL) from exc
    except Exception as exc:
        raise _refuse("check_failed", f"Could not check for a newer Raven release: {exc}") from exc

    relaunch: list[str] | None = None
    extra_env: dict[str, str] = {}
    parent_pid = os.getpid()
    raven_bin = plan.target.bin_dir / ("raven.exe" if os.name == "nt" else "raven")
    if SERVE.hosted_by_gateway and (SERVE.port is None or not raven_bin.parent.is_dir()):
        # Under the gateway there is no degraded path: without a relaunch the
        # helper would install and leave nothing running at all.
        raise _refuse("not_upgradable", "Could not find the raven executable to restart the gateway from.")
    if SERVE.port is not None and raven_bin.parent.is_dir():
        if SERVE.hosted_by_gateway:
            # Waited for as the parent, not this process: the supervisor's own
            # cleanup runs after the gateway exits and removes web.json, and a
            # new supervisor started before that would have its file removed
            # out from under it -- inviting the next `raven web` to start a
            # second one beside it.
            relaunch = [str(raven_bin), "web", "--supervise", "--port", str(SERVE.port)]
            parent_pid = SERVE.supervisor_pid or parent_pid
        else:
            relaunch = [str(raven_bin), "serve", "--port", str(SERVE.port)]
        # Same port, same credentials: the browser reconnects to the origin it
        # already has and presents the cookie it already holds, so it stays
        # signed in across the restart instead of hitting an auth wall. Both
        # values travel -- the cookie is what the browser sends, the token is
        # what a relauncher needs, and they are no longer the same string.
        extra_env["RAVEN_SERVE_PORT_STRICT"] = "1"
        if SERVE.token:
            extra_env["RAVEN_SERVE_TOKEN"] = SERVE.token
            # Passing a generated token to the new process must not make it
            # look like an operator-pinned key for persistent sign-in links.
            if os.environ.get("RAVEN_SERVE_TOKEN") != SERVE.token or os.environ.get("RAVEN_SERVE_EPHEMERAL_KEY") == "1":
                extra_env["RAVEN_SERVE_EPHEMERAL_KEY"] = "1"
        if SERVE.cookie:
            extra_env["RAVEN_SERVE_COOKIE"] = SERVE.cookie

    try:
        spawn_detached_upgrade(
            plan,
            parent_pid=parent_pid,
            relaunch=relaunch,
            extra_env=extra_env or None,
            status_port=SERVE.port if relaunch is not None else None,
        )
    except UpgradeError as exc:
        raise _refuse("handoff_failed", str(exc)) from exc

    logger.info(
        "rpc: upgrade handed off — {} -> {} (relaunch={})",
        plan.current_version,
        plan.release.version,
        bool(relaunch),
    )
    asyncio.get_running_loop().call_later(_UPGRADE_EXIT_DELAY_S, SERVE.request_shutdown)
    return {
        "status": "started",
        "from_version": plan.current_version,
        "to_version": plan.release.version,
        "relaunch": relaunch is not None,
    }


# Long enough for the JSON-RPC reply to reach the client over the WebSocket,
# short enough that the helper is not left polling a live pid.
_UPGRADE_EXIT_DELAY_S = 0.75


def register_system_methods(
    dispatcher: "Dispatcher",
    *,
    channel: str = LOCAL_CHANNEL,
    send_frame: Any = None,
) -> None:
    """Register all 5 system.* methods on a dispatcher instance.

    ``send_frame`` is the transport's broadcast sink, and only a transport that
    owns one should pass it: with it, an explicit ``system.version`` check that
    finds a newer build tells every connected client. Without one -- the TUI's
    single-socket transport, the web gateway, tests -- the check answers its
    caller and nothing else, exactly as before.
    """

    async def _hello(params: dict) -> dict:
        return await system_hello(params, channel=channel)

    async def _version(params: dict) -> dict:
        return await system_version(params, send_frame=send_frame)

    dispatcher.register("system.hello", _hello)
    dispatcher.register("system.logs", system_logs)
    dispatcher.register("system.ping", system_ping)
    dispatcher.register("system.version", _version)
    dispatcher.register("system.upgrade", system_upgrade)


__all__ = [
    "system_hello",
    "system_logs",
    "system_ping",
    "system_version",
    "system_upgrade",
    "register_system_methods",
    "SERVER_VERSION",
    "SCHEMA_VERSION",
    "SERVER_CAPABILITIES",
    "TRAJECTORY_CAPABILITY",
    "server_capabilities",
]
