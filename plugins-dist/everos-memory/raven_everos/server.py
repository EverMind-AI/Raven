"""EverOS server lifecycle manager: health probe + auto-start."""

from __future__ import annotations

import asyncio
import contextlib
import json
import os
import re
import shutil
import signal
import subprocess
import sys
import time
from collections.abc import Callable
from dataclasses import dataclass
from enum import Enum
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

from loguru import logger

from raven.config.paths import get_data_dir, get_logs_dir
from raven.utils.portable_lock import LockTimeoutError, file_lock

_POLL_INTERVAL = 0.5

# What "please stop" is. Windows has no SIGTERM: ``os.kill`` with anything but a
# console event is TerminateProcess, so the graceful request there is Ctrl-Break,
# addressed to the process group the spawn created (``_spawn_kwargs``) and taken
# by uvicorn as a shutdown. POSIX has no such attribute.
_GRACEFUL_SIGNAL = getattr(signal, "CTRL_BREAK_EVENT", signal.SIGTERM)
# How long a Windows server gets to act on Ctrl-Break before TerminateProcess,
# which was every stop there until now. A server another console started never
# receives the event, so without the fallback it would never stop.
_WINDOWS_GRACE_S = 10.0

_API_PROBE_PATH = "/api/v2/memory/search"
"""One route off the prefix the backend client uses (see ``backend.py``). Kept
beside the client's own constant in spirit: if that prefix ever moves, this is
the other place that has to move with it, or the handshake stops handshaking."""


DEFAULT_EVEROS_BASE_URL = "http://localhost:18791"


def _extract_port(base_url: str) -> str:
    parsed = urlparse(base_url)
    return str(parsed.port or 80)


_PROBE_TIMEOUT_S = 1.0


class ProbeVerdict(Enum):
    """Why a health probe ended the way it did.

    A bare bool collapsed two answers a caller must tell apart. ``REFUSED``
    comes back instantly and means nothing is listening, so retrying costs
    nothing. ``TIMEOUT`` means something *is* listening but not answering, and
    it charges the full budget every time -- a caller that retries it on every
    turn makes the user pay for a server that will not respond.
    """

    OK = "ok"
    REFUSED = "refused"
    TIMEOUT = "timeout"
    ERROR = "error"


def probe_health(base_url: str, *, timeout: float = _PROBE_TIMEOUT_S) -> ProbeVerdict:
    """Ask ``{base_url}/health`` whether a server is answering there."""
    import httpx

    try:
        r = httpx.get(f"{base_url}/health", timeout=timeout)
    except httpx.ConnectError:
        return ProbeVerdict.REFUSED
    except httpx.TimeoutException:
        return ProbeVerdict.TIMEOUT
    except Exception:
        return ProbeVerdict.ERROR
    return ProbeVerdict.OK if r.status_code == 200 else ProbeVerdict.ERROR


def _probe_health(base_url: str) -> bool:
    """Liveness alone, for callers that have nothing to do with the reason.

    A wrapper rather than a changed return type: every ``ProbeVerdict`` member is
    truthy, so handing the enum to an existing ``if _probe_health(...)`` would
    turn a refused connection into a pass.
    """
    return probe_health(base_url) is ProbeVerdict.OK


def _speaks_our_api(base_url: str) -> bool | None:
    """Whether the server on ``base_url`` serves the prefix our client uses.

    ``/health`` answers on every EverOS version, so it proves the port is alive
    and nothing more. An older server passes it and then 404s every call the
    client makes -- which is silent: a store failure is swallowed per turn, so
    the pairing can run for days looking healthy while nothing is written and
    nothing is recalled.

    Probed with a deliberately empty body: a served route rejects that with 422
    (or 400), a missing one answers 404. Either way no memory is written.

    Three answers: ``True`` for any status but 404, ``False`` for 404 only, and
    ``None`` when the request got no status line at all -- an
    ``httpx.TransportError``: a timeout, a refused or dropped connection, a
    protocol break. ``/health`` has just answered, so that is a server between
    states, not an old one. Any other exception means the answer could not be
    read -- a server-side or transport defect, such as a response body that
    cannot be decoded -- and it propagates rather than being filed as a boot in
    progress.
    """
    import httpx

    try:
        r = httpx.post(f"{base_url}{_API_PROBE_PATH}", json={}, timeout=3.0)
    except httpx.TransportError:
        return None
    return r.status_code != 404


def _lock_path() -> Path:
    return get_data_dir() / "everos-server.lock"


def server_log_path() -> Path:
    """Where the detached server's stdout and stderr land.

    Named here rather than spelled out at each site: the wizard and doctor both
    point users at this file, and a name that drifts sends them to one that does
    not exist.
    """
    return get_logs_dir() / "everos-server.log"


def server_starts_on_demand() -> bool:
    """Whether Raven starts the local server when it is not running.

    The answer a host surface that offers a start asks for, so it does not
    decide whose root this is: a root the user manages is read and never
    started (``EverosBackend.start`` leaves it alone, and the address write a
    spawn needs is refused), so a Start there could only fail. The judgement
    stays in the plugin, beside the spawn it gates.
    """
    from raven_everos.config import everos_owned

    return bool(everos_owned())


_INOTIFY_LIMIT_PATH = Path("/proc/sys/fs/inotify/max_user_instances")
_INOTIFY_LIMIT_FLOOR = 1024
_PROC_ROOT = Path("/proc")


def _inotify_usage() -> tuple[int, int] | None:
    """(inotify instances held by this user, the kernel cap), or ``None``.

    ``max_user_instances`` limits instances per real user id, and the spawned
    server inherits this process's uid, so only same-uid instances count. An
    instance is an fd whose ``/proc/<pid>/fd`` link reads ``anon_inode:inotify``;
    fdinfo cannot be the marker because a freshly created instance carries no
    ``inotify`` lines until its first watch, yet still consumes the cap. When
    procfs is absent or unreadable (non-Linux), ``None`` lets callers skip the
    check rather than guess.
    """
    try:
        limit = int(_INOTIFY_LIMIT_PATH.read_text(encoding="ascii").strip())
    except (OSError, ValueError):
        return None
    me = os.getuid()
    used = 0
    for pid_dir in _PROC_ROOT.glob("[0-9]*"):
        try:
            if pid_dir.stat().st_uid != me:
                continue
            for entry in (pid_dir / "fd").iterdir():
                try:
                    if os.readlink(entry) == "anon_inode:inotify":
                        used += 1
                except OSError:
                    continue
        except OSError:
            continue
    return used, limit


