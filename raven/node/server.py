"""The machine side: a daemon that runs the host's agents and answers its file calls, outliving any one connection.

Started on a registered machine by the host's relay (``python -I -m raven.node
--attach --dir <node dir>``, over ssh) when none is up, and spoken to over a
unix socket under that directory; or, for tests and as a fallback, on this
process's stdin and stdout (``--stdio``). A request is a JSON-RPC 2.0 object
on one line; its answer is one line back. Each file call runs the very tool
the host would run on its own disk -- ``read_file``, ``list_dir``, ``find``,
``grep`` -- so a read of a remote file comes back exactly as a local one
would: the same line numbers, the same limits, the same footer.

An agent the host starts here (``agent/launch``) runs in its own process group,
in the login environment this daemon captures once at its first need, under a
*task* id of the host's. Its ACP frames travel as ``agent/frame``
notifications on a channel of the connection that asked (a CLI agent's output
lines the same way, and its prompt the other way as ``agent/stdin``, which
also closes its stdin), and are kept in the
task's record on disk as they arrive -- so when that connection goes, the
agent keeps running, and the next connection takes the task over from the
frame the host last read (``agent/attach``). Ending a task ends its whole
process tree, the commands the agent put in the background or in a session
of its own included. Only ``--stdio`` ties the agents to the connection.

An MCP server the host lends an agent here is reached through this daemon:
the agent runs the install's bridge (``python -I -m raven.node --mcp``) as a
stdio server, the bridge connects to the socket and opens a *stream* for its
task, and the daemon relays the pieces of each frame between the bridge and
the host holding the task (``mcp/open``, ``mcp/frame``, ``mcp/close``),
keeping nothing. Which task a bridge is, the daemon tells by the process that
connected: its parent chain reaches the agent the daemon started, and every
task here runs as this one user, so nothing a bridge says or holds could tell
them apart. A stream ends with either end, or with the task.

Deliberately small. It imports the file tools and nothing that talks to a
model, reads a config or opens a network port, so a machine needs Python
3.12 and the packages in :data:`raven.node.protocol.REQUIREMENTS` beside
Raven's own code, not the whole of Raven's dependencies (about 1 GB,
measured 2026-10-10).

Requests run concurrently and are answered as they finish; what an agent
writes is forwarded as it arrives. One lock per connection orders its lines.
"""

from __future__ import annotations

import asyncio
import base64
import contextlib
import fcntl
import hashlib
import json
import os
import platform
import re
import shlex
import shutil
import signal
import socket
import stat as filemode
import struct
import subprocess
import sys
import tempfile
import threading
import time
import uuid
from collections.abc import Awaitable, Callable, Iterator
from functools import partial
from pathlib import Path
from typing import Any, BinaryIO

from raven.node import bundle, protocol
from raven.node.gateway_config import GatewayConfig
from raven.node.gateway_dispatch import Dispatch
from raven.node.gateway_process import GatewayProcess, GatewayUnavailableError
from raven.node.model_gateway import (
    ContractError,
    Device,
    DispatchStatus,
    Grant,
    GrantInstall,
    GrantReceipt,
    GrantTarget,
    Refusal,
    UsageAck,
    UsagePull,
    public_params,
)
from raven.utils import mirrors
from raven.utils.acp_redaction import GatewayFrames
from raven.utils.gateway_opencode import AUTH_VARIABLE, private_env, settings

_PARSE_ERROR = -32700
_INVALID_REQUEST = -32600
_METHOD_NOT_FOUND = -32601
_INVALID_PARAMS = -32602
_INTERNAL_ERROR = -32603

#: A request line the node will read; a file call is a few hundred bytes, a
#: chunk of a file sent for writing about 1.4 MB.
_LINE_LIMIT = 2 * 1024 * 1024

#: What an agent may put on one stdout line before the node stops reading it:
#: the frame the ACP stdio protocol allows, and what the host reads.
_AGENT_LINE_LIMIT = 8 * 1024 * 1024

#: Login shells whose ``-lic`` reads the profile and rc chain an interactive
#: session does and prints nothing of its own on the way: the two the host
#: drives for its own agents (``raven.agent.subagent.backends.env``). A user
#: of any other shell gets the environment ssh started this node with.
_DRIVABLE_SHELLS = frozenset({"bash", "zsh"})
#: Enough PATH to find ``env`` when ssh gave the node none.
_BOOTSTRAP_PATH = "/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin"
_CAPTURE_TIMEOUT_S = 15.0

#: How long an agent gets to leave on its own after its stdin closes, before
#: its group is ended.
_CLOSE_GRACE_S = 3.0
#: How long the node waits for an ended group to be reaped on its way out.
_END_WAIT_S = 2.0
#: How long the last answers get to reach a host that has hung up.
_ANSWER_DRAIN_S = 1.0


class _RefusedError(Exception):
    """A request answered with a JSON-RPC error rather than a result."""

    def __init__(self, code: int, message: str) -> None:
        super().__init__(message)
        self.code = code
        self.message = message


def _text(params: dict[str, Any], name: str, *, default: str | None = None) -> str:
    value = params.get(name, default)
    if not isinstance(value, str) or not value.strip():
        raise _RefusedError(_INVALID_PARAMS, f"{name} must be a non-empty string")
    return value


def _number(params: dict[str, Any], name: str, default: int | None = None) -> int | None:
    value = params.get(name, default)
    if value is None:
        return None
    if isinstance(value, bool) or not isinstance(value, int):
        raise _RefusedError(_INVALID_PARAMS, f"{name} must be a whole number")
    return value


def _flag(params: dict[str, Any], name: str) -> bool:
    value = params.get(name, False)
    if not isinstance(value, bool):
        raise _RefusedError(_INVALID_PARAMS, f"{name} must be true or false")
    return value


def _argv(params: dict[str, Any]) -> list[str]:
    try:
        argv = shlex.split(_text(params, "command"))
    except ValueError as exc:
        raise _RefusedError(_INVALID_PARAMS, f"command cannot be parsed: {exc}") from None
    if not argv:
        raise _RefusedError(_INVALID_PARAMS, "command is empty")
    return argv


def _env(params: dict[str, Any]) -> dict[str, str]:
    extra = params.get("env") or {}
    if not isinstance(extra, dict) or not all(isinstance(k, str) and isinstance(v, str) for k, v in extra.items()):
        raise _RefusedError(_INVALID_PARAMS, "env must be an object of strings")
    return dict(extra)


def _roots(params: dict[str, Any]) -> tuple[Path, ...]:
    """The directories this call may touch, as given, made absolute on this machine.

    Required and never empty: the file tools read an empty fence as "no fence",
    so a call that named none would reach the whole disk.
    """
    raw = params.get("roots")
    if not isinstance(raw, list) or not raw or not all(isinstance(r, str) and r.strip() for r in raw):
        raise _RefusedError(_INVALID_PARAMS, "roots must be a non-empty list of directories")
    out = []
    for root in raw:
        path = Path(root.strip()).expanduser()
        if not path.is_absolute():
            raise _RefusedError(_INVALID_PARAMS, f"root {root!r} is not an absolute directory")
        out.append(path)
    return tuple(out)


def _tool(cls: Any, params: dict[str, Any]) -> Any:
    """One of Raven's file tools, fenced to this call's roots.

    Relative paths resolve against the home directory, as a path after the
    colon in ``host:path`` does for scp. ``follow_binding=False``: there is no
    turn here whose working directory could widen the fence.
    """
    return cls(workspace=Path.home(), allowed_dirs=_roots(params), follow_binding=False)


def _answer(value: Any) -> dict[str, Any]:
    """A tool's return value as the wire carries it: the text, an image's blocks, a write's diff."""
    if isinstance(value, str):
        return {"text": value}
    out: dict[str, Any] = {
        "text": value.model_text,
        "display": value.display_text,
        "ok": bool(value.ok),
        "blocks": list(getattr(value, "blocks", None) or []),
    }
    if getattr(value, "diff", None) is not None:
        out["diff"] = value.diff
    change = getattr(value, "file_change", None)
    if change is not None:
        out["file_change"] = {"path": change.path, "after": change.after, "before": change.before}
    return out


def _fenced(params: dict[str, Any]) -> Path:
    """The call's path placed on this machine, inside its roots, whether or not it exists yet.

    The same resolution the file tools make (symlinks followed, the roots
    checked after), for the calls that are not a tool: a stat, a chunk, a
    change listing.
    """
    from raven.agent.tools.filesystem import resolve_path

    try:
        return resolve_path(_text(params, "path"), Path.home(), _roots(params))
    except PermissionError as exc:
        raise _RefusedError(_INVALID_PARAMS, str(exc)) from None


def _sha256(path: Path) -> str:
    hasher = hashlib.sha256()
    with path.open("rb") as handle:
        for block in iter(lambda: handle.read(protocol.CHUNK), b""):
            hasher.update(block)
    return hasher.hexdigest()


def _as_it_is(path: Path) -> str:
    """How ``fs/write``'s ``expect`` names a file's state: its digest, or ``absent``."""
    return _sha256(path) if path.is_file() else "absent"


async def _hello(params: dict[str, Any]) -> dict[str, Any]:
    asked = params.get("protocol")
    if asked is not None and asked != protocol.PROTOCOL:
        raise _RefusedError(_INVALID_REQUEST, f"this node speaks protocol {protocol.PROTOCOL}, not {asked!r}")
    from raven import __version__
    from raven.agent.tools.file_search import _resolve_rg

    return {
        "protocol": protocol.PROTOCOL,
        "version": __version__,
        "digest": bundle.digest(),
        "python": platform.python_version(),
        "os": platform.system(),
        "home": str(Path.home()),
        "pid": os.getpid(),
        # Whether ``grep`` runs rg here or Raven's own Python search: the two
        # differ on regex corners, and the host may want to say which ran.
        "rg": _resolve_rg() is not None,
        "limits": {"agents": protocol.MAX_AGENTS, "line": _LINE_LIMIT},
    }


async def _ping(params: dict[str, Any]) -> dict[str, Any]:
    return {"t": params.get("t")}


async def _read(params: dict[str, Any]) -> dict[str, Any]:
    from raven.agent.tools.filesystem import ReadFileTool

    tool = _tool(ReadFileTool, params)
    path = _text(params, "path")
    out = _answer(
        await tool.execute(
            path,
            offset=_number(params, "offset", 1) or 1,
            limit=_number(params, "limit"),
            char_offset=_number(params, "char_offset", 0) or 0,
        )
    )
    # The whole file's digest beside the page read, so a later write of the
    # whole file can say what it expects to replace (``fs/write``, ``expect``).
    try:
        placed = tool._resolve(path)
    except PermissionError:
        return out
    if placed.is_file():
        out["sha256"] = _sha256(placed)
    return out


async def _list(params: dict[str, Any]) -> dict[str, Any]:
    from raven.agent.tools.filesystem import ListDirTool

    tool = _tool(ListDirTool, params)
    return _answer(
        await tool.execute(
            _text(params, "path"), recursive=_flag(params, "recursive"), max_entries=_number(params, "max_entries")
        )
    )


async def _find(params: dict[str, Any]) -> dict[str, Any]:
    from raven.agent.tools.file_search import FindTool

    tool = _tool(FindTool, params)
    return _answer(
        await tool.execute(
            _text(params, "pattern"), path=_text(params, "path", default="."), limit=_number(params, "limit")
        )
    )


async def _grep(params: dict[str, Any]) -> dict[str, Any]:
    from raven.agent.tools.file_search import GrepTool

    tool = _tool(GrepTool, params)
    glob = params.get("glob")
    if glob is not None and not isinstance(glob, str):
        raise _RefusedError(_INVALID_PARAMS, "glob must be a string")
    mode = params.get("output_mode", "content")
    if not isinstance(mode, str):
        raise _RefusedError(_INVALID_PARAMS, "output_mode must be a string")
    return _answer(
        await tool.execute(
            _text(params, "pattern"),
            path=_text(params, "path", default="."),
            glob=glob,
            output_mode=mode,
            case_insensitive=_flag(params, "case_insensitive"),
            context=_number(params, "context", 0) or 0,
            limit=_number(params, "limit"),
        )
    )