def _try_raise_inotify_limit() -> int | None:
    """Raise the per-user inotify cap when the kernel allows it, else ``None``.

    Writing ``/proc/sys`` needs root (or a dedicated capability); when that
    fails the caller falls back to spelling out the command, because the cap is
    the documented remedy and there is no raven-side substitute for it.
    """
    try:
        current = int(_INOTIFY_LIMIT_PATH.read_text(encoding="ascii").strip())
    except (OSError, ValueError):
        return None
    target = max(_INOTIFY_LIMIT_FLOOR, current * 2)
    try:
        _INOTIFY_LIMIT_PATH.write_text(str(target), encoding="ascii")
    except OSError:
        return None
    return target


def _inotify_gate() -> str | None:
    """``None`` when a spawn can proceed, else the diagnosis + fix text.

    With the cap exhausted a spawned server dies immediately on a cryptic
    OSError, so exhaustion is caught here instead: raise the cap when the
    kernel lets us (root), otherwise hand back the fix so the caller fails
    before spawning a process that cannot start.
    """
    usage = _inotify_usage()
    if usage is None:
        return None
    used, limit = usage
    if used < limit:
        return None
    raised = _try_raise_inotify_limit()
    after = _inotify_usage()
    if after is not None and after[0] < after[1]:
        if raised is not None:
            logger.info("raised fs.inotify.max_user_instances to {} so EverOS can start", raised)
        return None
    used, limit = after if after is not None else (used, limit)
    target = _INOTIFY_LIMIT_FLOOR if limit < _INOTIFY_LIMIT_FLOOR else limit * 2
    return (
        f"EverOS needs an inotify instance to watch its memory directory, but this user "
        f"already holds {used} of the {limit} allowed "
        f"(fs.inotify.max_user_instances). Raise it with:\n"
        f"  sudo sysctl -w fs.inotify.max_user_instances={target}\n"
        f"To make the change permanent:\n"
        f"  echo 'fs.inotify.max_user_instances={target}' | sudo tee /etc/sysctl.d/99-inotify-limits.conf"
    )


class EverosBinaryMissingError(RuntimeError):
    """The everos CLI is not installed where raven can reach it.

    Distinct from a startup failure: no retry, probe, or wait resolves it, so a
    caller that lumps it in with "server did not come up" keeps trying against
    something that was never there.
    """


class EverosStillStartingError(RuntimeError):
    """The server is up and booting, but did not answer within the start budget.

    A wait, not a failure: an upgraded server rebuilding its index over a
    large store outruns the budget every time, and the next probe finds it.
    Callers that treat ``RuntimeError`` as "unavailable" still can; this only
    lets one say "still starting" instead.
    """


class EverosNotConfiguredError(RuntimeError):
    """The memory LLM is missing, so no server could survive startup.

    A ``RuntimeError`` subclass on purpose: callers already treat that as
    "server unavailable", and this only narrows the reason so a caller that
    wants to say something more useful can.
    """


def _require_llm_configured() -> None:
    """Refuse to spawn a server that is guaranteed to die on startup.

    EverOS treats the LLM as a hard requirement: its lifespan provider builds
    the client eagerly and raises ``LLMNotConfiguredError`` when credentials are
    missing, which fails FastAPI startup outright. Spawning anyway costs the
    caller a full poll timeout waiting on a process that already exited, and
    leaves the real reason only in the server log.

    This is reachable out of the box, not just after a misconfiguration:
    ``memory.backend`` defaults to ``"everos"`` in the schema while the
    everos.toml template ships ``[llm]`` with an empty ``api_key``.
    """
    from raven_everos.config import everos_role_configured

    if everos_role_configured("llm"):
        return
    raise EverosNotConfiguredError(
        "EverOS memory LLM is not configured: pick a model and a provider for it in settings, or run `raven onboard`."
    )


def _everos_executable() -> str:
    """Locate the everos CLI, preferring the one installed alongside raven.

    ``everos`` is a hard dependency of raven, so it always lives in the same
    environment as the running interpreter -- but not necessarily on PATH:
    ``uv tool install`` exposes only the requested package's entry points, so
    ``~/.local/bin`` gets ``raven`` and not ``everos``. Checking the
    interpreter's own directory first therefore fixes more than a lookup
    failure: when PATH carries an everos from a *different* environment,
    ``shutil.which`` would hand back a version that does not match the one
    raven pins.
    """
    name = "everos.exe" if sys.platform == "win32" else "everos"
    sibling = Path(sys.executable).parent / name
    if sibling.is_file() and os.access(sibling, os.X_OK):
        return str(sibling)
    found = shutil.which("everos")
    if found:
        return found
    raise EverosBinaryMissingError(
        f"everos not found next to {Path(sys.executable).parent} or on PATH. Please install the everos CLI."
    )


_LOG_TAIL_BYTES = 65536
_EXCEPTION_LINE = re.compile(r"^[\w.]+(Error|Exception)\b")
_SERVER_CMDLINE = "everos server start"
# The marker as a command line prints it: bare on POSIX (``.../bin/everos server
# start``), quoted with an extension on Windows (``"...\\Scripts\\everos.exe" server
# start``). ``_SERVER_CMDLINE in cmdline`` never matched the second shape.
_SERVER_CMDLINE_RE = re.compile(r'everos(?:\.exe)?"?\s+server\s+start')


def _pidfile_path() -> Path:
    return get_data_dir() / "everos-server.pid"


def _write_pidfile(pid: int, *, base_url: str, root: Path) -> None:
    """Record the server raven just started.

    Answers "is the process serving this root mine, and may I stop it?" without
    scanning the process table or depending on ``lsof``. Best-effort: failing to
    record must not fail the start.
    """
    try:
        _pidfile_path().write_text(
            json.dumps({"pid": pid, "base_url": base_url, "root": str(root)}),
            encoding="utf-8",
        )
    except OSError as exc:
        logger.debug("could not record everos server pidfile: {}", exc)


def _read_pidfile() -> dict[str, Any] | None:
    try:
        data = json.loads(_pidfile_path().read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError, ValueError):
        return None
    return data if isinstance(data, dict) else None


def _is_everos_server(pid: int) -> bool | None:
    """Verify ``pid`` is still an everos server before signalling it.

    A pidfile is stale information: the process it names may have exited and the
    number been handed to something unrelated. Checking the command line is what
    keeps a port-convergence restart from killing an innocent process; reading
    it is :func:`_cmdline_of`'s business, platform included.

    ``None`` when the question could not be asked -- no ``ps``, PowerShell
    blocked, WMI wedged, the lookup timed out. Read as "gone", that would end a
    stop early, delete the pidfile and start a second server against the lock
    the first one still holds.
    """
    cmdline = _cmdline_of(pid)
    if cmdline is None:
        return None
    return _SERVER_CMDLINE_RE.search(cmdline) is not None


class StopOutcome(str, Enum):
    """Why a stop attempt ended the way it did.

    A bare bool collapsed three situations a caller must tell apart: a process
    raven never started, a signal that could not be delivered, and a server that
    is shutting down but still draining work. Reporting them as one made the
    wizard tell a user whose memory tasks were mid-flight that raven had not
    started the process -- an explanation that is simply untrue.
    """

    STOPPED = "stopped"
    NOT_OURS = "not_ours"
    SIGNAL_FAILED = "signal_failed"
    STILL_DRAINING = "still_draining"


def stop_pid(pid: int, *, timeout: float = 35.0, grace: float | None = None) -> StopOutcome:
    """Stop a specific everos server and wait for it.

    Takes the pid rather than re-deriving it, so a caller that identified the
    process some other way -- :func:`lock_holder`, which asks the OS -- can act
    on what it found. Going back through the pidfile there would report
    ``NOT_OURS`` for a process the caller had just named, and losing the pidfile
    is precisely the case the lock lookup exists to recover.

    The caller is responsible for having established that this pid is an everos
    serving the root in question; both routes in do.

    On native Windows the request is Ctrl-Break to the server's process group,
    which uvicorn takes as a shutdown; a server that has not acted on it within
    ``grace`` seconds (``_WINDOWS_GRACE_S`` by default) is terminated, the stop
    Windows had before. A caller that spawned the server itself, and so knows
    the event arrives, passes ``grace=timeout`` and lets it drain.

    Both bounds are wall time: on Windows every poll launches PowerShell, so
    counting polls stretched them several-fold.
    """
    if not _ask_to_stop(pid):
        return StopOutcome.SIGNAL_FAILED
    started = time.monotonic()
    deadline = started + timeout
    grace_until = started + (_WINDOWS_GRACE_S if grace is None else grace)
    forced = sys.platform != "win32"
    while time.monotonic() < deadline:
        # ``None`` (the question could not be asked) keeps waiting: the caller
        # would otherwise start a second server against a lock this one holds.
        if _is_everos_server(pid) is False:
            _pidfile_path().unlink(missing_ok=True)
            return StopOutcome.STOPPED
        if not forced and time.monotonic() >= grace_until:
            forced = True
            with contextlib.suppress(OSError):
                os.kill(pid, signal.SIGTERM)
        time.sleep(_POLL_INTERVAL)
    logger.warning("everos server {} did not exit within {}s", pid, timeout)
    return StopOutcome.STILL_DRAINING


def _ask_to_stop(pid: int) -> bool:
    """Deliver the stop request; False when nothing could be sent.

    Ctrl-Break can only be addressed to a process group, so a Windows server
    raven did not spawn (an older raven's, started without one) refuses it; that
    one is terminated outright, which is the stop it always had.
    """
    try:
        os.kill(pid, _GRACEFUL_SIGNAL)
        return True
    except OSError as exc:
        if _GRACEFUL_SIGNAL == signal.SIGTERM:
            logger.debug("could not signal everos server {}: {}", pid, exc)
            return False
    try:
        os.kill(pid, signal.SIGTERM)
        return True
    except OSError as exc:
        logger.debug("could not signal everos server {}: {}", pid, exc)
        return False


def ome_lock_held(root: Path | str) -> bool:
    """Is an OME engine already serving the data under ``root``?

    EverOS admits one offline engine per data directory and enforces it with a
    non-blocking exclusive ``flock`` on ``<root>/.index/sqlite/ome.db.lock``. The
    lock is the only reliable answer to "is this data already being served",
    because it is keyed on the directory rather than on a port: a second server
    on a different port dies here, which is the failure that used to surface as a
    silent startup timeout with no mention of a lock.

    Acquire-and-release, so this reports on *other* holders. Two caveats worth
    knowing: ``flock`` is held per open file description, so a raven process that
    itself holds the lock would see its own -- callers run this from the wizard
    and doctor, which do not; and a missing lock file means nobody has ever
    started an engine here, which is not the same as "free after a crash" but
    answers the same way.
    """
    lock = Path(root).expanduser() / ".index" / "sqlite" / "ome.db.lock"
    if not lock.exists():
        return False
    try:
        with file_lock(lock, blocking=False):
            return False
    except LockTimeoutError:
        return True
    except OSError as exc:
        # Unreadable lock file: refuse to claim the data is free, since acting on
        # that would spawn an instance that cannot start.
        logger.debug("could not test the OME lock at {}: {}", lock, exc)
        return True


@dataclass(frozen=True)
class LockHolder:
    """The process serving a root's data, and where it can be reached.

    ``port`` is ``None`` for a holder that takes the lock without serving HTTP
    (``everos demo``, an embedded engine, a server still binding). That is a
    real answer, not a missing one: it means the data is occupied and there is
    nowhere to connect, which needs a different response from "it is over
    there instead".
    """

    pid: int
    cmdline: str
    port: int | None


def _lsof_lock_pid(lock: Path) -> int | None:
    """The pid holding ``lock``, via ``lsof``. macOS ships it; Linux may not."""
    lsof = shutil.which("lsof") or "/usr/sbin/lsof"
    try:
        out = subprocess.run(  # noqa: S603 - fixed argv, no shell
            [lsof, "-t", "--", str(lock)], capture_output=True, text=True, timeout=5
        )
    except (OSError, subprocess.SubprocessError):
        return None
    first = out.stdout.split()
    return int(first[0]) if first and first[0].isdigit() else None


def _proc_locks_pid(lock: Path) -> int | None:
    """The pid holding ``lock``, via Linux ``/proc/locks``.

    Preferred over ``lsof`` on Linux because it needs no external binary --
    minimal container images routinely omit one. Matching is by inode, which is
    what ``/proc/locks`` records; the path never appears there.
    """
    locks = Path("/proc/locks")
    if not locks.exists():
        return None
    try:
        target = lock.stat().st_ino
        lines = locks.read_text(encoding="utf-8").splitlines()
    except OSError:
        return None
    for line in lines:
        fields = line.split()
        # 3: FLOCK  ADVISORY  WRITE 1550263 fc:00:4980767 0 EOF
        #                          ^pid     ^maj:min:inode
        #
        # A process blocked waiting on the same lock gets a row of its own,
        # prefixed with "->", which shifts every field right by one:
        #
        # 2: -> FLOCK  ADVISORY  WRITE 1550264 fc:00:4980768 0 EOF
        #
        # Reading position 4 there yields the lock type rather than a pid, so
        # int() rejects it and the waiter is skipped. That is the intended
        # outcome and not a lucky accident to preserve by hand: the holder is
        # who may be signalled, and handing back a waiter's pid would have the
        # caller stop the wrong process.
        if len(fields) < 6:
            continue
        try:
            pid = int(fields[4])
            inode = int(fields[5].rsplit(":", 1)[-1])
        except ValueError:
            continue
        if inode == target:
            return pid
    return None