async def _stat(params: dict[str, Any]) -> dict[str, Any]:
    """What is at a path: whether it exists, what kind, how big, when it changed, and on request its digest."""
    path = _fenced(params)
    try:
        st = path.stat()
    except FileNotFoundError:
        return {"exists": False, "kind": "missing", "size": 0, "mtime": None}
    except OSError as exc:
        raise _RefusedError(_INTERNAL_ERROR, f"could not stat {path}: {exc.strerror or exc}") from None
    if filemode.S_ISDIR(st.st_mode):
        kind = "dir"
    elif filemode.S_ISREG(st.st_mode):
        kind = "file"
    else:
        kind = "other"
    out: dict[str, Any] = {"exists": True, "kind": kind, "size": st.st_size, "mtime": st.st_mtime}
    if kind == "file" and _flag(params, "hash"):
        out["sha256"] = _sha256(path)
    return out


async def _write(params: dict[str, Any]) -> dict[str, Any]:
    """The host's ``write_file`` on this machine.

    ``expect`` is the file as the host last read it -- its digest, or
    ``absent`` -- and a file that is not so any more is left alone, with
    :data:`raven.node.protocol.CHANGED`. The check and the write run in one
    worker thread, alone among the whole-file calls (:func:`_apart`,
    :class:`_FileGate`), so no other write comes between them and no read
    lands inside them: what was checked is what is written over, and the
    loop is not held while a whole file is hashed.
    """
    from raven.agent.tools.filesystem import WriteFileTool

    tool = _tool(WriteFileTool, params)
    path = _text(params, "path")
    content = params.get("content")
    if not isinstance(content, str):
        raise _RefusedError(_INVALID_PARAMS, "content must be a string")
    mode = params.get("mode", "overwrite")
    if not isinstance(mode, str):
        raise _RefusedError(_INVALID_PARAMS, "mode must be a string")
    expect = params.get("expect")
    if expect is not None:
        if not isinstance(expect, str):
            raise _RefusedError(_INVALID_PARAMS, "expect must be a digest or 'absent'")
        try:
            placed = tool._resolve(path)
        except PermissionError as exc:
            return {"text": f"Error: {exc}"}
        if _as_it_is(placed) != expect.strip().lower():
            raise _RefusedError(protocol.CHANGED, f"{placed} changed after it was read; nothing was written")
    return _answer(await tool.execute(path, content, mode=mode))


async def _edit(params: dict[str, Any]) -> dict[str, Any]:
    """The host's ``edit_file`` on this machine: one read, the replacement, one write, with nothing between (alone among the whole-file calls, :func:`_apart`)."""
    from raven.agent.tools.filesystem import EditFileTool

    tool = _tool(EditFileTool, params)
    new_text = params.get("new_text")
    if not isinstance(new_text, str):
        raise _RefusedError(_INVALID_PARAMS, "new_text must be a string")
    return _answer(
        await tool.execute(
            _text(params, "path"), _text(params, "old_text"), new_text, replace_all=_flag(params, "replace_all")
        )
    )


async def _pull(params: dict[str, Any]) -> dict[str, Any]:
    """One chunk of a file the host fetches; the first chunk carries the whole file's digest."""
    path = _fenced(params)
    if not path.is_file():
        raise _RefusedError(_INVALID_PARAMS, f"{path} is not a file on this machine")
    offset = _number(params, "offset", 0) or 0
    length = _number(params, "length", protocol.CHUNK) or protocol.CHUNK
    if offset < 0 or not 0 < length <= protocol.CHUNK:
        raise _RefusedError(_INVALID_PARAMS, f"offset must be a whole number and length between 1 and {protocol.CHUNK}")
    try:
        size = path.stat().st_size
        with path.open("rb") as handle:
            handle.seek(offset)
            data = handle.read(length)
        out: dict[str, Any] = {
            "data": base64.b64encode(data).decode("ascii"),
            "total": size,
            "eof": offset + len(data) >= size,
        }
        if offset == 0:
            out["sha256"] = _sha256(path)
    except OSError as exc:
        raise _RefusedError(_INTERNAL_ERROR, f"could not read {path}: {exc.strerror or exc}") from None
    return out


async def _session_dir(params: dict[str, Any]) -> dict[str, Any]:
    """Make the session directory the host names and say where it is, as this machine resolves it.

    The name is the host's: it knows the agent's root and the handle's safe
    spelling. ``since`` is this machine's clock as the directory is made, so a
    later listing of what changed can be asked for what came after.
    """
    path = Path(_text(params, "path")).expanduser()
    try:
        path.mkdir(parents=True, exist_ok=True)
    except OSError as exc:
        raise _RefusedError(_INTERNAL_ERROR, f"could not make {path}: {exc.strerror or exc}") from None
    return {"path": str(path.resolve()), "since": time.time()}


async def _probe_machine(params: dict[str, Any]) -> dict[str, Any]:
    """One look at this machine: room, Python, shell, uv, load."""
    disk: dict[str, int | None] = {}
    for where in (Path.home(), Path.cwd()):
        try:
            disk[str(where)] = shutil.disk_usage(where).free // 1024
        except OSError:
            disk[str(where)] = None
    try:
        load: list[float] | None = [round(x, 2) for x in os.getloadavg()]
    except (AttributeError, OSError):
        load = None
    return {
        "disk_free_kb": disk,
        "python": platform.python_version(),
        "shell": os.environ.get("SHELL", ""),
        "uv": shutil.which("uv") or "",
        "load": load,
    }


# --- what the node starts ---------------------------------------------------------


def capture_login_env() -> dict[str, str]:
    """This machine user's login environment, as a shell session would have it.

    Taken the way the host takes its own: one ``-lic env -0`` of the login
    shell, so an rc file's exports (nvm, a local bin dir) are in it and
    whatever the rc file prints is not. Over the environment ssh started this
    node with, not a minimal base: that environment is already the login one
    PAM and sshd made (an ``/etc/environment`` PATH holding the machine's
    conda, measured 2026-10-12), and the profile only adds to it. A login
    shell this cannot drive, or a capture that fails, leaves it as it is.
    """
    shell = os.environ.get("SHELL", "").strip()
    if not shell or os.path.basename(shell) not in _DRIVABLE_SHELLS:
        return dict(os.environ)
    base = dict(os.environ)
    base.setdefault("PATH", _BOOTSTRAP_PATH)
    try:
        done = subprocess.run(
            [shell, "-lic", "env -0"],
            env=base,
            capture_output=True,
            stdin=subprocess.DEVNULL,
            timeout=_CAPTURE_TIMEOUT_S,
            # ``-i`` reaches for a controlling terminal; a session of its own
            # gives it none to take over.
            start_new_session=True,
        )
    except (OSError, subprocess.SubprocessError):
        return dict(os.environ)
    captured = {
        key: value
        for key, sep, value in (entry.partition("=") for entry in done.stdout.decode("utf-8", "replace").split("\0"))
        if key and sep
    }
    if done.returncode != 0 or not captured.get("PATH"):
        return dict(os.environ)
    return captured


def _process_table() -> dict[int, int]:
    """Every process on this machine by its parent, as ``ps`` sees them now; empty when ``ps`` cannot be asked."""
    ps = shutil.which("ps") or "/bin/ps"
    try:
        done = subprocess.run([ps, "-A", "-o", "pid=,ppid="], capture_output=True, text=True, timeout=5)
    except (OSError, subprocess.SubprocessError):
        return {}
    table: dict[int, int] = {}
    for line in done.stdout.splitlines():
        parts = line.split()
        if len(parts) >= 2 and parts[0].isdigit() and parts[1].isdigit():
            table[int(parts[0])] = int(parts[1])
    return table


def _descendants(pid: int) -> list[int]:
    """Every process under ``pid`` by parent chain, as ``ps`` sees them now."""
    children: dict[int, list[int]] = {}
    for child, parent in _process_table().items():
        children.setdefault(parent, []).append(child)
    out: list[int] = []
    stack = [pid]
    while stack:
        for child in children.get(stack.pop(), []):
            out.append(child)
            stack.append(child)
    return out


def _end_tree(pid: int) -> None:
    """End ``pid``, the process group it leads and every process under it, in that group or out of it.

    The descendants are found before the first signal: afterwards they are
    init's, and the tree that said whose they were is gone. Out of the group
    is the case that matters: an agent may put a command in a session of its
    own -- Claude Code's shell tool does (measured 2026-10-12: a loop it
    started outlived the group's SIGKILL) -- and that session's group goes
    with it. The node's own group is never signalled, whatever is found in
    it: a descendant there is ended by itself.
    """
    strays = _descendants(pid)
    own = os.getpgrp()
    if pid != own:
        with contextlib.suppress(ProcessLookupError, PermissionError):
            os.killpg(pid, signal.SIGKILL)
    for stray in strays:
        try:
            group = os.getpgid(stray)
        except (ProcessLookupError, PermissionError):
            continue
        if group not in (pid, own):
            with contextlib.suppress(ProcessLookupError, PermissionError):
                os.killpg(group, signal.SIGKILL)
        with contextlib.suppress(ProcessLookupError, PermissionError):
            os.kill(stray, signal.SIGKILL)
    with contextlib.suppress(ProcessLookupError, PermissionError):
        os.kill(pid, signal.SIGKILL)


#: Under the node directory the host registered (``--dir``): the socket and
#: lock of each install under ``run/``, the task records under ``tasks/``, the
#: daemon's own log under ``log/``.
RUN_DIR, TASKS_DIR, LOG_DIR = "run", "tasks", "log"


def task_record_dir(root: Path, task_id: str) -> Path:
    """Where the daemon under ``root`` keeps the record of ``task_id``: its frames, its stderr, its state."""
    return root / TASKS_DIR / task_id


def _peer_pid(sock: Any) -> int | None:
    """The pid of the process at the other end of a unix socket, as the system reports it; ``None`` where it does not.

    What tells one task's bridge from another's. Not anything the bridge
    says or holds: every task here runs as this one user, so any of them
    could say a name or read a file. The process that connected is the
    system's word, and its parent chain leads to the agent the daemon
    started (:meth:`Daemon.task_of`). macOS answers ``LOCAL_PEERPID``, Linux
    ``SO_PEERCRED``; a system that answers neither opens no stream.
    """
    try:
        if sys.platform == "darwin":
            (pid,) = struct.unpack("i", sock.getsockopt(0, 0x002, 4))  # SOL_LOCAL, LOCAL_PEERPID
        elif hasattr(socket, "SO_PEERCRED"):
            pid, _uid, _gid = struct.unpack("3i", sock.getsockopt(socket.SOL_SOCKET, socket.SO_PEERCRED, 12))
        else:
            return None
    except (OSError, ValueError, AttributeError, struct.error):
        return None
    return pid if pid > 0 else None


#: How long a daemon with no connection and no running task waits before it
#: leaves; the next relay starts it again.
IDLE_EXIT_S = 600.0
_IDLE_CHECK_S = 15.0
#: What a task's record says its agent ended with when the daemon that ran it
#: went first: the host reads it the way it reads a lost link.
LOST_RC = -1

#: What a task's record says, as ``reason``, when the daemon that ran it went
#: first: the host hands the sentence on as the agent's end.
RESTARTED_AGENT_ENDED = (
    "the Raven node on this machine was restarted while the agent ran; nothing could read the agent's output "
    "any more, so it was ended"
)
RESTARTED_AGENT_GONE = "the Raven node on this machine was restarted while the agent ran, and the agent is gone"

_PR_SET_PDEATHSIG = 1
_PRCTL: Any = None
if sys.platform == "linux":
    try:
        import ctypes

        _PRCTL = ctypes.CDLL(None, use_errno=True).prctl
    except (OSError, AttributeError):  # pragma: no cover - a libc without prctl
        _PRCTL = None


def _sign_death_pact() -> None:
    """In the child between fork and exec: one libc call, nothing imported, nothing locked."""
    _PRCTL(_PR_SET_PDEATHSIG, int(signal.SIGTERM), 0, 0, 0)  # pragma: no cover - runs in the forked child


def _death_pact() -> dict[str, Any]:
    """How an agent is tied to the daemon's life on Linux: ``preexec_fn`` for its start, or nothing elsewhere.

    A daemon killed outright (``kill -9``) leaves its agents writing to pipes
    nobody reads, under a record that still says ``running``. On Linux the
    agent is told the moment the daemon's thread is gone (``PR_SET_PDEATHSIG``,
    a SIGTERM, the signal a cancel sends first); everywhere the next daemon
    ends what is left and says so (:meth:`Daemon.recover`). ``preexec_fn``
    runs in the forked child: the daemon's only other thread is the one that
    captured the login environment, idle by the time any agent starts.
    """
    return {"preexec_fn": _sign_death_pact} if _PRCTL is not None else {}