def _cmdline_of(pid: int) -> str | None:
    """The full command line of ``pid``: empty when it is gone, ``None`` when unknown.

    POSIX asks ``ps``. ``-ww`` is what makes "full" true: ``ps`` otherwise
    truncates to ``$COLUMNS`` (80 when unset), and the marker this is read for
    sits at the *end* of the line, after the interpreter path -- past that column
    a genuine server reads as somebody else's process, and the caller concludes
    its own server is gone and starts a second one.

    Native Windows has no ``ps``; it asks WMI through PowerShell, with the console
    set to UTF-8 so a path holding non-ASCII survives the round trip.
    """
    if sys.platform == "win32":
        out = _capture(_powershell(f"(Get-CimInstance Win32_Process -Filter 'ProcessId = {int(pid)}').CommandLine"))
        # A pid that is gone prints nothing and exits 0; a lookup that failed
        # exits non-zero (or never ran), and is not evidence about the pid.
        if out is None or out.returncode != 0:
            return None
        return out.stdout.strip()
    out = _capture([shutil.which("ps") or "/bin/ps", "-ww", "-p", str(pid), "-o", "command="])
    # ps exits 1 for a pid it cannot find, with nothing on stdout: that is
    # "gone", not "unknown"; only a ps that could not run is unknown.
    return None if out is None else out.stdout.strip()


def _powershell(command: str) -> list[str]:
    """argv for one PowerShell command; the console set to UTF-8 so a path
    holding non-ASCII survives the round trip. The encoding switch is a .NET
    property set that a constrained-language policy refuses, so it is tried,
    not required: a mangled path costs one lookup, a refused first statement
    costs every lookup."""
    return [
        "powershell",
        "-NoProfile",
        "-NonInteractive",
        "-Command",
        "try { [Console]::OutputEncoding = [Text.Encoding]::UTF8 } catch {}; " + command,
    ]


def _capture(argv: list[str]) -> subprocess.CompletedProcess[str] | None:
    """``argv`` run to completion, or ``None`` when it could not be run at all."""
    try:
        return subprocess.run(  # noqa: S603 - fixed argv, no shell
            argv, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=10
        )
    except (OSError, subprocess.SubprocessError):
        return None


def _windows_listening_port(pid: int) -> int | None:
    """The port ``pid`` or a descendant of it listens on, from the TCP table.

    The descendants matter: the pid raven holds is the ``everos.exe`` launcher,
    which runs the environment's ``python.exe``, itself a launcher for the base
    interpreter -- and that grandchild is what holds the socket.
    """
    out = _capture(
        _powershell(
            "$all = Get-CimInstance Win32_Process | Select-Object ProcessId, ParentProcessId; "
            f"$ids = @({int(pid)}); "
            "do { $new = @($all | Where-Object { $ids -contains $_.ParentProcessId -and "
            "$ids -notcontains $_.ProcessId } | ForEach-Object { $_.ProcessId }); $ids += $new } "
            "while ($new.Count -gt 0); "
            "(Get-NetTCPConnection -State Listen -ErrorAction SilentlyContinue | "
            "Where-Object { $ids -contains $_.OwningProcess } | Select-Object -First 1).LocalPort"
        )
    )
    text = out.stdout.strip() if out is not None and out.returncode == 0 else ""
    return int(text) if text.isdigit() else None


def _proc_net_rows() -> str:
    """``/proc/net/tcp`` and ``tcp6`` concatenated, or an empty string."""
    out = []
    for name in ("tcp", "tcp6"):
        try:
            out.append(Path(f"/proc/net/{name}").read_text(encoding="utf-8"))
        except OSError:
            continue
    return "".join(out)


def _socket_inodes_of(pid: int) -> set[int]:
    """The socket inodes open in ``pid``, from ``/proc/<pid>/fd``."""
    inodes: set[int] = set()
    try:
        entries = list(Path(f"/proc/{pid}/fd").iterdir())
    except OSError:
        return inodes
    for fd in entries:
        try:
            target = os.readlink(fd)
        except OSError:
            continue
        if target.startswith("socket:["):
            with contextlib.suppress(ValueError):
                inodes.add(int(target[8:-1]))
    return inodes


def _proc_net_listening_port(pid: int) -> int | None:
    """The port ``pid`` listens on, via ``/proc``. No external binary needed.

    Exists because ``_proc_locks_pid`` is right that minimal container images
    omit lsof, and a port lookup that needs it reports ``None`` there -- which
    the type documents as "holds the lock but serves no HTTP", so a healthy
    raven-managed server gets described as a squatter to be stopped.
    """
    rows = _proc_net_rows()
    if not rows:
        return None
    mine = _socket_inodes_of(pid)
    if not mine:
        return None
    for line in rows.splitlines()[1:]:
        fields = line.split()
        # sl local_address rem_address st ... inode
        if len(fields) < 10:
            continue
        # 0A is TCP_LISTEN.
        if fields[3] != "0A":
            continue
        try:
            inode = int(fields[9])
            port = int(fields[1].rsplit(":", 1)[-1], 16)
        except ValueError:
            continue
        if inode in mine:
            return port
    return None


def _listening_port(pid: int) -> int | None:
    """The TCP port ``pid`` listens on, or ``None`` if it serves no HTTP.

    Native Windows has neither ``lsof`` nor ``/proc``; it asks the TCP table
    through PowerShell instead.
    """
    if sys.platform == "win32":
        return _windows_listening_port(pid)
    port = _lsof_listening_port(pid)
    if port is not None:
        return port
    return _proc_net_listening_port(pid)


def _lsof_listening_port(pid: int) -> int | None:
    """The TCP port ``pid`` listens on, or ``None``.

    ``-a`` is load-bearing: without it ``lsof`` ORs the ``-p`` and ``-i``
    selectors and returns every file the process has open alongside every
    socket on the machine.
    """
    lsof = shutil.which("lsof") or "/usr/sbin/lsof"
    try:
        out = subprocess.run(  # noqa: S603 - fixed argv, no shell
            [lsof, "-a", "-p", str(pid), "-iTCP", "-sTCP:LISTEN", "-P", "-n"],
            capture_output=True,
            text=True,
            timeout=5,
        )
    except (OSError, subprocess.SubprocessError):
        return None
    return _parse_listen_port(out.stdout)


def _parse_listen_port(lsof_output: str) -> int | None:
    """The port out of ``lsof -iTCP -sTCP:LISTEN`` output.

    Scans each row's fields from the right for the first ``host:port``. The
    address is not the last field -- ``(LISTEN)`` is -- and it is not at a fixed
    index either, since the COMMAND column is padded to its widest value.
    """
    for line in lsof_output.splitlines()[1:]:
        for field in reversed(line.split()):
            _, sep, port = field.rpartition(":")
            if sep and port.isdigit():
                return int(port)
    return None


def _lock_holder_pid(lock: Path, root: Path) -> int | None:
    """Who holds ``lock``, best source first.

    The OS knows the answer regardless of what raven remembers, so it is asked
    first; the pidfile is the fallback for when it cannot be reached. The
    pidfile is also the only source that can be wrong about the root, so its
    recorded root is checked before its pid is trusted.
    """
    # /proc/locks first where it exists: it is the source that distinguishes the
    # holder from a blocked waiter, which is the distinction the caller acts on.
    # Asking lsof first meant that branch never ran on a Linux box that has
    # lsof -- including the one it was validated on -- and ``lsof -t`` lists
    # holder and waiter alike, so its first pid is not reliably the holder.
    pid = _proc_locks_pid(lock) or _lsof_lock_pid(lock)
    if pid is not None:
        return pid
    record = _read_pidfile()
    if not record or str(record.get("root")) != str(root):
        return None
    recorded = record.get("pid")
    return recorded if isinstance(recorded, int) else None


def lock_holder(root: Path | str, *, with_port: bool = True) -> LockHolder | None:
    """The process serving ``root``'s data, identified from the OS.

    Identified from the lock rather than from a pidfile raven wrote: losing the
    pidfile, moving the config directory, or upgrading from a raven that kept
    none all leave the lock intact, and the lock is what actually blocks a
    second instance.
    """
    resolved = Path(root).expanduser()
    lock = resolved / ".index" / "sqlite" / "ome.db.lock"
    if not lock.exists():
        return None
    pid = _lock_holder_pid(lock, resolved)
    if pid is None:
        return None
    cmdline = _cmdline_of(pid)
    # Both halves matter: the command has to be an everos server, and it has to
    # be serving *this* root. A pid can be recycled onto anything. A lookup
    # that failed identifies nothing, which the caller reports as such.
    if cmdline is None or _SERVER_CMDLINE_RE.search(cmdline) is None or str(resolved) not in cmdline:
        return None
    # The port is one more process-table walk on Windows, and a stop never
    # reads it.
    return LockHolder(pid=pid, cmdline=cmdline, port=_listening_port(pid) if with_port else None)


def _last_error_line() -> str:
    """The most recent exception line from the server log, or an empty string.

    The poll loop knows *that* the child died; the reason only exists in the
    log. Surfacing it beats telling the user to go read a file that is often
    hundreds of kilobytes of tracebacks. Only the tail is read, and any failure
    to read degrades to "no detail" rather than masking the original error.
    """
    try:
        path = server_log_path()
        with path.open("rb") as fh:
            fh.seek(0, os.SEEK_END)
            fh.seek(max(0, fh.tell() - _LOG_TAIL_BYTES))
            tail = fh.read().decode("utf-8", "replace")
    except OSError:
        return ""
    for line in reversed(tail.splitlines()):
        stripped = line.strip()
        if _EXCEPTION_LINE.match(stripped):
            return stripped
    return ""


def _child_env() -> dict[str, str]:
    """The environment the spawned server gets.

    EverOS resolves settings as ``init_args > env_vars > everos.toml``, so an
    ``EVEROS_API__PORT`` inherited from raven's own environment would outrank the
    ``[api]`` section this module just wrote -- and the whole point of dropping
    ``--port`` was to make that section the single authority on where a server
    for this root listens. Anything that could re-open that gap is removed;
    everything else is passed through, EVEROS_ROOT included, since the child
    still needs it for the imports that do not read ``--root``.
    """
    env = dict(os.environ)
    for key in list(env):
        if key.startswith("EVEROS_API__"):
            del env[key]
    # Bookkeeping raven keeps for itself across its own restart; EverOS has no
    # use for it, and a child's environment is not the place to leave notes.
    from raven_everos.config import PROVENANCE_ENV

    env.pop(PROVENANCE_ENV, None)
    # The embedding endpoint is raven's, and every spawn needs it in the child
    # -- not only the ones a started backend bound first. The wizard launches a
    # server of its own before any session exists, and its "Keep current" answer
    # reaches that launch without passing a writer at all; filling it in here
    # rather than at each launch is what makes those two the same case.
    #
    # Applied whole rather than per missing key, and with no guard against
    # overwriting: on a root raven owns, these four roles are raven's to say, and
    # a role raven does not hold is sent empty on purpose -- suppressing a section
    # left in the file is what makes clearing a role in the UI mean anything.
    from raven_everos.config import everos_env

    env.update(everos_env())
    return env


def _require_written_port(root: Path, want: int) -> None:
    """Confirm ``[api].port`` really says ``want`` before spawning against it.

    Dropping ``--port`` made the toml the single authority on where a server
    listens, and that only holds while the file says what raven believes it
    says. Without this check a write that did not land -- a permission error
    swallowed upstream, a merge that dropped the section -- starts a server on
    the template's 8000 while every reader looks for the configured port. That
    is the exact drift the command-line override used to cause, arriving by a
    quieter route.
    """
    import tomllib

    path = Path(root) / "everos.toml"
    try:
        with path.open("rb") as fh:
            written = (tomllib.load(fh).get("api") or {}).get("port")
    except (OSError, tomllib.TOMLDecodeError) as exc:
        raise RuntimeError(f"could not read back [api] from {path}: {exc}") from exc
    if written != want:
        raise RuntimeError(f"[api] write to {path} did not take effect: expected port {want}, read back {written!r}")


_ROLE_DIGEST_FILE = ".raven-role-digest"
"""Where a spawn records the credentials it handed the server.

In the root rather than beside the pidfile: it describes the process serving
this data, and the two have to be found together or a moved config directory
turns "we do not know" into "nothing changed".
"""


def _digest_path(root: Path | str) -> Path:
    return Path(root).expanduser() / _ROLE_DIGEST_FILE