def _born(pid: int) -> str | None:
    """A mark of when ``pid`` started: the same for the same process, another for a later one given its number.

    Linux's start tick from ``/proc`` where there is one; elsewhere the start
    time ``ps`` prints, to the second. ``None`` when neither can be read.
    """
    try:
        with open(f"/proc/{pid}/stat", encoding="utf-8", errors="replace") as handle:
            # The fields after the parenthesised name: state first, the start tick 20th.
            after_name = handle.read().rpartition(")")[2].split()
        return f"tick:{int(after_name[19])}"
    except (OSError, IndexError, ValueError):
        pass
    ps = shutil.which("ps") or "/bin/ps"
    try:
        done = subprocess.run([ps, "-o", "lstart=", "-p", str(pid)], capture_output=True, text=True, timeout=5)
    except (OSError, subprocess.SubprocessError):
        return None
    text = " ".join(done.stdout.split())
    return f"lstart:{text}" if done.returncode == 0 and text else None


def _still_ours(pid: int, command: Any, born: Any) -> bool:
    """Whether ``pid`` is still the agent a record names.

    Three marks, all required: alive and the leader of its own process group
    (as every agent is started, in a session of its own), running the
    command the record says, and started when the record says (``born``,
    :func:`_born`). A pid that has moved on to another process fails the
    last one even when the program is the same; a record without the mark
    proves nothing, so its pid is left alone. (The session id would be one
    more mark, but macOS's ``ps`` prints 0 for it.)

    The command is known by the name it was started under, or by its
    positional arguments in order, because ``ps`` shows the line the process
    has now, and the start of it may not have survived the way there:
    macOS's ``/usr/bin/python3`` is a stub that execs
    ``Python.app/Contents/MacOS/Python`` (measured 2026-10-16: an orphan
    under it was read as gone and outlived the daemon that ran it by a
    minute), and npm's ``npx`` retitles itself ``npm exec <spec>`` (measured
    the same day: ``npx -y`` left neither word in the line). What such a
    program keeps is what it was asked to run -- the script, the package,
    the ids -- while a flag like ``-y`` is the first thing it consumes, so
    the flags are left out of the mark. A bare name that execs into another
    image cannot be told, and is left alone. ``-ww``, because procps cuts
    the column to ``COLUMNS`` even into a pipe, and the arguments sit at the
    end of the line.
    """
    if not isinstance(born, str) or not born:
        return False
    ps = shutil.which("ps") or "/bin/ps"
    try:
        done = subprocess.run(
            [ps, "-ww", "-o", "pgid=,command=", "-p", str(pid)], capture_output=True, text=True, timeout=5
        )
    except (OSError, subprocess.SubprocessError):
        return False
    lines = [line for line in done.stdout.splitlines() if line.strip()]
    if done.returncode != 0 or not lines:
        return False
    parts = lines[-1].split(None, 1)
    if len(parts) < 2 or not parts[0].isdigit() or int(parts[0]) != pid:
        return False
    try:
        want = shlex.split(str(command or ""))
    except ValueError:
        return False
    if not want:
        return False
    if os.path.basename(want[0]) not in parts[1] and not _positionals_in(parts[1], want[1:]):
        return False
    return _born(pid) == born


def _positionals_in(line: str, arguments: list[str]) -> bool:
    """Whether every argument that is not a flag appears in ``line``, in the order it was given; never for none."""
    positional = [word for word in arguments if word and not word.startswith("-")]
    if not positional:
        return False
    at = 0
    for word in positional:
        found = line.find(word, at)
        if found < 0:
            return False
        at = found + len(word)
    return True


def _owner_alive(record: Path, info: dict[str, Any]) -> bool:
    """A different Node version can still own this directory's running task."""
    if info.get("owner_lock"):
        try:
            with (record / "frames.jsonl").open("rb") as frames:
                fcntl.flock(frames, fcntl.LOCK_SH | fcntl.LOCK_NB)
        except OSError:
            return True
        return False

    # Older daemons recorded their PID beside the socket but not on the task.
    pid = info.get("pid")
    if type(pid) is int:
        candidates = set()
        for path in (record.parent.parent / RUN_DIR).glob("*.pid"):
            with contextlib.suppress(OSError, ValueError):
                candidates.add(int(path.read_text(encoding="ascii")))
        candidates.discard(os.getpid())
        if candidates:
            parents = _process_table()
            return not parents or parents.get(pid) in candidates
    return False


def _orphaned(record: Path, info: dict[str, Any]) -> bool:
    # A live sibling can publish its final record and exit while we check its identity.
    return not _owner_alive(record, info) and _read_record(record) == info


def _lose_record(record: Path, info: dict[str, Any]) -> dict[str, Any]:
    """``info``, a record left at ``running`` by a daemon that is gone, brought to ``lost``: written, with why.

    The agent it names may still be alive -- an orphan of a daemon that was
    killed outright, writing to a pipe nobody reads -- and is ended the way a
    cancel ends it, when the pid is still the process it was started as
    (:func:`_still_ours`); a pid that has moved on is left alone.
    """
    pid = info.get("pid")
    ended = (
        isinstance(pid, int) and not isinstance(pid, bool) and _still_ours(pid, info.get("command"), info.get("born"))
    )
    if ended:
        _end_tree(pid)
    info["state"], info["rc"] = "lost", LOST_RC
    info["ended"] = info.get("ended") or time.time()
    info["reason"] = RESTARTED_AGENT_ENDED if ended else RESTARTED_AGENT_GONE
    _write_json(record / "task.json", info)
    return info


_TASK_ID = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._@-]{0,119}$")


#: The most bytes a unix socket's path may have on the systems a node runs on (macOS: 104).
_SOCKET_PATH_MAX = 100


def socket_path(root: Path) -> Path:
    """Where the daemon of this install listens for ``root``: under ``run/``, or when that path is too long for a socket, in a directory of this user's own in the temp directory.

    A unix socket's path is short by the system's rule, and a node directory
    is wherever the owner put it. The fallback is named after ``root`` and
    this install, as the path under ``run/`` is, so a relay and a daemon of
    one install given the same directory meet and another install's daemon
    on that directory listens elsewhere; and it lies in a directory only this
    user may open (:func:`own_dir`), as ``run/`` is, so what listens there is
    this user's own daemon and nothing else.
    """
    install = bundle.install_name()
    under = root / RUN_DIR / f"{install}.sock"
    if len(os.fsencode(under)) <= _SOCKET_PATH_MAX:
        return under
    tag = hashlib.sha256(os.fsencode(root.resolve()) + b"\0" + install.encode("utf-8")).hexdigest()[:16]
    return Path(tempfile.gettempdir()) / f"raven-node-{os.getuid()}" / f"{tag}.sock"


def own_dir(path: Path) -> Path:
    """``path`` as a directory only this user may open: made so, or refused.

    What the socket's directory and the records' must be for what is in them
    to be this user's alone: a directory of this user's, not a link, with no
    group or other bits. One of this user's with wider bits is narrowed;
    anything else is left as it is and named, never used.
    """
    try:
        st = path.lstat()
    except FileNotFoundError:
        try:
            path.mkdir(mode=0o700, parents=True, exist_ok=True)
            st = path.lstat()
        except OSError as exc:
            raise PermissionError(f"could not make {path}: {exc.strerror or exc}") from None
    ours = filemode.S_ISDIR(st.st_mode) and st.st_uid == os.getuid()
    if ours and st.st_mode & 0o077:
        try:
            os.chmod(path, 0o700)
            st = path.lstat()
        except OSError as exc:
            raise PermissionError(f"could not make {path} this user's own: {exc.strerror or exc}") from None
    if not ours or st.st_mode & 0o077:
        raise PermissionError(
            f"{path} is not a directory only this user may open; remove it, or give the node a shorter directory"
        )
    return path


def owned(path: Path) -> bool:
    """Whether what is at ``path`` is this user's own, or nothing is there yet.

    What a relay checks before it forwards to a socket: in a directory of this
    user's own (:func:`own_dir`) anything that is somebody else's is root's,
    and the relay neither forwards to it nor removes it.
    """
    try:
        return path.lstat().st_uid == os.getuid()
    except FileNotFoundError:
        return True


def own_file(path: Path, mode: str = "ab") -> Any:
    """``path`` opened to append (or, ``"w"``, to write over), made with no group or other bits when it is new.

    A task's record holds the agent's frames as they were -- its replies, its
    tool results, which quote what it read -- so it is its owner's alone, as
    the host's own journal is.
    """
    flags = os.O_WRONLY | os.O_CREAT | (os.O_APPEND if "a" in mode else os.O_TRUNC)
    fd = os.open(path, flags, 0o600)
    if "b" in mode:
        return os.fdopen(fd, mode)
    return os.fdopen(fd, mode, encoding="utf-8")


def pid_path(root: Path) -> Path:
    """Where the daemon of this install writes its pid under ``root``."""
    return root / RUN_DIR / f"{bundle.install_name()}.pid"


def _task_id(params: dict[str, Any]) -> str:
    raw = params.get("task")
    if raw is None:
        return f"t-{uuid.uuid4().hex[:12]}"
    if not isinstance(raw, str) or not _TASK_ID.match(raw):
        raise _RefusedError(_INVALID_PARAMS, "task must be a short name of letters, digits, '.', '_', '@' or '-'")
    return raw


class _StreamOut:
    """Lines out to one host, over stdout or a socket; one lock orders them."""

    def __init__(self, out: BinaryIO | asyncio.StreamWriter) -> None:
        self._out = out
        self._lock = asyncio.Lock()

    async def write_line(self, line: bytes) -> None:
        async with self._lock:
            if isinstance(self._out, asyncio.StreamWriter):
                if self._out.is_closing():
                    raise ConnectionError("the host's connection is closed")
                self._out.write(line)
                await self._out.drain()
            else:
                self._out.write(line)
                self._out.flush()


class _Stream:
    """One MCP connection of an agent on this machine to a server the host holds, carried on the host's link.

    The bridge the agent spawned is one end -- a connection of its own to the
    daemon's socket, carrying this stream and nothing else -- and the host
    holding the task is the other. The daemon relays the pieces of each
    frame as they come (``mcp/frame``) and keeps nothing: a stream outlives
    neither end, nor the task.
    """

    def __init__(self, stream_id: int, task: _Task, bridge: Node, host: Node, server: str, lend: str) -> None:
        self.id = stream_id
        self.task = task
        self.bridge = bridge
        self.host = host
        self.server = server
        self.lend = lend

    def other(self, node: Node) -> Node | None:
        """The end that is not ``node``; ``None`` for a connection that is neither end."""
        if node is self.bridge:
            return self.host
        if node is self.host:
            return self.bridge
        return None