def record_role_digest(root: Path | str) -> None:
    """Remember what the server just spawned was handed.

    Best effort on purpose: a root that cannot take this file is a root that
    could not have taken ``everos.toml`` either, so the spawn has already
    failed by the time this could. Failing the start over the bookkeeping would
    trade a running server for a missing note.
    """
    from raven_everos.config import role_env_digest

    try:
        _digest_path(root).write_text(role_env_digest(), encoding="utf-8")
    except OSError as exc:
        logger.warning("everos: could not record what {} was started with: {}", root, exc)


def roles_changed_since_spawn(root: Path | str) -> bool:
    """Whether the server serving ``root`` booted on credentials raven no longer holds.

    The one thing a health probe cannot answer. EverOS builds its model clients
    in the API lifespan, so a rotated key reaches the config file and never
    reaches the running process -- and every surface stays green while memory
    fails on a revoked credential in EverOS's own log. Restarting when a save
    happens covers the saves raven can see; this covers the rest, `raven
    provider set` and a hand-edited config.json included, because every session
    passes through :func:`ensure_everos_server` on its way to memory.

    ``False`` for a root raven does not own: raven records that server's address
    and never starts or stops it, the same rule ``restart_for_config_change``
    reads.

    A missing record means the server predates this bookkeeping, which is
    exactly the install whose credentials nobody has ever compared -- so it
    restarts once, and records one on the way back up.
    """
    from raven_everos.config import everos_owned, role_env_digest

    if not everos_owned():
        return False
    try:
        recorded = _digest_path(root).read_text(encoding="utf-8").strip()
    except OSError:
        return True
    return recorded != role_env_digest()


def installed_everos_version() -> str | None:
    """The everos this raven would spawn, or ``None`` when none is installed."""
    from importlib.metadata import PackageNotFoundError, version

    try:
        return version("everos")
    except PackageNotFoundError:
        return None


def running_everos_version(base_url: str) -> str | None:
    """The version the server at ``base_url`` reports on ``/health``, or ``None``.

    ``None`` is "could not read it", not "old": liveness was settled by the
    probe before this is asked, and a payload without a version says nothing
    about staleness.
    """
    import httpx

    try:
        payload = httpx.get(f"{base_url}/health", timeout=_PROBE_TIMEOUT_S).json()
    except Exception:  # noqa: BLE001 - an unreadable version is unknown, and unknown is not stale
        return None
    found = payload.get("version") if isinstance(payload, dict) else None
    return str(found) if found else None


def stale_reason(base_url: str, root: Path | str) -> str | None:
    """Why the healthy server at ``base_url`` should not be the one this session
    uses, or ``None`` when it is fine to adopt.

    Two facts a ``/health`` 200 does not settle. Credentials: EverOS builds its
    model clients at boot, so a key rotated since never reaches the running
    process (:func:`roles_changed_since_spawn`). Version: raven reuses whatever
    answers on the port, so moving the ``everos`` pin left the old server
    serving until something unrelated restarted it, with every surface green
    and the new adapter talking to the old substrate. The running version is
    read from ``/health`` rather than from a record raven wrote at spawn, so a
    server nothing recorded is covered too.

    ``None`` for a root raven does not own: that server is the user's to
    restart, the rule ``restart_for_config_change`` reads.
    """
    from raven_everos.config import everos_owned

    if not everos_owned():
        return None
    if roles_changed_since_spawn(root):
        return "holds credentials raven has since changed"
    installed = installed_everos_version()
    running = running_everos_version(base_url)
    if installed and running and running != installed:
        return f"runs everos {running} while this raven installs {installed}"
    return None


def _start_server_if_unlocked(base_url: str) -> subprocess.Popen | None:
    """Try to acquire the startup lock and launch the server.

    Returns the child process when this process launched it, or ``None`` when
    the lock was already held (another process is spawning, so there is no child
    of ours to watch). Uses the cross-platform ``portable_lock`` so Windows does
    not crash on import.

    The handle is returned rather than discarded so the caller can tell "still
    booting" apart from "already dead" -- see :func:`ensure_everos_server`.

    The address is written into ``<root>/everos.toml`` rather than passed as
    ``--port``. A command-line override left the file describing an address
    nobody was listening on, which is how the wizard came to probe one port while
    the backend talked to another. Writing it makes the root self-describing, and
    both the child and any later reader agree by construction.
    """
    from raven_everos.config import everos_root, set_everos_api

    everos = _everos_executable()
    root = everos_root()
    parsed = urlparse(base_url)

    try:
        with file_lock(_lock_path(), blocking=False):
            # Inside the lock: losing the race means another process is already
            # spawning, and rewriting the declared address on the way out would
            # move the goalposts for a server that is starting or already up.
            # Host and port come from the address the caller asked for, so what
            # gets written is what will be probed -- one spelling, no resolver
            # disagreement between the bind and the health check. The fallbacks
            # are taken from the default URL rather than restated, so there is
            # one place that decides how loopback is spelled.
            _default = urlparse(DEFAULT_EVEROS_BASE_URL)
            want_port = int(parsed.port or _default.port or 18791)
            try:
                set_everos_api(
                    host=parsed.hostname or _default.hostname or "localhost",
                    port=want_port,
                )
            except OSError as exc:
                # Callers guard the start path with ``except RuntimeError``,
                # which is what "could not start" has always meant here. An
                # unwritable root raises OSError from the atomic write and
                # walked past all of them, ending the wizard on a traceback for
                # something the user can simply fix and retry.
                raise RuntimeError(f"could not write [api] to {root}/everos.toml: {exc}") from exc
            _require_written_port(root, want_port)
            log_path = server_log_path()
            log_path.parent.mkdir(parents=True, exist_ok=True)
            with open(log_path, "a") as log_file:
                proc = subprocess.Popen(
                    # --root on the command line rather than only inherited via
                    # EVEROS_ROOT: a server that names its own root is one `ps`
                    # away from being identified, which matters when a stale
                    # instance has to be found and stopped.
                    [everos, "server", "start", "--root", str(root)],
                    stdout=log_file,
                    stderr=subprocess.STDOUT,
                    env=_child_env(),
                    **_spawn_kwargs(),
                )
            logger.info("started everos server for {} at {} (log: {})", root, base_url, log_path)
            record = _read_pidfile()
            recorded = record.get("pid") if record and str(record.get("root")) == str(root) else None
            if isinstance(recorded, int) and _is_everos_server(recorded):
                # Two starts inside one boot window: the lock above covers the
                # spawn, not the boot, and this child will die on the OME lock.
                # On Windows the pidfile is the only way back to the first one,
                # so the loser must not put its own pid there.
                logger.info(
                    "everos pidfile still names a live server ({}); not replacing it with {}", recorded, proc.pid
                )
            else:
                _write_pidfile(proc.pid, base_url=base_url, root=root)
            record_role_digest(root)
            return proc
    except LockTimeoutError:
        logger.debug("everos server startup lock held by another process; skipping spawn")
        return None


def _spawn_kwargs() -> dict[str, Any]:
    """A session (POSIX) or process group (Windows) of the server's own.

    POSIX: a Ctrl-C at the gateway's terminal is not delivered to the server
    too. Windows: the group is an address, not a shield -- its id is the pid,
    which is what lets ``stop_pid`` send Ctrl-Break to this server alone. A
    Ctrl-C at the gateway's console still reaches it (measured: both stop, the
    server logging a clean shutdown), and the next gateway starts one again.
    """
    if sys.platform == "win32":
        return {"creationflags": subprocess.CREATE_NEW_PROCESS_GROUP}
    return {"start_new_session": True}


async def ensure_everos_server(
    base_url: str,
    *,
    timeout: float = 10.0,
    on_wait: Callable[[], None] | None = None,
    on_proc: Callable[[subprocess.Popen], None] | None = None,
) -> subprocess.Popen | None:
    """Make sure a server is answering at ``base_url``, starting one if not.

    ``base_url`` is required on purpose. It used to default to
    ``DEFAULT_EVEROS_BASE_URL``, which let the onboard wizard probe 18791 while
    the memory backend read ``plugins.config`` and used whatever address was
    configured there. On a machine that had moved everos off the default port
    the wizard then decided nothing was running, spawned a second instance, and
    that instance died on the OME jobstore lock the first one already held --
    reported to the user as a startup timeout blaming a missing install. A default
    here means "forgot to read the config" is a silent runtime bug rather than a
    signature error, so there is none.

    ``timeout`` is a budget for how long a caller is willing to make the user
    wait, not a failure detector. Once the poll loop watches the child's exit
    code, a boot that cannot succeed is reported in about a second regardless of
    this value, so the only thing left to size is the wait itself. Overrunning it
    is cheap: the child keeps booting, this session goes without long-term
    memory, and the next one finds a healthy server -- so a small budget costs at
    most one session and heals itself, while a large one blocks every first
    session of a machine's uptime. Measured cold start on a small store is
    around two seconds.

    ``on_proc`` receives the spawned child the moment it exists, so a caller
    still holds it when this function goes on to raise.

    ``on_wait`` fires once, only when an actual boot is about to be waited on --
    never when a server is already answering. That lets a caller narrate the
    wait without adding noise to the common case where there is nothing to wait
    for.
    """
    if await asyncio.to_thread(_probe_health, base_url):
        speaks_api = await asyncio.to_thread(_speaks_our_api, base_url)
        if speaks_api is False:
            # Alive, ours by address, and unable to serve us. Adopting it is what
            # makes the failure silent, so refuse instead and say which port.
            raise RuntimeError(
                f"an EverOS server is running at {base_url} but does not serve "
                f"{_API_PROBE_PATH}, so it is too old for this raven. Stop it and let "
                f"raven start its own, or upgrade that server to match."
            )
        if speaks_api is None:
            raise EverosStillStartingError(
                f"EverOS server at {base_url} answered /health but timed out or failed on {_API_PROBE_PATH} probe."
            )
        from raven_everos.config import everos_root

        root = everos_root()
        stale = await asyncio.to_thread(stale_reason, base_url, root)
        if stale is None:
            logger.info("everos server already running at {}", base_url)
            return None
        # Precheck before the stop, the order `restart_for_config_change` reads:
        # a replacement that cannot boot must not cost the machine the server it
        # already has. A stale credential or an older version serves most of
        # what memory asks; no server serves none of it.
        block = await asyncio.to_thread(precheck_spawn)
        if block:
            logger.warning(
                "everos at {} {}, and a replacement could not start ({}); leaving the old one serving",
                base_url,
                stale,
                block,
            )
            return None
        logger.info("everos at {} {}; restarting", base_url, stale)
        outcome = await asyncio.to_thread(stop_for_reload, root)
        if outcome is StopOutcome.STILL_DRAINING:
            # The request is out and cannot be taken back: the server has closed
            # its port and is finishing what it had. Adopting it would report
            # memory over a process that no longer answers, and nothing would
            # start another once it is gone. Refusing leaves the caller probing,
            # and its probe starts one the moment the lock is free.
            raise RuntimeError(
                f"everos at {base_url} {stale} and is still shutting down; a new one starts once it has finished"
            )
        if outcome is not StopOutcome.STOPPED:
            # ``None`` counts as a failure here and does not in
            # ``restart_for_config_change``: that one may run with nothing
            # serving, while the probe two lines up already found a healthy
            # server. So ``None`` means the lock could not name it, not that it
            # is absent -- and falling through to the spawn would leave the old
            # process holding the port while ``ensure`` probes its ``/health``
            # and reports success for a credential that never took.
            logger.warning(
                "everos at {} {} and could not be replaced: {}",
                base_url,
                stale,
                _STOP_REASON.get(outcome, "the process serving it could not be identified"),
            )
            return None

    # Only on the spawn path. The probe above says a server is answering, not
    # that its credentials work: /health never touches a model, which is why a
    # revoked key survives there unnoticed and `roles_changed_since_spawn` has
    # to ask raven's own config instead.
    _require_llm_configured()

    # A machine whose per-user inotify cap is exhausted cannot hold a spawned
    # server: its watcher dies at boot with an OSError the log buries. Catch it
    # here -- raising the cap when this process may, failing with the commands
    # when it may not -- instead of spawning a child that cannot start.
    inotify_block = await asyncio.to_thread(_inotify_gate)
    if inotify_block:
        raise RuntimeError(inotify_block)

    if on_wait is not None:
        on_wait()

    proc = await asyncio.to_thread(_start_server_if_unlocked, base_url)
    # Handed over as soon as it exists, not only on the success return: a child
    # that dies during boot makes this function raise, and a caller that learns
    # of the handle only from the return value cannot then tell "already dead"
    # from "still starting" -- which is the distinction it needs most.
    if proc is not None and on_proc is not None:
        on_proc(proc)

    elapsed = 0.0
    while elapsed < timeout:
        await asyncio.sleep(_POLL_INTERVAL)
        elapsed += _POLL_INTERVAL
        if await asyncio.to_thread(_probe_health, base_url):
            logger.info("everos server ready at {}", base_url)
            return proc
        # A dead child will never answer, so stop waiting on it. Without this
        # the caller paid the full timeout for a process that exited in under a
        # second -- once per session, silently. ``proc`` is None only when
        # another process holds the startup lock, in which case there is no
        # child of ours to inspect and polling health is all we can do.
        if proc is not None and proc.poll() is not None:
            detail = await asyncio.to_thread(_last_error_line)
            if "inotify" in detail.lower():
                hint = await asyncio.to_thread(_inotify_gate)
                if hint:
                    detail = f"{detail} {hint}"
            raise RuntimeError(
                f"EverOS server exited with code {proc.returncode} while starting at {base_url}. "
                + (f"{detail} " if detail else "")
                + f"Full log: {server_log_path()}"
            )

    # Not phrased as a failure: the process is up and still booting, which is
    # what the caller should tell the user and what the next probe will find.
    raise EverosStillStartingError(
        f"EverOS server is still starting at {base_url} after {timeout}s. "
        f"If it never comes up, check that port {_extract_port(base_url)} is free "
        f"and see {server_log_path()}"
    )