class _Task:
    """One agent the daemon started for a host, under the host's task id; it outlives the connection that asked.

    What the agent writes goes to the task's record on disk as it arrives
    (``frames.jsonl``, ``stderr.log``) and, while a connection holds the
    task on a channel, to that connection, each line numbered. A connection
    that goes leaves the agent running and the record growing; ``attach``
    replays the record from the frame the host last read -- and its stderr
    from the line it last read, when it asks -- and takes over from there.
    """

    def __init__(
        self,
        task_id: str,
        proc: asyncio.subprocess.Process,
        daemon: Daemon,
        record: Path,
        *,
        command: str,
        cwd: str,
        dispatch: Dispatch | None = None,
    ) -> None:
        self.id = task_id
        self.dispatch = dispatch
        self.target = dispatch.grant.target if dispatch else None
        self._dispatch_lock = asyncio.Lock()
        self._changed = asyncio.Event()
        self._publisher: asyncio.Task[None] | None = None
        self.proc = proc
        self.daemon = daemon
        self.record = record
        self.command = command
        self.cwd = cwd
        self.started = time.time()
        self.born = _born(proc.pid)
        """When the agent started, as :func:`_born` marks it: what a later daemon checks before ending its pid."""
        self.ended: float | None = None
        self.rc: int | None = None
        self.frames = 0
        self.stderr_lines = 0
        """How many lines the agent has written on stderr: numbered as frames are, so an attach goes on from the
        last one a connection read (``stderr_after``)."""
        self.subscriber: tuple[Node, int] | None = None
        self.streams: dict[int, _Stream] = {}
        self._send_lock = asyncio.Lock()
        with contextlib.ExitStack() as opening:
            self._frames_file = opening.enter_context(own_file(record / "frames.jsonl"))
            # The lock spans the running record and is released even if the daemon exits unreaped.
            fcntl.flock(self._frames_file, fcntl.LOCK_EX | fcntl.LOCK_NB)
            self._stderr_file = opening.enter_context(own_file(record / "stderr.log"))
            self.write_record("running")
            opening.pop_all()
        self._forwarders = [
            asyncio.create_task(self._forward(proc.stdout, frames=True)),
            asyncio.create_task(self._forward(proc.stderr, frames=False)),
        ]
        self._watcher = asyncio.create_task(self._watch_worker()) if dispatch else None
        self._exit_task = asyncio.create_task(self._exit())

    @property
    def channel(self) -> int | None:
        return self.subscriber[1] if self.subscriber is not None else None

    def write_record(self, state: str) -> None:
        data = {
            "task": self.id,
            "command": self.command,
            "cwd": self.cwd,
            "pid": self.proc.pid,
            "born": self.born,
            "owner_lock": True,
            "state": state,
            "rc": self.rc,
            "started": self.started,
            "ended": self.ended,
            "frames": self.frames,
        }
        if self.target is not None:
            data.update(target=self.target.to_wire(), result_ack=False, stderr_lines=self.stderr_lines)
        if self.dispatch:
            data.update(self.dispatch.record())
        _write_json(self.record / "task.json", data, durable=self.dispatch is not None)

    def summary(self) -> dict[str, Any]:
        return {
            "task": self.id,
            "state": "running" if self.rc is None else "exited",
            "rc": self.rc,
            "pid": self.proc.pid,
            "command": self.command,
            "cwd": self.cwd,
            "started": self.started,
            "ended": self.ended,
            "frames": self.frames,
            "attached": self.subscriber is not None,
        }

    async def _tell(self, node: Node, method: str, params: dict[str, Any]) -> None:
        """One notification to the connection holding this task; a connection that is gone loses the task."""
        try:
            await node.notify(method, params)
        except (ConnectionError, OSError, ValueError):
            if self.subscriber is not None and self.subscriber[0] is node:
                self.subscriber = None
            node.channels.pop(params.get("channel"), None)

    def unsubscribe(self) -> None:
        if self._publisher:
            self._publisher.cancel()
            self._publisher = None
        if self.subscriber is not None:
            node, channel = self.subscriber
            node.channels.pop(channel, None)
            self.subscriber = None

    def subscribe(self, node: Node, channel: int) -> None:
        self.unsubscribe()
        self.subscriber = (node, channel)
        if self.target:
            self._publisher = asyncio.create_task(
                self._publish(
                    node, channel, self.frames, self._frames_file.tell(), self.stderr_lines, self._stderr_file.tell()
                )
            )

    async def _publish(
        self, node: Node, channel: int, frames: int, offset: int, errors: int, stderr_offset: int
    ) -> None:
        # A stalled SSH reader may fall behind the journal, but never the local ACP permission handler.
        with (self.record / "frames.jsonl").open("rb") as output, (self.record / "stderr.log").open("rb") as stderr:
            output.seek(offset)
            stderr.seek(stderr_offset)
            while self.subscriber == (node, channel):
                await self._changed.wait()
                self._changed.clear()
                while frames < self.frames and self.subscriber:
                    frames += 1
                    line = output.readline().decode().rstrip("\n")
                    await self._tell(node, protocol.AGENT_FRAME, {"channel": channel, "line": line, "n": frames})
                while errors < self.stderr_lines and self.subscriber:
                    errors += 1
                    text = stderr.readline().decode().rstrip("\n")
                    await self._tell(node, protocol.AGENT_STDERR, {"channel": channel, "text": text, "n": errors})
                if self.rc is not None and frames == self.frames and errors == self.stderr_lines and self.subscriber:
                    self.subscriber = None
                    node.channels.pop(channel, None)
                    await self._tell(node, protocol.AGENT_EXIT, self._exit_info(channel))
                    return

    def _exit_info(self, channel: int) -> dict[str, Any]:
        result = {"channel": channel, "rc": self.rc}
        if self.target:
            result.update(frames=self.frames, stderr_lines=self.stderr_lines)
        return result

    async def _watch_worker(self) -> None:
        await self.daemon.gateway.wait_stopped()
        self.end()

    async def _local(self, line: str) -> bool:
        dispatch = self.dispatch
        if dispatch is None:
            return False
        try:
            async with self._dispatch_lock:
                reply = dispatch.output(line)
                if reply is not None:
                    self.write_record("running")
                    await self._write(reply)
                    return True
        except (ValueError, TypeError, RecursionError, OSError):
            dispatch.terminal = "failed"
            self.end()
            return True
        return False

    async def _finish(self, status: str) -> None:
        dispatch = self.dispatch
        if dispatch is not None:
            dispatch.terminal = dispatch.terminal or status
            with contextlib.suppress(ContractError, GatewayUnavailableError):
                await self.daemon.gateway.finish(dispatch.grant.target, dispatch.terminal)

    async def _forward(self, stream: asyncio.StreamReader | None, *, frames: bool) -> None:
        if stream is None:  # pragma: no cover - PIPE is always requested
            return
        mask = (
            GatewayFrames(self.dispatch.token.agent_token(), single_session=True) if frames and self.dispatch else None
        )
        while True:
            try:
                raw = await mask.readline(stream.readline) if mask else await stream.readline()
            except ValueError:
                # Past the reader's limit; the reader has dropped it and goes on.
                continue
            if not raw:
                return
            text = raw.decode("utf-8", "replace").rstrip("\r\n")
            if self.dispatch:
                if not frames:
                    text = text.replace(self.dispatch.token.agent_token(), "<redacted>")
                text = text.replace(self.dispatch.url, "<gateway>")
                if frames and await self._local(text):
                    continue
            # Every line, a blank one included: a CLI agent's answer is its
            # lines as it printed them, and a line numbered here is one an
            # attach replays, so the two counts agree.
            async with contextlib.nullcontext() if self.dispatch else self._send_lock:
                handle = self._frames_file if frames else self._stderr_file
                handle.write(text.encode("utf-8") + b"\n")
                handle.flush()
                if frames:
                    self.frames += 1
                    if self.dispatch and self.dispatch.terminal:
                        os.fsync(handle.fileno())
                        await self._finish(self.dispatch.terminal)
                        if self.proc.stdin:
                            self.proc.stdin.close()
                else:
                    self.stderr_lines += 1
                if self.dispatch:
                    self._changed.set()
                elif self.subscriber is not None:
                    node, channel = self.subscriber
                    if frames:
                        await self._tell(
                            node, protocol.AGENT_FRAME, {"channel": channel, "line": text, "n": self.frames}
                        )
                    else:
                        await self._tell(
                            node, protocol.AGENT_STDERR, {"channel": channel, "text": text, "n": self.stderr_lines}
                        )

    async def _exit(self) -> None:
        rc = await self.proc.wait()
        # After the output is drained, so the last frame lands before the
        # exit; bounded, because a grandchild the agent left behind can hold
        # the pipes open past the agent itself.
        _done, pending = await asyncio.wait(self._forwarders, timeout=_ANSWER_DRAIN_S)
        for task in pending:
            task.cancel()
        if self._watcher:
            self._watcher.cancel()
        if self.dispatch:
            await self._finish("interrupted" if self.dispatch.prompt is not None else "failed")
            await asyncio.to_thread(shutil.rmtree, self.dispatch.home, ignore_errors=True)
        async with self._send_lock:
            self.rc = rc
            self.ended = time.time()
            try:
                self.write_record("exited")
            finally:
                self._frames_file.close()
                self._stderr_file.close()
            self.dispatch = None
            if self._publisher:
                self._changed.set()
            elif self.subscriber is not None:
                node, channel = self.subscriber
                self.subscriber = None
                node.channels.pop(channel, None)
                await self._tell(node, protocol.AGENT_EXIT, {"channel": channel, "rc": rc})
        await self.daemon.end_streams(self, "the agent ended")
        self.daemon.touch()

    async def attach(self, node: Node, channel: int, after: int, stderr_after: int | None = None) -> dict[str, Any]:
        """Hand the task to ``node``'s ``channel``: the frames past the ``after``-th first, then whatever comes.

        With ``stderr_after``, the stderr lines past that one go too, after
        the frames: under the lock that forwards a new line, so none is sent
        twice or missed between the replay and the handover.
        """
        async with self._send_lock:
            replayed = await _replay(self.record, node, channel, after)
            if stderr_after is not None:
                stderr_after += await _replay_stderr(self.record, node, channel, stderr_after)
            if self.rc is None:
                if self.target:
                    while after + replayed < self.frames or (
                        stderr_after is not None and stderr_after < self.stderr_lines
                    ):
                        before = replayed, stderr_after
                        replayed += await _replay(self.record, node, channel, after + replayed)
                        if stderr_after is not None:
                            stderr_after += await _replay_stderr(self.record, node, channel, stderr_after)
                        if (replayed, stderr_after) == before:
                            raise _RefusedError(protocol.BUSY, "Managed replay is incomplete")
                self.subscribe(node, channel)
            else:
                await node.notify(protocol.AGENT_EXIT, self._exit_info(channel))
            return {"pid": self.proc.pid, "frames": self.frames, "replayed": replayed, "rc": self.rc}

    async def write(self, line: str) -> dict | None:
        dispatch = self.dispatch
        if dispatch is None:
            with contextlib.suppress(BrokenPipeError, ConnectionResetError):
                await self._write(line)
            return None
        async with self._dispatch_lock:
            try:
                frame = dispatch.request(line)
                self.write_record("running")
                await self._write(frame)
                if dispatch.terminal:
                    await self._finish(dispatch.terminal)
                    self.end()
                elif dispatch.prompt is not None:
                    status = await self.daemon.gateway.accept(dispatch.grant)
                    dispatch.accepted = True
                    self.write_record("running")
                    return status.to_wire()
            except (ValueError, RecursionError, OSError, GatewayUnavailableError) as exc:
                if not dispatch.accepted:
                    self.end()
                code = exc.code if isinstance(exc, ContractError) else Refusal.GATEWAY_UNAVAILABLE
                raise _RefusedError(_INVALID_PARAMS, code.value) from None
        return None

    async def _write(self, line: str) -> None:
        if self.proc.stdin is None or self.proc.stdin.is_closing():
            raise BrokenPipeError
        self.proc.stdin.write(line.encode("utf-8") + b"\n")
        await self.proc.stdin.drain()

    async def feed(self, data: str, *, eof: bool) -> None:
        """``data`` to the agent's stdin as it is, then the end of it when ``eof``: how a CLI agent's prompt arrives."""
        if self.proc.stdin is None or self.proc.stdin.is_closing():
            return
        if self.target is not None:
            raise _RefusedError(_INVALID_PARAMS, Refusal.OPERATION_DENIED.value)
        if data:
            self.proc.stdin.write(data.encode("utf-8"))
            try:
                await self.proc.stdin.drain()
            except (BrokenPipeError, ConnectionResetError):
                return
        if eof:
            self.proc.stdin.close()

    def end(self) -> None:
        """End the agent and everything it started, in its group or out of it."""
        if self.proc.returncode is not None:
            return
        if hasattr(os, "killpg"):
            _end_tree(self.proc.pid)
        else:  # pragma: no cover - a node runs on POSIX
            with contextlib.suppress(ProcessLookupError):
                self.proc.kill()

    async def close(self) -> int | None:
        """Close the agent's stdin and give it a moment to leave, then end it."""
        if self.proc.stdin is not None and not self.proc.stdin.is_closing():
            self.proc.stdin.close()
        try:
            return await asyncio.wait_for(self.proc.wait(), timeout=_CLOSE_GRACE_S)
        except asyncio.TimeoutError:
            self.end()
            return await self.proc.wait()


def _write_json(path: Path, data: dict[str, Any], *, durable: bool = False) -> None:
    tmp = path.with_suffix(".json.tmp")
    with own_file(tmp, "w") as handle:
        handle.write(json.dumps(data))
        if durable:
            handle.flush()
            os.fsync(handle.fileno())
    os.replace(tmp, path)
    if durable:
        directory = os.open(path.parent, os.O_RDONLY | os.O_DIRECTORY)
        try:
            os.fsync(directory)
        finally:
            os.close(directory)


async def _replay(record: Path, node: Node, channel: int, after: int) -> int:
    """Send ``node`` the frames of ``record`` past the ``after``-th, numbered; how many went."""
    return await _replay_lines(record / "frames.jsonl", node, protocol.AGENT_FRAME, "line", channel, after)


async def _replay_stderr(record: Path, node: Node, channel: int, after: int) -> int:
    """Send ``node`` the agent's stderr lines of ``record`` past the ``after``-th, numbered as they went live; how many.

    What a CLI agent says only there -- the session id hermes prints, the
    reason a command failed -- reaches a connection that did not hold the
    task when it was written: a pick-up, or an endpoint whose link went.
    """
    return await _replay_lines(record / "stderr.log", node, protocol.AGENT_STDERR, "text", channel, after)


async def _replay_lines(path: Path, node: Node, method: str, key: str, channel: int, after: int) -> int:
    sent = 0
    if not path.is_file():
        return 0
    with path.open("rb") as handle:
        for n, raw in enumerate(handle, 1):
            if n <= after:
                continue
            text = raw.decode("utf-8", "replace").rstrip("\r\n")
            await node.notify(method, {"channel": channel, key: text, "n": n})
            sent += 1
    return sent


class Daemon:
    """What outlives a connection: the tasks, the login environment, the records under ``root``.

    ``ephemeral`` is the ``--stdio`` way: one connection, whose end ends the
    agents too, with records in a directory nobody comes back to.
    """

    def __init__(self, root: Path, *, ephemeral: bool = False) -> None:
        self.root = root
        self.ephemeral = ephemeral
        self.gateway = GatewayProcess(root=root)
        self.gateway_config = GatewayConfig(root)
        self._grant_lock = asyncio.Lock()
        self.tasks: dict[str, _Task] = {}
        self._starting: set[str] = set()
        """The task ids whose launch is under way: they take a place before their task is registered."""
        self.streams: dict[int, _Stream] = {}
        """The MCP streams open on this machine, by id, across every task."""
        self._next_stream = 1
        self.connections: set[Node] = set()
        self._env: dict[str, str] | None = None
        self._env_lock = asyncio.Lock()
        self.last_activity = time.monotonic()
        own_dir(root / TASKS_DIR)

    def touch(self) -> None:
        self.last_activity = time.monotonic()

    async def env(self) -> dict[str, str]:
        """The login environment every agent here starts from, captured at the first need."""
        async with self._env_lock:
            if self._env is None:
                self._env = await asyncio.to_thread(capture_login_env)
            return self._env

    def running(self) -> list[_Task]:
        return [task for task in self.tasks.values() if task.rc is None]

    def record_dir(self, task_id: str) -> Path:
        return task_record_dir(self.root, task_id)

    def task_of(self, pid: int) -> _Task | None:
        """The running task whose agent ``pid`` is, or is under, by the parent chain the system shows now; else ``None``.

        A task's agent is the process the daemon started, in a session of
        its own, and what the agent starts -- its bridges among it -- is
        under it. Followed up from ``pid`` to the top: above the daemon no
        task is found, and a daemon run in the process that asks (the tests)
        is a step on the way.
        """
        running = {task.proc.pid: task for task in self.running()}
        table = _process_table()
        seen: set[int] = set()
        current: int | None = pid
        while current is not None and current > 1 and current not in seen:
            if (task := running.get(current)) is not None:
                return task
            seen.add(current)
            current = table.get(current)
        return None

    def open_stream(self, bridge: Node, params: dict[str, Any]) -> _Stream:
        """A stream for ``bridge``, on the task it is a process of, to the host holding that task; refused by code otherwise.

        Which task that is, the daemon tells by the process that connected
        (:func:`_peer_pid`, :meth:`task_of`) and by nothing the bridge says
        or holds; the task the bridge names has to be that one.
        """
        task_id = _task_id(params)
        server, lend = params.get("server"), params.get("lend")
        if not all(isinstance(v, str) and v for v in (server, lend)):
            raise _RefusedError(_INVALID_PARAMS, "server and lend must be non-empty strings")
        task = self.tasks.get(task_id)
        if task is None or task.rc is not None:
            raise _RefusedError(protocol.STREAM_REFUSED, f"task {task_id!r} is not running on this machine")
        if bridge.peer is None:
            raise _RefusedError(
                protocol.STREAM_REFUSED, "this system does not say which process a bridge is, so no stream is opened"
            )
        owner = self.task_of(bridge.peer)
        if owner is None:
            raise _RefusedError(protocol.STREAM_REFUSED, "the connection is not a process of any task on this machine")
        if owner is not task:
            raise _RefusedError(
                protocol.STREAM_REFUSED, f"the connection is a process of task {owner.id!r}, not {task_id!r}"
            )
        if task.target is not None:
            raise _RefusedError(protocol.STREAM_REFUSED, Refusal.OPERATION_DENIED.value)
        if task.subscriber is None:
            raise _RefusedError(protocol.STREAM_REFUSED, f"no host holds task {task_id!r} right now")
        if len(task.streams) >= protocol.MAX_STREAMS:
            raise _RefusedError(
                protocol.STREAM_REFUSED, f"task {task_id!r} has {protocol.MAX_STREAMS} MCP streams open already"
            )
        stream = _Stream(self._next_stream, task, bridge, task.subscriber[0], str(server), str(lend))
        self._next_stream += 1
        task.streams[stream.id] = stream
        self.streams[stream.id] = stream
        self.touch()
        return stream

    def drop_stream(self, stream: _Stream) -> None:
        self.streams.pop(stream.id, None)
        stream.task.streams.pop(stream.id, None)

    async def close_stream(self, stream: _Stream, reason: str, *, by: Node | None) -> None:
        """``stream`` is over, said by ``by`` or by nobody: the other end is told, and the bridge's connection hung up."""
        self.drop_stream(stream)
        for end in (stream.host, stream.bridge):
            if end is by:
                continue
            with contextlib.suppress(ConnectionError, OSError, ValueError):
                await end.notify(protocol.MCP_CLOSE, {"stream": stream.id, "task": stream.task.id, "reason": reason})
        if by is not stream.bridge:
            stream.bridge.hang_up()
        self.touch()

    async def end_streams(self, task: _Task, reason: str) -> None:
        """Every stream of ``task`` is over: the agent ended, or the host's link did."""
        for stream in list(task.streams.values()):
            await self.close_stream(stream, reason, by=None)

    async def _managed_launch(self, params: dict, grant: Grant, tools: tuple[str, ...]) -> _Task:
        workspace = Path(params["cwd"])
        home = None
        created = None
        proc = None
        try:
            if len(self.running()) + len(self._starting) > protocol.MAX_AGENTS:
                raise ContractError(Refusal.GATEWAY_UNAVAILABLE)
            executable = await self.gateway_config.preflight(grant.plan, str(workspace), self.gateway, self.env)
            url = await self.gateway.start()
            home = Path(tempfile.mkdtemp(prefix="opencode-", dir=self.gateway_config.directory))
            token = await self.gateway.issue(grant)
            self.gateway_config.verify(grant.plan)
            self.gateway_config.tools(list(tools))
            if workspace.resolve(strict=True) != workspace:
                raise ContractError(Refusal.OPERATION_DENIED)
            dispatch = Dispatch(grant, workspace, tools, home, token, url)
            env = private_env(home)
            env[AUTH_VARIABLE] = token.agent_token()
            env["OPENCODE_CONFIG_CONTENT"] = settings(grant.plan, dispatch.model, url, local_tools=tools)
            record = self.record_dir(grant.task)
            record.mkdir(mode=0o700, parents=True)
            created = record.stat()
            proc = await asyncio.create_subprocess_exec(
                executable,
                "acp",
                cwd=workspace,
                env=env,
                stdin=asyncio.subprocess.PIPE,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
                start_new_session=True,
                limit=_AGENT_LINE_LIMIT,
                **_death_pact(),
            )
            self.gateway.installed(grant.target, grant.task, str(workspace), tools)
            if not os.path.samestat(created, record.lstat()):
                raise ContractError(Refusal.DISPATCH_CONFLICT)
            return _Task(grant.task, proc, self, record, command="opencode acp", cwd=str(workspace), dispatch=dispatch)
        except BaseException as exc:
            if created is not None:
                # Only this unpublished attempt's logs and initial metadata can be discarded.
                with contextlib.suppress(OSError):
                    if os.path.samestat(created, record.lstat()):
                        for name in ("frames.jsonl", "stderr.log", "task.json.tmp", "task.json"):
                            (record / name).unlink(missing_ok=True)
                        record.rmdir()
            if proc is not None and proc.returncode is None:
                _end_tree(proc.pid)
                await proc.wait()
            if home:
                shutil.rmtree(home, ignore_errors=True)
            with contextlib.suppress(ContractError, GatewayUnavailableError):
                await self.gateway.finish(
                    grant.target, "cancelled" if isinstance(exc, asyncio.CancelledError) else "failed"
                )
            raise

    async def launch(self, node: Node, channel: int, params: dict[str, Any]) -> _Task:
        task_id = _task_id(params)
        if "target" in params:
            try:
                target = node.managed_target(params)
                if params.keys() != {"task", "channel", "target", "cwd", "local_tools"}:
                    raise ContractError(Refusal.OPERATION_DENIED)
                tools = self.gateway_config.tools(params["local_tools"])
                async with self._grant_lock:
                    grant = self.gateway.installed(target, task_id, params["cwd"], tools)
                    node._check_task(task_id)
                    self._starting.add(task_id)
                try:
                    task = await self._managed_launch(params, grant, tools)
                    task.subscribe(node, channel)
                    self.tasks[task_id] = task
                    self.touch()
                    return task
                finally:
                    self._starting.discard(task_id)
            except ContractError as exc:
                raise _RefusedError(_INVALID_PARAMS, exc.code.value) from None
            except Exception:
                raise _RefusedError(_INTERNAL_ERROR, Refusal.GATEWAY_UNAVAILABLE.value) from None
        if "local_tools" in params or self.gateway.reserves(task_id) is True:
            raise _RefusedError(_INVALID_PARAMS, Refusal.DISPATCH_CONFLICT.value)
        known = self.tasks.get(task_id)
        if (known is not None and known.rc is None) or task_id in self._starting:
            raise _RefusedError(_INVALID_PARAMS, f"task {task_id!r} is already running; attach to it")
        if len(self.running()) + len(self._starting) >= protocol.MAX_AGENTS:
            raise _RefusedError(protocol.BUSY, f"{protocol.MAX_AGENTS} agents are already running on this machine")
        # The place is taken before the first await: requests are served
        # together, and a launch still preparing has not registered its task.
        self._starting.add(task_id)
        try:
            argv = _argv(params)
            env = {**await self.env(), **_env(params)}
            cwd = Path(_text(params, "cwd")).expanduser()
            # The host's own switch travels with the launch, and this machine's
            # own environment is read as well: a user who turned mirrors off
            # where Raven runs meant it there too.
            mirror_env = {**env, mirrors.OPT_OUT_ENV: "1"} if _flag(params, "no_mirror") else env
            # Asked here rather than by the host: whether a registry answers
            # from this machine is not something the host's network can tell.
            # The answer has to come in time: the host waits
            # protocol.AGENT_LAUNCH_TIMEOUT_S and drops every agent of this
            # machine when it does not.
            argv = await mirrors.package_launch_async(
                argv,
                mirror_env,
                str(cwd),
                budget=protocol.AGENT_LAUNCH_PREPARE_S,
                cache_root=self.root / "npx",
            )
            found = shutil.which(argv[0], path=env.get("PATH"))
            if found is None:
                raise _RefusedError(protocol.NOT_FOUND, f"{argv[0]!r} is not on this machine's PATH")
            record = self.record_dir(task_id)
            try:
                cwd.mkdir(parents=True, exist_ok=True)
                if record.exists():
                    if (record / "task.json").exists():
                        info = _read_record(record)
                        if info is None or _pending_result(info) or info.get("state") == "running":
                            raise _RefusedError(_INVALID_PARAMS, "task record unavailable for reuse")
                    shutil.rmtree(record)
                record.mkdir(mode=0o700, parents=True)
            except OSError as exc:
                raise _RefusedError(_INTERNAL_ERROR, f"could not make {cwd}: {exc.strerror or exc}") from None
            try:
                proc = await asyncio.create_subprocess_exec(
                    found,
                    *argv[1:],
                    cwd=str(cwd),
                    env=env,
                    stdin=asyncio.subprocess.PIPE,
                    stdout=asyncio.subprocess.PIPE,
                    stderr=asyncio.subprocess.PIPE,
                    start_new_session=True,
                    limit=_AGENT_LINE_LIMIT,
                    **_death_pact(),
                )
            except OSError as exc:
                raise _RefusedError(_INTERNAL_ERROR, f"could not start {argv[0]!r}: {exc.strerror or exc}") from None
            task = _Task(
                task_id,
                proc,
                self,
                record,
                command=shlex.join(argv),
                cwd=str(cwd),
            )
            task.subscriber = (node, channel)
            self.tasks[task_id] = task
        finally:
            self._starting.discard(task_id)
        self.touch()
        return task

    async def attach(
        self, node: Node, channel: int, task_id: str, after: int, stderr_after: int | None = None
    ) -> dict[str, Any]:
        """``task_id`` onto ``node``'s ``channel``: a running task is taken over, a finished one replayed.

        Its frames past the ``after``-th, and with ``stderr_after`` its stderr
        lines past that one (:meth:`_Task.attach`).
        """
        task = self.tasks.get(task_id)
        if task is not None:
            return await task.attach(node, channel, after, stderr_after)
        record = self.record_dir(task_id)
        info = _read_record(record)
        if info is None:
            raise _RefusedError(protocol.UNKNOWN_TASK, f"no task {task_id!r} is running or recorded on this machine")
        if info.get("state") == "running":
            if not _orphaned(record, info):
                raise _RefusedError(protocol.BUSY, "another Raven node still owns this task")
            info = _lose_record(record, info)
        replayed = await _replay(record, node, channel, after)
        if stderr_after is not None:
            await _replay_stderr(record, node, channel, stderr_after)
        rc = info.get("rc") if isinstance(info.get("rc"), int) else LOST_RC
        ended: dict[str, Any] = {"channel": channel, "rc": rc}
        if "target" in info and info.get("state") == "exited":
            ended.update(frames=info.get("frames"), stderr_lines=info.get("stderr_lines"))
        answer: dict[str, Any] = {"pid": info.get("pid"), "frames": info.get("frames"), "replayed": replayed, "rc": rc}
        if isinstance(info.get("reason"), str) and info["reason"]:
            # The node's own sentence for an end it did not watch; the host
            # hands it on in place of the bare exit code.
            ended["reason"] = answer["reason"] = info["reason"]
        await node.notify(protocol.AGENT_EXIT, ended)
        return answer

    def recover(self) -> int:
        """The records the daemon before this one left at ``running``, brought to ``lost``; how many.

        Run once at start, before any connection: an agent a killed daemon
        left behind is ended now, not when a host next asks after it, and a
        host that asks reads the same record either way (:meth:`attach`).
        """
        found = 0
        tasks_dir = self.root / TASKS_DIR
        for record in sorted(tasks_dir.iterdir()) if tasks_dir.is_dir() else []:
            if record.name in self.tasks or not record.is_dir():
                continue
            info = _read_record(record)
            if info is not None and info.get("state") == "running" and _orphaned(record, info):
                _lose_record(record, info)
                found += 1
        if found:
            print(
                f"raven node: {found} task(s) the daemon before this one left running were ended and recorded as lost",
                file=sys.stderr,
            )
        return found

    def list_tasks(self) -> list[dict[str, Any]]:
        """Every task this machine knows: the running ones, and the records of finished ones."""
        out: dict[str, dict[str, Any]] = {task_id: task.summary() for task_id, task in self.tasks.items()}
        tasks_dir = self.root / TASKS_DIR
        for record in sorted(tasks_dir.iterdir()) if tasks_dir.is_dir() else []:
            if record.name in out or not record.is_dir():
                continue
            info = _read_record(record)
            if info is not None:
                out[record.name] = {
                    "task": record.name,
                    "state": info.get("state"),
                    "rc": info.get("rc"),
                    "pid": info.get("pid"),
                    "command": info.get("command"),
                    "cwd": info.get("cwd"),
                    "started": info.get("started"),
                    "ended": info.get("ended"),
                    "frames": info.get("frames"),
                    "attached": False,
                }
        return sorted(out.values(), key=lambda row: row.get("started") or 0)

    async def reconcile(self, target: GrantTarget) -> DispatchStatus:
        """Release abandoned startups, serializing with prompt writes before deciding."""
        for connection in self.connections:
            if connection._preflight and connection._preflight[0].target == target:
                connection._preflight = None
        status = await self.gateway.status(target)
        if status.status != "pending" or status.task is None:
            return status
        if status.task in self._starting:
            raise ContractError(Refusal.GATEWAY_UNAVAILABLE)
        task = self.tasks.get(status.task)
        if task is None:
            await self.gateway.revoke(target)
        elif task.target != target:
            raise ContractError(Refusal.DISPATCH_CONFLICT)
        else:
            async with task._dispatch_lock:
                dispatch = task.dispatch
                if dispatch is not None and dispatch.prompt is None:
                    dispatch.terminal = "cancelled"
                    task.end()
                    await self.gateway.revoke(target)
        return await self.gateway.status(target)

    def terminal_record(self, grant: Grant) -> dict[str, Any]:
        """Both cursors must come from the terminal record of the same grant."""
        record = self.record_dir(grant.task)
        info = _read_record(record)
        if info is None or info.get("target") != grant.target.to_wire() or info.get("task") != grant.task:
            raise ContractError(Refusal.DISPATCH_CONFLICT)
        if info.get("state") not in ("exited", "lost"):
            raise ContractError()
        if info["state"] == "lost":
            # A killed daemon only wrote the initial counts. Use the same line numbering as attach.
            for name, key in (("frames.jsonl", "frames"), ("stderr.log", "stderr_lines")):
                with (record / name).open("rb") as handle:
                    info[key] = sum(1 for _ in handle)
        for field in ("frames", "stderr_lines"):
            if type(info.get(field)) is not int or info[field] < 0:
                raise ContractError()
        return info

    def ack_result(self, grant: Grant, *, after: int, stderr_after: int) -> None:
        """Confirm a terminal result only after the Host has committed both output streams and exit."""
        info = self.terminal_record(grant)
        if type(after) is not int or type(stderr_after) is not int:
            raise ContractError()
        if after != info["frames"] or stderr_after != info["stderr_lines"]:
            raise ContractError()
        info["result_ack"] = True
        _write_json(self.record_dir(grant.task) / "task.json", info, durable=True)

    def unconfirmed_results(self) -> bool:
        """Treat unreadable records as unsafe to discard during a downgrade."""
        for record in (self.root / TASKS_DIR).iterdir():
            if record.is_dir():
                info = _read_record(record)
                if info is None or _pending_result(info):
                    return True
        return False

    def sweep(self) -> int:
        """Remove expired task records except for managed results awaiting Host confirmation."""
        gone = 0
        tasks_dir = self.root / TASKS_DIR
        for record in list(tasks_dir.iterdir()) if tasks_dir.is_dir() else []:
            if record.name in self.tasks:
                continue
            info = _read_record(record)
            ended = info.get("ended") if info else None
            if info is None or info.get("state") == "running" or _pending_result(info):
                continue
            if isinstance(ended, (int, float)) and time.time() - ended > protocol.TASK_KEEP_S:
                shutil.rmtree(record, ignore_errors=True)
                gone += 1
        return gone

    async def end_all(self) -> None:
        for task in self.running():
            task.end()
        for task in self.running():
            with contextlib.suppress(asyncio.TimeoutError):
                await asyncio.wait_for(
                    asyncio.shield(task._exit_task) if task.target else task.proc.wait(), timeout=_END_WAIT_S
                )
        await self.gateway.close()