# The wording a stop that did not finish reaches the user with. Held beside
# StopOutcome rather than at each caller: the wizard and the settings page were
# the two callers, and the day they disagreed about what "still draining" means
# is the day one of them starts explaining a different event.
_STOP_REASON: dict[StopOutcome, str] = {
    StopOutcome.SIGNAL_FAILED: "the stop signal could not be delivered",
    StopOutcome.STILL_DRAINING: "it is still finishing memory work",
    StopOutcome.NOT_OURS: "the process serving this directory is not one raven started",
}


def precheck_spawn() -> str | None:
    """``None`` when a spawn could succeed, else why it could not.

    The two refusals :func:`ensure_everos_server` makes before it spawns, asked
    without spawning anything. A restart has to know the answer *first*: stopping
    a healthy server and then finding the replacement cannot boot leaves the
    machine with no memory service at all, and nothing here would bring one
    back -- spawning happens in ``EverosBackend.start()``, once per session.
    """
    try:
        _require_llm_configured()
    except EverosNotConfiguredError as exc:
        return str(exc)
    return _inotify_gate()


def stop_for_reload(root: Path | str) -> StopOutcome | None:
    """Stop the server serving ``root``. ``None`` when nothing is.

    ``lock_holder`` + ``stop_pid`` and no screen output, so the wizard and the
    settings page act on one answer rather than two. EverOS builds its model
    clients in the API lifespan, so a process already running keeps the models it
    booted with: without this, a rewritten configuration is inert until some
    unrelated restart, with nothing saying so.

    The pid the lock named, not the one the pidfile remembers -- asking the
    pidfile would report ``NOT_OURS`` about the process just identified, which is
    the state the lock lookup exists to get out of.
    """
    holder = lock_holder(root, with_port=False)
    if holder is None:
        return None
    return stop_pid(holder.pid)


async def restart_for_config_change(
    root: Path | str, base_url: str, *, on_result: Callable[[bool, str | None], None]
) -> None:
    """Apply a configuration that was just written.

    Order is load-bearing: the precheck runs before the stop, so a restart that
    cannot succeed leaves the old server serving. Stopped-and-not-started is the
    one genuinely bad state -- spawning happens only in ``EverosBackend.start()``,
    so nothing in this session would bring it back.

    A stop that does not reach STOPPED must not fall through to the spawn:
    ``ensure_everos_server`` would find the old server answering, adopt it, and
    report success for a configuration that never took -- this function's own bug,
    arriving by a different door.

    ``on_result`` is called exactly once, success included. A page that is only
    told about failures cannot clear the banner a failure left behind.
    """
    run_id = f"{os.getpid()}-{time.monotonic_ns():x}"
    logger.info("everos restart {} begin (root={}, base_url={})", run_id, root, base_url)
    from raven_everos.config import everos_owned

    if not everos_owned():
        # `_require_owned` sits on the write primitives so a new caller cannot
        # opt out of it. This is a new caller and it is not a write primitive,
        # so it did: the embedding role is exempt from the ownership gate by
        # design, which let a save on a user-managed root reach the stop and
        # SIGTERM the server that root belongs to. `everos_owned`'s own
        # docstring is the rule -- "never start or stop the process".
        logger.info("everos restart {} end: the root is the user's, nothing stopped", run_id)
        on_result(
            False,
            "the EverOS you manage was not restarted: raven records its address and "
            "never starts or stops it. Restart it yourself to pick this up.",
        )
        return
    try:
        block = await asyncio.to_thread(precheck_spawn)
        if block:
            logger.info("everos restart {} end: precheck refused, server left running", run_id)
            on_result(False, block)
            return
        outcome = await asyncio.to_thread(stop_for_reload, root)
        if outcome is not None and outcome is not StopOutcome.STOPPED:
            logger.info("everos restart {} end: stop returned {}", run_id, outcome.value)
            on_result(False, _STOP_REASON.get(outcome, "it did not stop"))
            return
        if outcome is None and await asyncio.to_thread(_probe_health, base_url):
            # Something answers on the address and the lock could not name it
            # (a lookup that failed, a pidfile lost on Windows). ``ensure`` would
            # adopt it, and this chain would report the save as applied over a
            # server still running the old configuration.
            logger.info("everos restart {} end: a server answers but could not be identified", run_id)
            on_result(
                False,
                "the process serving it could not be identified, so it was not restarted; "
                "restart the memory service yourself to pick this up.",
            )
            return
        try:
            await ensure_everos_server(base_url)
        except Exception as exc:  # noqa: BLE001 - every startup failure is the page's to show
            logger.info("everos restart {} end: {}", run_id, exc)
            on_result(False, str(exc))
            return
        logger.info("everos restart {} end: serving at {}", run_id, base_url)
        on_result(True, None)
    except BaseException:
        # Cancellation included: a chain that stops mid-way without saying so
        # leaves the banner on whatever the last run put there.
        logger.info("everos restart {} end: abandoned", run_id)
        raise


__all__ = [
    "DEFAULT_EVEROS_BASE_URL",
    "ProbeVerdict",
    "probe_health",
    "server_starts_on_demand",
    "EverosBinaryMissingError",
    "EverosNotConfiguredError",
    "LockHolder",
    "StopOutcome",
    "ensure_everos_server",
    "lock_holder",
    "precheck_spawn",
    "record_role_digest",
    "restart_for_config_change",
    "roles_changed_since_spawn",
    "stop_for_reload",
    "stop_pid",
]