def _unsubmitted(info: dict[str, Any]) -> bool:
    return "prompt_id" in info and info["prompt_id"] is None and info.get("accepted") is False


def _pending_result(info: dict[str, Any]) -> bool:
    # A startup that never received a prompt has no turn result to deliver.
    if info.get("state") in ("exited", "lost") and _unsubmitted(info):
        return False
    return "target" in info and info.get("result_ack") is not True


def _read_record(record: Path) -> dict[str, Any] | None:
    try:
        data = json.loads((record / "task.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return data if isinstance(data, dict) else None


class Node:
    """One connection to a host: its channels onto the daemon's tasks, and the one way out.

    Without a ``daemon`` it is a connection of its own, the ``--stdio`` way:
    an ephemeral daemon in a temporary directory, whose agents end with it.
    """

    def __init__(
        self, out: BinaryIO | asyncio.StreamWriter, daemon: Daemon | None = None, *, peer: int | None = None
    ) -> None:
        self._out = _StreamOut(out)
        self._base_hello = False
        self._gateway_config: tuple[Device, dict[str, Any]] | None = None
        self._preflight: tuple[Grant, str, tuple[str, ...]] | None = None
        self.daemon = daemon or Daemon(Path(tempfile.mkdtemp(prefix="raven-node-")), ephemeral=True)
        self.channels: dict[int, _Task] = {}
        self._opening: set[int] = set()
        self.peer = peer
        """The pid of the process at the other end, as the system reported it at the socket (:func:`_peer_pid`): what
        says which task a bridge is. ``None`` over stdio, and where the system does not say."""
        self.stream: _Stream | None = None
        """The one stream this connection carries, when it is a bridge's rather than a host's."""
        self.stopping = False
        self.stopped = asyncio.Event()
        self.daemon.connections.add(self)
        self.daemon.touch()

    @property
    def agents(self) -> dict[int, _Task]:
        """The tasks this connection holds, by channel."""
        return self.channels

    async def send(self, message: dict[str, Any]) -> None:
        line = json.dumps(message, ensure_ascii=False).encode("utf-8") + b"\n"
        await self._out.write_line(line)

    async def notify(self, method: str, params: dict[str, Any]) -> None:
        await self.send({"jsonrpc": "2.0", "method": method, "params": params})

    async def env(self) -> dict[str, str]:
        return await self.daemon.env()

    async def end_all(self) -> None:
        await self.daemon.end_all()

    def hang_up(self) -> None:
        """Close the way out, when it is a socket: the daemon is leaving and takes the connection with it."""
        out = self._out._out
        if isinstance(out, asyncio.StreamWriter) and not out.is_closing():
            out.close()

    async def detach_all(self) -> None:
        """This connection is over: its tasks go on, held by nobody until the next connection attaches.

        Its streams do not: a host's link that ends takes every stream it
        carried with it (the bridges are hung up, their agents see the server
        end), and a bridge that ends tells the host its stream is over.
        """
        for channel, task in list(self.channels.items()):
            if task.subscriber is not None and task.subscriber[0] is self:
                task.unsubscribe()
        self.channels.clear()
        self._gateway_config = None
        self._preflight = None
        self._base_hello = False
        for stream in [s for s in self.daemon.streams.values() if s.host is self]:
            await self.daemon.close_stream(stream, "the host's link ended", by=self)
        if self.stream is not None and self.stream.id in self.daemon.streams:
            await self.daemon.close_stream(self.stream, "the bridge ended", by=self)
        self.stream = None
        self.daemon.connections.discard(self)
        self.daemon.touch()

    async def mcp_open(self, params: dict[str, Any]) -> dict[str, Any]:
        """A bridge opens its one stream: checked by the daemon, told to the host, answered with the stream's id."""
        if self.stream is not None:
            raise _RefusedError(_INVALID_PARAMS, "this connection carries a stream already")
        stream = self.daemon.open_stream(self, params)
        self.stream = stream
        try:
            await stream.host.notify(
                protocol.MCP_OPEN,
                {"task": stream.task.id, "stream": stream.id, "server": stream.server, "lend": stream.lend},
            )
        except (ConnectionError, OSError, ValueError):
            self.daemon.drop_stream(stream)
            self.stream = None
            raise _RefusedError(protocol.STREAM_REFUSED, "the host holding this task could not be told") from None
        return {"stream": stream.id}

    async def mcp_frame(self, params: dict[str, Any]) -> None:
        """One piece of a frame, from either end of a stream, handed to the other as it is."""
        stream = self._stream_of(params)
        other = stream.other(self) if stream is not None else None
        text = params.get("text")
        if stream is None or other is None or not isinstance(text, str):
            return
        try:
            await other.notify(
                protocol.MCP_FRAME, {"stream": stream.id, "text": text, "end": bool(params.get("end", True))}
            )
        except (ConnectionError, OSError, ValueError):
            await self.daemon.close_stream(stream, "the other end of the stream is gone", by=other)
        self.daemon.touch()

    async def mcp_close(self, params: dict[str, Any]) -> None:
        stream = self._stream_of(params)
        if stream is None or stream.other(self) is None:
            return
        reason = params.get("reason")
        await self.daemon.close_stream(stream, reason if isinstance(reason, str) else "closed", by=self)

    def _stream_of(self, params: dict[str, Any]) -> _Stream | None:
        stream_id = params.get("stream")
        if not isinstance(stream_id, int) or isinstance(stream_id, bool):
            return None
        return self.daemon.streams.get(stream_id)

    def _channel(self, params: dict[str, Any], *, free: bool) -> int:
        channel = _number(params, "channel")
        if channel is None:
            raise _RefusedError(_INVALID_PARAMS, "channel must be a whole number")
        if free and (channel in self.channels or channel in self._opening):
            raise _RefusedError(_INVALID_PARAMS, f"channel {channel} is in use")
        if not free and channel not in self.channels:
            raise _RefusedError(_INVALID_PARAMS, f"no agent on channel {channel}")
        return channel

    def _task(self, params: dict[str, Any]) -> _Task:
        return self.channels[self._channel(params, free=False)]

    async def hello(self, params: dict[str, Any]) -> dict[str, Any]:
        previous = self._gateway_config
        if params.get("protocol") == protocol.MODEL_GATEWAY_PROTOCOL:
            if (
                self.daemon.ephemeral
                or type(params.get("protocol")) is not int
                or params.get("capabilities") != [protocol.MODEL_GATEWAY_CAPABILITY]
                or params.get("digest") != bundle.digest()
            ):
                self._gateway_config = None
                self._preflight = None
                raise _RefusedError(_INVALID_REQUEST, "gateway handshake mismatch; upgrade the Raven node")
            try:
                identity = await self.daemon.gateway.probe()
            except GatewayUnavailableError:
                self._gateway_config = None
                self._preflight = None
                raise _RefusedError(protocol.BUSY, "check or upgrade the model gateway component") from None
            # An overlapping usage handshake must not clear a verified dispatch during the probe.
            self._gateway_config = None
            if self._base_hello and identity and params.get("component") == identity:
                try:
                    self._gateway_config = self.daemon.gateway_config.device(), identity
                except ContractError as exc:
                    if exc.code == Refusal.GATEWAY_UNAVAILABLE:
                        self._preflight = None
                        raise _RefusedError(protocol.BUSY, exc.code.value) from None
            if self._gateway_config != previous:
                self._preflight = None
            return {
                "protocol": protocol.MODEL_GATEWAY_PROTOCOL,
                **({"device": self._gateway_config[0].to_wire()} if self._gateway_config else {}),
                "digest": bundle.digest(),
                "capabilities": {protocol.MODEL_GATEWAY_CAPABILITY: identity} if identity else {},
                "managed_launch": self._gateway_config is not None,
                "grant_install": self._gateway_config is not None,
            }
        self._base_hello = False
        self._preflight = None
        self._gateway_config = None
        answer = await _hello(params)
        self._base_hello = type(params.get("protocol")) is int and params["protocol"] == protocol.PROTOCOL
        answer["mode"] = "stdio" if self.daemon.ephemeral else "daemon"
        answer["tasks"] = len(self.daemon.running())
        if not self.daemon.ephemeral:
            # What an agent here runs as a stdio MCP server to reach a server
            # the host lends it: this install's own bridge, which the host
            # names by task, dispatch and server (`mcp/open`). A stdio node
            # has no socket for a bridge to reach, so it offers none.
            answer["bridge"] = [sys.executable, "-I", "-m", "raven.node", "--mcp", "--dir", str(self.daemon.root)]
        return answer

    async def gateway_request(self, method: str, params: dict[str, Any]) -> dict[str, Any]:
        if method in (protocol.MODEL_GRANT_INSTALL, protocol.DISPATCH_RECONCILE):
            async with self.daemon._grant_lock:
                return await self._gateway_request(method, params)
        return await self._gateway_request(method, params)

    async def _gateway_request(self, method: str, params: dict[str, Any]) -> dict[str, Any]:
        try:
            if self.daemon.ephemeral or self._gateway_config is None or self.stream is not None:
                raise ContractError(Refusal.DEVICE_UNAUTHORIZED)
            device, identity = self._gateway_config
            gateway = self.daemon.gateway
            config = self.daemon.gateway_config
            if await gateway.probe() != identity:
                raise ContractError(Refusal.GATEWAY_UNAVAILABLE)
            if config.device() != device:
                raise ContractError(Refusal.DEVICE_MISMATCH)
            if method == protocol.MODEL_CONFIG_APPLY:
                return (await config.apply(params, device, gateway, self.env)).to_wire()
            if method == protocol.MODEL_GRANT_PREFLIGHT:
                if params.keys() - {"local_tools"} != {"grant", "workspace"}:
                    raise ContractError()
                grant = Grant.from_wire(params["grant"])
                if grant.plan.device != device:
                    raise ContractError(Refusal.DEVICE_MISMATCH)
                self._preflight = None
                tools = config.tools(params.get("local_tools", []))
                await config.preflight(grant.plan, params["workspace"], gateway, self.env)
                self._check_task(grant.task)
                self._preflight = grant, str(Path(params["workspace"]).resolve(strict=True)), tools
                return grant.to_wire()
            if method == protocol.MODEL_GRANT_INSTALL:
                delivery = GrantInstall.from_sensitive_params(params, device=device)
                grant = delivery.grant
                checked = self._preflight
                if checked is None or checked[0] != grant:
                    raise ContractError(Refusal.OPERATION_DENIED)
                await config.preflight(grant.plan, checked[1], gateway, self.env)
                if self._preflight is not checked or self._gateway_config != (device, identity):
                    raise ContractError(Refusal.DEVICE_UNAUTHORIZED)
                self._check_task(grant.task)
                tools = config.tools(list(checked[2]))
                receipt = await gateway.install(delivery, workspace=checked[1], local_tools=tools)
                if receipt != GrantReceipt(grant.task, grant.grant_id, grant.key_version, "installed"):
                    raise ContractError()
                return receipt.to_wire()
            if method == protocol.MODEL_DRAIN_CHECK:
                cursor = UsagePull.from_wire(params)
                if cursor.device != device:
                    raise ContractError(Refusal.DEVICE_MISMATCH)
                if gateway.has_grants or self.daemon.running() or self.daemon._starting:
                    raise ContractError(Refusal.OPERATION_DENIED)
                if await asyncio.to_thread(self.daemon.unconfirmed_results):
                    raise ContractError(Refusal.OPERATION_DENIED)
                batch = await gateway.pull(cursor)
                if batch.events or gateway.usage_degraded or gateway.has_grants:
                    raise ContractError(Refusal.OPERATION_DENIED)
                return cursor.to_wire()
            if method in (protocol.RESULT_ACK, protocol.RESULT_STATUS):
                fields = {"grant"} if method == protocol.RESULT_STATUS else {"grant", "after", "stderr_after"}
                if params.keys() != fields:
                    raise ContractError()
                grant = Grant.from_wire(params["grant"])
                if grant.plan.device != device:
                    raise ContractError(Refusal.DEVICE_MISMATCH)
                if method == protocol.RESULT_STATUS:
                    info = await asyncio.to_thread(self.daemon.terminal_record, grant)
                    return {"grant": grant.to_wire(), "after": info["frames"], "stderr_after": info["stderr_lines"]}
                self.daemon.ack_result(grant, after=params["after"], stderr_after=params["stderr_after"])
                return params
            target = public_params(method, params, device=device)
            if isinstance(target, UsagePull):
                return (await gateway.pull(target)).to_wire()
            if isinstance(target, UsageAck):
                return (await gateway.ack(target)).to_wire()
            if not isinstance(target, GrantTarget):
                raise ContractError()
            if method == protocol.DISPATCH_RECONCILE:
                return (await self.daemon.reconcile(target)).to_wire()
            if method == protocol.MODEL_GRANT_REVOKE:
                if self._preflight and self._preflight[0].target == target:
                    self._preflight = None
                receipt = await gateway.revoke(target)
                task = self.daemon.tasks.get(receipt.task)
                if task is not None and task.target == target:
                    task.end()
                return receipt.to_wire()
            return (await gateway.status(target)).to_wire()
        except ContractError as exc:
            raise _RefusedError(_INVALID_PARAMS, exc.code.value) from None
        except Exception:
            raise _RefusedError(_INTERNAL_ERROR, Refusal.GATEWAY_UNAVAILABLE.value) from None

    def managed_target(self, params: dict) -> GrantTarget:
        if self.daemon.ephemeral or not self._gateway_config or self.stream is not None:
            raise ContractError(Refusal.DEVICE_UNAUTHORIZED)
        target = GrantTarget.from_wire(params.get("target"))
        if target.device != self._gateway_config[0] or target.device != self.daemon.gateway_config.device():
            raise ContractError(Refusal.DEVICE_MISMATCH)
        return target

    def _check_task(self, task: str) -> None:
        if task in self.daemon.tasks or task in self.daemon._starting or self.daemon.record_dir(task).exists():
            raise ContractError(Refusal.DISPATCH_CONFLICT)

    async def launch(self, params: dict[str, Any]) -> dict[str, Any]:
        channel = self._channel(params, free=True)
        self._opening.add(channel)
        try:
            task = await self.daemon.launch(self, channel, params)
            self.channels[channel] = task
        finally:
            self._opening.discard(channel)
        return {"pid": task.proc.pid, "task": task.id}

    async def attach(self, params: dict[str, Any]) -> dict[str, Any]:
        channel = self._channel(params, free=True)
        task_id = _task_id({"task": params.get("task", "")})
        after = _number(params, "after", 0) or 0
        if after < 0:
            raise _RefusedError(_INVALID_PARAMS, "after must be a whole number")
        # Absent: no stderr is replayed, as before the lines were numbered.
        stderr_after = _number(params, "stderr_after")
        if stderr_after is not None and stderr_after < 0:
            raise _RefusedError(_INVALID_PARAMS, "stderr_after must be a whole number")
        info = _read_record(self.daemon.record_dir(task_id))
        live = self.daemon.tasks.get(task_id)
        if "target" in params or (info and "target" in info) or (live and live.target):
            try:
                target = self.managed_target(params)
                if info is None or info.get("target") != target.to_wire() or (live and live.target != target):
                    raise ContractError(Refusal.DISPATCH_CONFLICT)
            except ContractError as exc:
                raise _RefusedError(_INVALID_PARAMS, exc.code.value) from None
        self._opening.add(channel)
        try:
            answer = await self.daemon.attach(self, channel, task_id, after, stderr_after)
        finally:
            self._opening.discard(channel)
        task = self.daemon.tasks.get(task_id)
        if task is not None and task.rc is None:
            self.channels[channel] = task
        if info and "target" in info and _unsubmitted(info):
            answer["prompt_received"] = False
        return answer

    async def frame(self, params: dict[str, Any]) -> dict | None:
        line = params.get("line")
        channel = params.get("channel")
        task = self.channels.get(channel) if isinstance(channel, int) else None
        if task is not None and isinstance(line, str):
            if task.target is not None:
                delivery = asyncio.create_task(task.write(line))
                try:
                    return await asyncio.shield(delivery)
                except asyncio.CancelledError:
                    with contextlib.suppress(_RefusedError):
                        await delivery
                    raise
            return await task.write(line)
        return None

    async def stdin(self, params: dict[str, Any]) -> None:
        """A CLI agent's input: ``data`` written as it is, and its stdin closed after it when ``eof``."""
        channel = params.get("channel")
        task = self.channels.get(channel) if isinstance(channel, int) else None
        data = params.get("data", "")
        if task is not None and isinstance(data, str):
            await task.feed(data, eof=bool(params.get("eof")))

    async def cancel(self, params: dict[str, Any]) -> dict[str, Any]:
        task = self._task(params)
        await task._finish("cancelled")
        task.end()
        return {}

    async def close(self, params: dict[str, Any]) -> dict[str, Any]:
        task = self._task(params)
        await task._finish("cancelled")
        return {"rc": await task.close()}

    async def tasks(self, params: dict[str, Any]) -> dict[str, Any]:
        return {"tasks": self.daemon.list_tasks()}

    async def probe_agent(self, params: dict[str, Any]) -> dict[str, Any]:
        """Whether an agent's command is on this machine, on the PATH an agent here gets."""
        argv = _argv(params)
        path = _env(params).get("PATH") or (await self.env()).get("PATH")
        return {"found": shutil.which(argv[0], path=path)}

    async def shutdown(self, params: dict[str, Any]) -> dict[str, Any]:
        """The host is leaving: a stdio node ends its agents with it; a daemon's tasks go on."""
        self.stopping = True
        if self.daemon.ephemeral:
            await self.daemon.end_all()
        return {}


#: The file calls that touch a whole file -- a page read beside the file's
#: digest, a stat with one, a chunk, a write checked against one -- answered
#: in a thread, so the loop that answers the heartbeat and forwards every
#: agent's frames is not held for as long as a large file takes (measured
#: 2026-10-12: 3.5 s for a 1 GiB file, with no ping answered meanwhile).
_WHOLE_FILE = frozenset({protocol.READ, protocol.STAT, protocol.WRITE, protocol.EDIT, protocol.PULL})
#: The ones that change a file: alone, so what a write checked is what it writes over and what a read digests is one file.
_WRITERS = frozenset({protocol.WRITE, protocol.EDIT})


class _FileGate:
    """The whole-file calls, readers together and a writer alone, so what a read digests is the file it read.

    On the daemon's one loop nothing came between a read and a write; in a
    worker thread a page read and the digest taken beside it could land
    inside a write of the same file and leave with the old page and the new
    digest (measured 2026-10-13: 2 to 4 of some 50 reads during one write of
    a 400,000-line file), which a later ``fs/write`` carrying that digest as
    ``expect`` would take as leave to replace content never read. A waiting
    writer goes before new readers, so a stream of reads cannot keep it out.
    """

    def __init__(self) -> None:
        self._changed = threading.Condition()
        self._readers = 0
        self._writing = False
        self._writers_waiting = 0

    @contextlib.contextmanager
    def reading(self) -> Iterator[None]:
        with self._changed:
            while self._writing or self._writers_waiting:
                self._changed.wait()
            self._readers += 1
        try:
            yield
        finally:
            with self._changed:
                self._readers -= 1
                self._changed.notify_all()

    @contextlib.contextmanager
    def writing(self) -> Iterator[None]:
        with self._changed:
            self._writers_waiting += 1
            try:
                while self._writing or self._readers:
                    self._changed.wait()
            finally:
                self._writers_waiting -= 1
            self._writing = True
        try:
            yield
        finally:
            with self._changed:
                self._writing = False
                self._changed.notify_all()


_FILES = _FileGate()


def _apart(
    handler: Callable[[dict[str, Any]], Awaitable[dict[str, Any]]],
    params: dict[str, Any],
    *,
    writes: bool,
    protected: Path | None = None,
) -> dict[str, Any]:
    """``handler`` run to completion in this worker thread, on a loop of its own, through the file gate."""
    with _FILES.writing() if writes else _FILES.reading():
        if writes and protected is not None:
            path = (Path.home() / Path(_text(params, "path")).expanduser()).resolve()
            if path.is_relative_to(protected.resolve()):
                raise _RefusedError(_INVALID_PARAMS, Refusal.OPERATION_DENIED.value)
        return asyncio.run(handler(params))


_HANDLERS: dict[str, Callable[[dict[str, Any]], Awaitable[dict[str, Any]]]] = {
    protocol.PING: _ping,
    protocol.PROBE_MACHINE: _probe_machine,
    protocol.SESSION_DIR: _session_dir,
    protocol.READ: _read,
    protocol.LIST: _list,
    protocol.FIND: _find,
    protocol.GREP: _grep,
    protocol.STAT: _stat,
    protocol.WRITE: _write,
    protocol.EDIT: _edit,
    protocol.PULL: _pull,
}


def _node_handlers(node: Node) -> dict[str, Callable[[dict[str, Any]], Awaitable[Any]]]:
    return {
        protocol.HELLO: node.hello,
        **{method: partial(node.gateway_request, method) for method in protocol.MODEL_CONTROL},
        protocol.AGENT_LAUNCH: node.launch,
        protocol.AGENT_ATTACH: node.attach,
        protocol.AGENT_FRAME: node.frame,
        protocol.AGENT_STDIN: node.stdin,
        protocol.AGENT_CANCEL: node.cancel,
        protocol.AGENT_CLOSE: node.close,
        protocol.TASK_LIST: node.tasks,
        protocol.MCP_OPEN: node.mcp_open,
        protocol.MCP_FRAME: node.mcp_frame,
        protocol.MCP_CLOSE: node.mcp_close,
        protocol.PROBE_AGENT: node.probe_agent,
        protocol.SHUTDOWN: node.shutdown,
    }


async def handle(frame: Any, node: Node | None = None) -> dict[str, Any] | None:
    """The answer to one decoded line, or ``None`` when nothing is owed (a notification).

    ``node`` holds the methods that need the connection's state -- its
    channels, the daemon behind it -- and is absent only where none of them
    is asked for.
    """
    if not isinstance(frame, dict) or not isinstance(frame.get("method"), str):
        return None
    method = frame["method"]
    request_id = frame.get("id")
    params = frame.get("params")
    handler = _HANDLERS.get(method) or (_node_handlers(node).get(method) if node is not None else None)
    if handler is None and method == protocol.HELLO:
        handler = _hello
    if request_id is None:
        # A notification: answered by doing, never by a frame.
        if (
            method in protocol.MODEL_CONTROL
            or method == protocol.HELLO
            or (method == protocol.AGENT_LAUNCH and isinstance(params, dict) and "target" in params)
        ):
            return None
        if handler is not None and isinstance(params, dict):
            with contextlib.suppress(Exception):
                await handler(params)
        return None
    try:
        if handler is None:
            raise _RefusedError(_METHOD_NOT_FOUND, f"unknown method {method!r}")
        if method in protocol.MODEL_CONTROL and type(request_id) is not int:
            return {"jsonrpc": "2.0", "id": None, "error": {"code": _INVALID_REQUEST, "message": "invalid_message"}}
        params = params or {}
        if not isinstance(params, dict):
            raise _RefusedError(_INVALID_PARAMS, "params must be an object")
        if method in _WHOLE_FILE:
            protected = node.daemon.gateway_config.directory if node is not None else None
            result = await asyncio.to_thread(_apart, handler, params, writes=method in _WRITERS, protected=protected)
        else:
            result = await handler(params)
        return {"jsonrpc": "2.0", "id": request_id, "result": result}
    except _RefusedError as exc:
        return {"jsonrpc": "2.0", "id": request_id, "error": {"code": exc.code, "message": exc.message}}
    except Exception as exc:  # noqa: BLE001 - the host gets a reason; the daemon keeps serving
        message = f"{type(exc).__name__}: {exc}"[:500]
        return {"jsonrpc": "2.0", "id": request_id, "error": {"code": _INTERNAL_ERROR, "message": message}}


async def _serve_one(node: Node, text: bytes) -> None:
    """Answer one line, on a task of its own, so a slow call holds nothing behind it."""
    try:
        frame = json.loads(text)
    except (ValueError, RecursionError):
        answer: dict[str, Any] | None = {
            "jsonrpc": "2.0",
            "id": None,
            "error": {"code": _PARSE_ERROR, "message": "not a JSON object"},
        }
    else:
        answer = await handle(frame, node)
    if answer is not None:
        with contextlib.suppress(OSError, ValueError, ConnectionError):
            await node.send(answer)
    if node.stopping:
        node.stopped.set()


async def serve(
    reader: asyncio.StreamReader,
    out: BinaryIO | asyncio.StreamWriter,
    daemon: Daemon | None = None,
    *,
    peer: int | None = None,
) -> None:
    """Answer one host until it hangs up or says shutdown; then its tasks are left running, or ended (stdio)."""
    node = Node(out, daemon, peer=peer)
    answering: set[asyncio.Task[None]] = set()
    stopped = asyncio.ensure_future(node.stopped.wait())
    try:
        while True:
            reading = asyncio.ensure_future(reader.readline())
            done, _ = await asyncio.wait({reading, stopped}, return_when=asyncio.FIRST_COMPLETED)
            if reading not in done:
                reading.cancel()
                return
            try:
                line = reading.result()
            except ValueError:
                # Longer than any request; the reader has dropped it and goes on.
                continue
            except (ConnectionError, OSError):
                return
            if not line:
                return
            text = line.strip()
            if not text:
                continue
            task = asyncio.create_task(_serve_one(node, text))
            del text, line, reading, done
            answering.add(task)
            task.add_done_callback(answering.discard)
    finally:
        stopped.cancel()
        if answering:
            # The answers already under way get a moment to go out; a host
            # that hung up is not waited for.
            _, late = await asyncio.wait(answering, timeout=_ANSWER_DRAIN_S)
            for task in late:
                task.cancel()
        if node.daemon.ephemeral:
            await node.end_all()
        else:
            await node.detach_all()


def run_stdio() -> int:
    """Serve on this process's stdin and stdout; return when the host hangs up, the agents ended with it."""
    out = sys.stdout.buffer
    # stdout is the protocol. Anything that prints by accident -- a library, a
    # stray debug line -- goes to stderr instead of corrupting a frame.
    sys.stdout = sys.stderr

    async def main() -> None:
        loop = asyncio.get_running_loop()
        reader = asyncio.StreamReader(limit=_LINE_LIMIT)
        await loop.connect_read_pipe(lambda: asyncio.StreamReaderProtocol(reader), sys.stdin)
        await serve(reader, out)

    asyncio.run(main())
    return 0


async def _connection(daemon: Daemon, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
    try:
        await serve(reader, writer, daemon, peer=_peer_pid(writer.get_extra_info("socket")))
    finally:
        with contextlib.suppress(OSError, ConnectionError):
            writer.close()
            await writer.wait_closed()


async def run_daemon_async(root: Path, *, idle_s: float = IDLE_EXIT_S) -> int:
    """Serve on the socket under ``root`` until idle for ``idle_s`` or told to stop; 0 when another daemon already does."""
    run_dir = own_dir(root / RUN_DIR)
    sock = socket_path(root)
    if sock.parent != run_dir:
        own_dir(sock.parent)
    lock = (run_dir / f"{bundle.install_name()}.lock").open("w")
    try:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        lock.close()
        return 0
    try:
        sock.unlink()
    except FileNotFoundError:
        pass
    except OSError as exc:
        # Whatever is there is not this daemon's to remove -- in a directory
        # of this user's own, root's -- and the daemon does not listen beside it.
        lock.close()
        raise PermissionError(
            f"{sock} is in the way of the daemon and cannot be removed: {exc.strerror or exc}"
        ) from None
    pid_path(root).write_text(str(os.getpid()), encoding="utf-8")
    daemon = Daemon(root)
    daemon.sweep()
    daemon.recover()
    server = await asyncio.start_unix_server(partial(_connection, daemon), path=str(sock), limit=_LINE_LIMIT)
    os.chmod(sock, 0o600)
    stop = asyncio.Event()
    loop = asyncio.get_running_loop()
    for sig in (signal.SIGTERM, signal.SIGINT):
        with contextlib.suppress(NotImplementedError, RuntimeError):
            loop.add_signal_handler(sig, stop.set)

    async def _idle_watch() -> None:
        while not stop.is_set():
            await asyncio.sleep(min(_IDLE_CHECK_S, max(0.1, idle_s / 2)))
            quiet = not daemon.connections and not daemon.running() and not daemon.gateway.has_grants
            if quiet and time.monotonic() - daemon.last_activity > idle_s:
                stop.set()

    watcher = asyncio.create_task(_idle_watch())
    try:
        await stop.wait()
    finally:
        watcher.cancel()
        server.close()
        # Told to stop (a signal) with agents running: they end with the
        # daemon, as a deliberate stop should, and their exits go out on the
        # connections still open before those are closed; an idle exit has
        # neither. ``wait_closed`` waits for the connections, so they are hung
        # up first.
        await daemon.end_all()
        await asyncio.sleep(0)
        for node in list(daemon.connections):
            node.hang_up()
        with contextlib.suppress(OSError, asyncio.TimeoutError):
            await asyncio.wait_for(server.wait_closed(), timeout=_ANSWER_DRAIN_S)
        with contextlib.suppress(FileNotFoundError):
            sock.unlink()
        with contextlib.suppress(FileNotFoundError):
            pid_path(root).unlink()
        lock.close()
    return 0


def run_daemon(root: Path, *, idle_s: float = IDLE_EXIT_S) -> int:
    """Run the daemon of this install under ``root`` in this process; see :func:`run_daemon_async`."""
    sys.stdout = sys.stderr
    return asyncio.run(run_daemon_async(root, idle_s=idle_s))


__all__ = [
    "IDLE_EXIT_S",
    "LOST_RC",
    "Daemon",
    "Node",
    "capture_login_env",
    "handle",
    "run_daemon",
    "run_daemon_async",
    "pid_path",
    "run_stdio",
    "serve",
    "socket_path",
]
