"""Local endpoints that put a host-held MCP connection within a sub-agent's reach.

One endpoint per (node, server). A downstream connection gets its own upstream
transport, and frames are relayed at the JSON-RPC message level -- which is what
makes the relay identical for stdio, sse and streamable HTTP.

No ``ClientSession`` is built here on purpose. The sub-agent runs ``initialize``
itself, so capabilities are negotiated between the sub-agent and the real server:
a session on this side would make raven the peer, and every server-initiated
request (sampling, elicitation, progress) would arrive at a client that never
declared it could answer.

Two things are nevertheless not transparent, and both are policy the host owes
whoever configured it: a stdio upstream is spawned under the host's sandbox
executor (:func:`_upstream_executor`), and the host's disabled-tool set is
applied to the frames that cross (:class:`_DenyPolicy`).
"""

from __future__ import annotations

import asyncio
import contextlib
import hashlib
import itertools
import os
import secrets
import shutil
import stat
import sys
import tempfile
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import httpx2
from loguru import logger
from pydantic import ValidationError

from raven.mcp.bridge import iter_raw_frames
from raven.mcp.client import open_mcp_transport, resolve_transport
from raven.mcp.naming import spellings
from raven.mcp.transport import TOKEN_BYTES, authenticate, unix_sockets_available
from raven.sandbox import SandboxInitError

_SOCKET_SUBDIR = "raven-mcp"
_HASH_LEN = 12

_counter = itertools.count()

ExecutorProvider = Callable[[], Awaitable[Any]]
"""An async callable resolving to the sandbox executor, started.

Same shape ``MCPConnectionManager`` takes, and for the same reason: it is
awaited only when an upstream is actually dialled, so an endpoint nobody
connects to never spins the sandbox up.
"""

_jsonrpc_adapter_cache: Any = None


def _jsonrpc_adapter() -> Any:
    """The validator for mcp 2.x's ``JSONRPCMessage``, which is a union type."""
    global _jsonrpc_adapter_cache
    if _jsonrpc_adapter_cache is None:
        from mcp.types import JSONRPCMessage
        from pydantic import TypeAdapter

        _jsonrpc_adapter_cache = TypeAdapter(JSONRPCMessage)
    return _jsonrpc_adapter_cache


def _socket_dir_path() -> Path:
    """Where this account's endpoint sockets live.

    The temp directory is shared, so the folder is named per account where the
    platform can tell accounts apart.
    """
    name = _SOCKET_SUBDIR
    if hasattr(os, "geteuid"):
        name = f"{name}-{os.geteuid()}"
    return Path(tempfile.gettempdir()) / name


def _socket_dir_error(d: Path, exc: OSError) -> OSError:
    """The error that says why a socket folder cannot be used as one."""
    try:
        st = os.lstat(d)
    except OSError:  # pragma: no cover - the entry can vanish between the open and the lstat
        return OSError(f"refusing socket directory {d}: {exc.strerror or exc}")
    if stat.S_ISLNK(st.st_mode):
        return OSError(f"refusing socket directory {d}: a symlink, not a directory")
    if not stat.S_ISDIR(st.st_mode):
        return OSError(f"refusing socket directory {d}: not a directory")
    if st.st_uid != os.geteuid():
        return OSError(f"refusing socket directory {d}: owned by uid {st.st_uid}, not by this account")
    return OSError(f"refusing socket directory {d}: it cannot be opened")


def _socket_dir_parent(parent: Path) -> None:
    """Refuse a parent folder where another account could rename our folder away.

    The socket folder's name carries the account id and the sub-agent is handed
    that name, so the name has to keep naming our folder until the bridge is
    done with it. A folder that other accounts may write allows that only when
    it is sticky and belongs to this account or to root: a sticky folder lets
    an account rename only what it owns, and the account that owns the folder
    can rename anything in it.
    """
    try:
        st = os.stat(parent)
    except OSError as exc:
        raise OSError(f"refusing socket directory {parent}: {exc.strerror or exc}") from None
    if not stat.S_ISDIR(st.st_mode):
        raise OSError(f"refusing socket directory {parent}: not a directory")
    mode = stat.S_IMODE(st.st_mode)
    if not mode & (stat.S_IWGRP | stat.S_IWOTH):
        return
    if mode & stat.S_ISVTX and st.st_uid in (os.geteuid(), 0):
        return
    raise OSError(
        f"refusing socket directory {parent}: another account could rename the socket folder there, "
        "because that folder is writable by others and is not a sticky folder this account or root owns; "
        "point the temp directory (TMPDIR) at a folder private to this account, or at a sticky one such as /tmp"
    )


def _open_socket_dir(d: Path) -> int:
    """Open the socket folder as a directory, refusing a symlink and a stranger's work.

    Opened rather than named: ``O_NOFOLLOW`` refuses a symlink standing where
    the folder belongs, and the descriptor describes the folder itself, so what
    is checked is the folder a socket will live in and not a link's target.
    """
    try:
        return os.open(d, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    except FileNotFoundError:  # pragma: no cover - the folder can vanish between the mkdir and the open
        raise OSError(f"refusing socket directory {d}: it does not exist") from None
    except OSError as exc:
        if isinstance(exc, PermissionError) and hasattr(os, "O_PATH"):
            # A folder this account owns whose mode keeps it shut: open it
            # without asking for access, so the mode can be fixed through it.
            try:
                return os.open(d, os.O_PATH | os.O_DIRECTORY | os.O_NOFOLLOW)
            except OSError as oexc:  # pragma: no cover - the entry can change between the two opens
                raise _socket_dir_error(d, oexc) from None
        raise _socket_dir_error(d, exc) from None


def _tighten_socket_dir(d: Path, fd: int) -> None:
    """Give the socket folder this account's mode, through the descriptor.

    The mode is set on the folder the descriptor names, so it cannot land on
    whatever a link at the path points at.
    """
    try:
        os.fchmod(fd, 0o700)
        return
    except OSError:
        pass
    # A descriptor opened without access cannot be chmod'ed; the folder it
    # names still can.
    os.chmod(f"/proc/self/fd/{fd}", 0o700)


def _socket_dir_handle() -> tuple[Path, int | None]:
    """The socket folder and a descriptor onto it, or None where accounts are not a thing.

    The descriptor is what the socket is later bound through, so the folder
    that was checked is the folder the socket lives in.
    """
    d = _socket_dir_path()
    if not hasattr(os, "geteuid"):  # pragma: no cover - Windows has no geteuid
        d.mkdir(mode=0o700, exist_ok=True)
        return d, None
    _socket_dir_parent(d.parent)
    try:
        os.mkdir(d, 0o700)
    except FileExistsError:
        pass
    fd = _open_socket_dir(d)
    try:
        st = os.fstat(fd)
        if st.st_uid != os.geteuid():
            raise OSError(f"refusing socket directory {d}: owned by uid {st.st_uid}, not by this account")
        if stat.S_IMODE(st.st_mode) != 0o700:
            _tighten_socket_dir(d, fd)
    except BaseException:
        os.close(fd)
        raise
    return d, fd


def socket_dir() -> Path:
    """The folder this account's endpoint sockets live under, made safe to use.

    A folder that exists already is only used if this account owns it and it is
    not loose: a folder somebody else owns turns every bind into EACCES at
    best, and a loose one lets them unlink and rebind the deterministic socket
    names, which nothing on a unix socket authenticates.
    """
    d, fd = _socket_dir_handle()
    if fd is not None:
        os.close(fd)
    return d


def _bind_target(dir_fd: int | None, path: Path) -> str:
    """The path to bind the socket through.

    Where the platform can name an open directory, the socket is bound through
    the descriptor: the folder's name is public -- it comes from the account
    id -- so anybody who can write in the temp directory can rename it and
    leave a folder of their own behind.
    """
    if dir_fd is not None and Path("/proc/self/fd").is_dir():
        return str(Path("/proc/self/fd") / str(dir_fd) / path.name)
    return str(path)


def _socket_id(path: Path) -> tuple[int, int] | None:
    """The socket's device and inode, or None when the path does not hold one."""
    try:
        st = os.stat(path)
    except OSError:
        return None
    return (st.st_dev, st.st_ino)


def _socket_inside(dir_fd: int | None, path: Path) -> bool:
    """Whether the socket that was bound is the one inside the folder that was checked."""
    if dir_fd is None or os.stat not in os.supports_dir_fd:
        return True
    try:
        inside = os.stat(path.name, dir_fd=dir_fd)
    except OSError:
        return False
    bound = _socket_id(path)
    return bound is not None and bound == (inside.st_dev, inside.st_ino)


def _unlink_socket(dir_fd: int | None, path: Path) -> None:
    """Remove the socket file, addressed through the folder descriptor where possible."""
    if dir_fd is not None and os.unlink in os.supports_dir_fd:
        with contextlib.suppress(FileNotFoundError):
            os.unlink(path.name, dir_fd=dir_fd)
        return
    path.unlink(missing_ok=True)


def _chmod_socket(dir_fd: int | None, path: Path, mode: int) -> None:
    """Set the socket file's mode, addressed through the folder descriptor where possible."""
    if dir_fd is not None and os.chmod in os.supports_dir_fd:
        os.chmod(path.name, mode, dir_fd=dir_fd)
        return
    path.chmod(mode)


async def _listen_unix(
    handler: Callable[[asyncio.StreamReader, asyncio.StreamWriter], None],
    path: Path,
    dir_fd: int | None,
) -> asyncio.AbstractServer:
    """Bind one endpoint socket, and keep it inside the folder that was checked.

    The socket is bound and its mode set through the folder's own descriptor,
    so a folder that was renamed and replaced between the check and the bind
    cannot move the socket into a folder somebody else owns.
    """
    _unlink_socket(dir_fd, path)
    listener = await asyncio.start_unix_server(handler, path=_bind_target(dir_fd, path))
    bound = _socket_id(path)
    try:
        if not _socket_inside(dir_fd, path):
            raise OSError(f"refusing socket {path}: it was not bound inside the socket folder")
        _chmod_socket(dir_fd, path, 0o600)
    except BaseException:
        listener.close()
        await listener.wait_closed()
        _unlink_socket(dir_fd, path)
        if bound is not None and _socket_id(path) == bound:  # pragma: no cover - path-bind fallback, no /proc/self/fd
            path.unlink(missing_ok=True)
        raise
    return listener


def bridge_command(*, path: str | None = None) -> list[str] | None:
    """The argv a sub-agent is handed, or ``None`` when no raven can be found.

    This build's own console script first, and resolving the name is the
    fallback rather than the rule: ``mcp bridge`` is a facility of the raven
    that holds the socket, so a lookup on somebody else's PATH can hand the
    child a *different* build. An older one answers the relay with "No such
    command 'mcp'" and every bridged server for that dispatch dies as a closed
    connection -- silently, because a sub-agent that cannot reach its servers
    still answers the turn.

    The PATH lookup stays for the case this cannot serve: a raven installed
    where the adapter runs but not beside this interpreter.
    """
    own = Path(sys.executable).with_name("raven.exe" if sys.platform == "win32" else "raven")
    if own.is_file() and os.access(own, os.X_OK):
        return [str(own), "mcp", "bridge"]
    exe = shutil.which("raven", path=path)
    return [exe, "mcp", "bridge"] if exe else None


class _DenyPolicy:
    """The host's tool off-switch, applied to one bridged connection.

    The relay is the only place it can happen. Nothing terminates MCP between
    the sub-agent and the real server, so a withheld tool is not withheld by
    anything the way the host's own registry withholds it -- the child would
    find it in ``tools/list`` and call it.

    The set is spelled in registered names (``mcp_<server>_<tool>``) while the
    wire carries the server's own names, and the mapping between them is not a
    concatenation: sanitising rewrites characters, a length cap truncates, and a
    collision appends a hash to whichever of two pairs committed second. So the
    comparison runs the other way -- :func:`~raven.mcp.naming.spellings`
    generates every name one pair could ever have been registered under, from
    the pair alone, and an entry matching any of them names this tool. Same test
    ``ToolRegistry.resolve_configured`` makes, for the same reason.

    It can over-deny in one shape, and that is the safe direction for an off
    switch: two servers can produce the same historical spelling (``a.b``/``a/b``
    both clean to ``a_b``), so an entry written for one of them denies the other
    here as well.
    """

    def __init__(self, server: str, disabled: frozenset[str]) -> None:
        self._server = server
        self._disabled = disabled
        self._verdicts: dict[str, bool] = {}
        self._listing: set[Any] = set()
        """Ids of this connection's in-flight ``tools/list`` requests, so the
        result that comes back can be recognised without inspecting every
        response the upstream sends."""

    def denies(self, tool: str) -> bool:
        """Whether the host withheld this server's ``tool``."""
        verdict = self._verdicts.get(tool)
        if verdict is None:
            verdict = bool(spellings(self._server, tool) & self._disabled)
            self._verdicts[tool] = verdict
        return verdict

    def refuse(self, message: Any) -> bytes | None:
        """The error frame this request is owed, or ``None`` to forward it as-is."""
        from mcp.types import INVALID_PARAMS, ErrorData, JSONRPCError, JSONRPCRequest

        root = message
        if not self._disabled or not isinstance(root, JSONRPCRequest):
            return None
        if root.method == "tools/list":
            self._listing.add(root.id)
            return None
        if root.method != "tools/call":
            return None
        name = (root.params or {}).get("name")
        if not isinstance(name, str) or not self.denies(name):
            return None
        logger.warning("mcp endpoint: refused disabled tool {!r} on server {!r}", name, self._server)
        reply = JSONRPCError(
            jsonrpc="2.0",
            id=root.id,
            error=ErrorData(code=INVALID_PARAMS, message=f"tool {name!r} is disabled by the host"),
        )
        return reply.model_dump_json(by_alias=True, exclude_none=True).encode() + b"\n"

    def redact(self, message: Any) -> None:
        """Drop every disabled tool from a ``tools/list`` result, in place."""
        from mcp.types import JSONRPCError, JSONRPCResponse

        if not self._listing:
            return
        root = message
        if isinstance(root, JSONRPCError) and root.id in self._listing:
            self._listing.discard(root.id)
            return
        if not isinstance(root, JSONRPCResponse) or root.id not in self._listing:
            return
        self._listing.discard(root.id)
        tools = root.result.get("tools")
        if not isinstance(tools, list):
            return
        root.result["tools"] = [
            entry
            for entry in tools
            if not (isinstance(entry, dict) and isinstance(entry.get("name"), str) and self.denies(entry["name"]))
        ]


@dataclass(frozen=True)
class _Upstream:
    """Everything one downstream connection needs to reach its own upstream."""

    server: str
    cfg: Any = field(repr=False)
    transport: str
    http_auth: httpx2.Auth | None = None
    resolve_executor: ExecutorProvider | None = None
    disabled_tools: frozenset[str] = frozenset()


async def _upstream_executor(up: _Upstream) -> Any:
    """The sandbox executor this upstream has to be spawned under.

    Threaded through rather than left unset: for a stdio server it is the host
    that spawns ``cfg.command``, so the confinement a configured sandbox
    promises for MCP processes has to hold whether the tool is called by the
    main loop or by a bridged sub-agent.

    The socket is unaffected by where the server ends up. The host is the client
    on this hop, and under a sandboxed executor it reaches the server over the
    streams ``start_process`` hands back -- the sub-agent's socket stays on the
    host side of that, touched only by this process.
    """
    executor = await up.resolve_executor() if up.resolve_executor is not None else None
    if (
        up.transport == "stdio"
        and executor is not None
        and executor.is_sandboxed
        and not executor.supports_process_spawning
    ):
        # The same hard failure ``connect_mcp_server`` makes, for the same
        # reason: falling through to a host spawn would drop the confinement
        # silently, and a bridged dispatch is the last place to discover that.
        raise SandboxInitError(
            f"MCP server '{up.server}' uses stdio transport, but the active sandbox "
            f"({type(executor).__name__}) does not support process spawning, so it cannot be "
            "bridged to a sub-agent either. Either switch to an HTTP/SSE MCP server or set "
            "sandbox.backend='none'."
        )
    return executor


async def _relay(up: _Upstream, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
    from mcp.shared.inbound import MCP_PROTOCOL_VERSION_HEADER
    from mcp.shared.message import ClientMessageMetadata, SessionMessage
    from mcp.types import JSONRPCRequest, JSONRPCResponse

    policy = _DenyPolicy(up.server, up.disabled_tools)
    initialize_id: str | int | None = None
    protocol_version: str | None = None
    # One writer, two producers: ``up_to_down`` forwards results and
    # ``down_to_up`` answers a refused call itself. Concurrent ``drain`` on one
    # StreamWriter trips an assertion in the flow-control mixin.
    downstream = asyncio.Lock()

    async def send_down(payload: bytes) -> None:
        async with downstream:
            writer.write(payload)
            await writer.drain()

    try:
        executor = await _upstream_executor(up)
        async with open_mcp_transport(up.cfg, up.transport, executor, http_auth=up.http_auth) as (up_read, up_write):

            async def down_to_up() -> None:
                nonlocal initialize_id, protocol_version
                async for frame in iter_raw_frames(reader):
                    try:
                        message = _jsonrpc_adapter().validate_json(frame)
                    except ValidationError as exc:
                        # One malformed frame must not take the connection with
                        # it: the SDK's own stdio reader wraps a decode failure
                        # as a stream item for the layer above to skip.
                        logger.warning("mcp endpoint: dropped a malformed frame: {}", exc)
                        continue
                    if (refusal := policy.refuse(message)) is not None:
                        await send_down(refusal)
                        continue
                    if isinstance(message, JSONRPCRequest) and message.method == "initialize":
                        initialize_id = message.id
                        protocol_version = None
                    metadata = (
                        ClientMessageMetadata(headers={MCP_PROTOCOL_VERSION_HEADER: protocol_version})
                        if protocol_version is not None
                        else None
                    )
                    await up_write.send(SessionMessage(message, metadata=metadata))
                logger.debug("mcp endpoint: the agent's side of {!r} ended", up.server)

            async def up_to_down() -> None:
                nonlocal initialize_id, protocol_version
                # The close belongs here rather than after teardown: an upstream
                # that dies mid-request leaves the sub-agent waiting on a reply
                # that will never come, and only an EOF on its side turns that
                # into a prompt error instead of its own timeout.
                try:
                    async for item in up_read:
                        if isinstance(item, Exception):
                            logger.debug("mcp endpoint: upstream stream error: {}", item)
                            continue
                        message = item.message
                        if isinstance(message, JSONRPCResponse) and message.id == initialize_id:
                            version = message.result.get("protocolVersion")
                            if isinstance(version, str) and version:
                                protocol_version = version
                            initialize_id = None
                        policy.redact(item.message)
                        payload = item.message.model_dump_json(by_alias=True, exclude_none=True)
                        await send_down(payload.encode() + b"\n")
                finally:
                    writer.close()
                # Said only when the upstream itself ended, never when this side
                # was cancelled by the other pump ending first: the line exists
                # to name which side ended, and a cancellation is not an end.
                logger.debug("mcp endpoint: the upstream for {!r} ended", up.server)

            pumps = (asyncio.create_task(down_to_up()), asyncio.create_task(up_to_down()))
            try:
                done, _ = await asyncio.wait(pumps, return_when=asyncio.FIRST_COMPLETED)
                for task in done:
                    if not task.cancelled() and (exc := task.exception()) is not None:
                        logger.warning("mcp endpoint: relay ended on {}: {}", type(exc).__name__, exc)
            finally:
                # Owned here, whichever way this scope is left -- including a
                # cancellation delivered straight into ``asyncio.wait``, which
                # cancels none of its futures. Leaving them running left the
                # downstream writer open until the upstream happened to die, and
                # ``close`` then paid its whole timeout waiting for a detach.
                for task in pumps:
                    task.cancel()
                writer.close()
                await asyncio.gather(*pumps, return_exceptions=True)
    except (Exception, BaseExceptionGroup) as exc:
        logger.error("mcp endpoint: upstream failed: {}", _causes(exc))
    finally:
        # Again, because cancellation can also land before the transport is
        # open: the downstream would then never be closed at all, and that is
        # the shape that made a reap sit out the full ``_CLOSE_TIMEOUT_S``.
        writer.close()


def _causes(exc: BaseException) -> str:
    """``exc`` named with its leaves, because a group's own message has none.

    An upstream that dies inside a TaskGroup surfaces as "unhandled errors in a
    TaskGroup (1 sub-exception)", which says only that something failed. The one
    line an operator gets for a bridged server that never came up has to name
    what actually went wrong.
    """
    leaves: list[str] = []

    def walk(e: BaseException) -> None:
        inner = getattr(e, "exceptions", None)
        if inner:
            for sub in inner:
                walk(sub)
            return
        leaves.append(f"{type(e).__name__}: {e}")

    walk(exc)
    return "; ".join(leaves) or f"{type(exc).__name__}: {exc}"


# Teardown bound. Cancelling the relays is what lets wait_closed return, so
# reaching this means a relay ignored its cancellation -- a wedged endpoint must
# not hold the dispatch that is trying to reap it.
_CLOSE_TIMEOUT_S = 10.0


@dataclass
class _Endpoint:
    listener: asyncio.AbstractServer
    path: Path | None
    relays: set[asyncio.Task]
    """In-flight relays for this endpoint. Tracked because ``close`` has to
    cancel them: ``Server.wait_closed`` returns only once every accepted
    connection has detached, so closing the listener alone blocks for as long as
    a sub-agent keeps its bridge open -- which is exactly the moment a node ends.
    """
    dir_fd: int | None = None
    """The socket folder's own descriptor, held so the socket file is removed
    from the folder that was checked rather than from a name that may since
    have been repointed at somebody else's folder.
    """


async def _settle(endpoint: _Endpoint, relays: list[asyncio.Task]) -> None:
    """Wait out one endpoint's teardown: its relays first, then its listener.

    The relays are awaited rather than left to finish detached, because each one
    owns an upstream transport and a stdio upstream is a process this host has
    to reap. ``wait_closed`` after them costs nothing: every relay closes its
    downstream writer before it starts on its upstream.
    """
    if relays:
        await asyncio.gather(*relays, return_exceptions=True)
    await endpoint.listener.wait_closed()


class McpEndpoints:
    """Every endpoint one host has open, indexed by node so a node can be reaped alone."""

    def __init__(
        self,
        *,
        executor_provider: ExecutorProvider | None = None,
        disabled_tools: frozenset[str] = frozenset(),
    ) -> None:
        self._by_node: dict[str, list[_Endpoint]] = {}
        self._executor_provider = executor_provider
        self._executor_lock = asyncio.Lock()
        self._executor_memo: list[Any] = []
        self._disabled_tools = frozenset(disabled_tools)
        # Unique per instance, and an instance is per dispatch. Nobody derives
        # these paths -- the creator writes each one into the stanza it hands the
        # sub-agent -- so determinism buys nothing and costs correctness: node ids
        # are unique only within one run, so two concurrent runs of the same
        # playbook would otherwise bind, unlink and reap each other's sockets.
        self._salt = f"{os.getpid()}-{next(_counter)}"

    def path_for(self, node_id: str, server: str) -> Path:
        """This instance's path for one (node, server) endpoint.

        A hash rather than the names themselves: AF_UNIX caps the whole path at
        104 bytes, and a playbook name plus a node id plus a server name
        concatenate past that -- where the failure surfaces as a bind error, far
        from its cause.
        """
        return socket_dir() / self._socket_name(node_id, server)

    def _socket_name(self, node_id: str, server: str) -> str:
        key = f"{self._salt}\0{node_id}\0{server}".encode()
        return f"{hashlib.sha256(key).hexdigest()[:_HASH_LEN]}.sock"

    async def _resolve_executor(self) -> Any:
        """The host's MCP executor, started once and shared by every relay.

        Memoised for the same reason the manager memoises it: the loop's
        ``_start_executor`` was written for one caller at a time, and an
        endpoint set can dial several upstreams at once.
        """
        async with self._executor_lock:
            provider = self._executor_provider
            if provider is not None and not self._executor_memo:
                self._executor_memo.append(await provider())
            return self._executor_memo[0] if self._executor_memo else None

    async def open(self, node_id: str, server: str, cfg, http_auth: httpx2.Auth | None = None) -> Path | str:
        # No None guard: resolve_transport returns None only for a config naming
        # neither a command nor a url, and resolve_grant already recorded that
        # one as invalid_transport rather than granting it.
        transport = resolve_transport(cfg)
        upstream = _Upstream(
            server=server,
            cfg=cfg,
            transport=transport,
            http_auth=http_auth,
            resolve_executor=self._resolve_executor if self._executor_provider is not None else None,
            disabled_tools=self._disabled_tools,
        )
        directory, dir_fd = _socket_dir_handle() if unix_sockets_available() else (None, None)
        path = directory / self._socket_name(node_id, server) if directory is not None else None
        token = secrets.token_hex(TOKEN_BYTES) if path is None else None
        relays: set[asyncio.Task] = set()

        async def _serve(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
            try:
                if token is None or await authenticate(reader, writer, token):
                    await _relay(upstream, reader, writer)
            finally:
                writer.close()

        def _accept(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
            task = asyncio.create_task(_serve(reader, writer))
            relays.add(task)
            task.add_done_callback(relays.discard)
            # Cancellation before the first step never enters _serve's finally.
            task.add_done_callback(lambda _: writer.close())

        if path is not None:
            try:
                listener = await _listen_unix(_accept, path, dir_fd)
            except BaseException:
                if dir_fd is not None:
                    os.close(dir_fd)
                raise
            address = path
        else:
            listener = await asyncio.start_server(_accept, "127.0.0.1", 0)
            port = listener.sockets[0].getsockname()[1]
            address = f"tcp://127.0.0.1:{port}/{token}"
        self._by_node.setdefault(node_id, []).append(_Endpoint(listener, path, relays, dir_fd))
        return address

    async def close(self, node_id: str) -> None:
        for endpoint in self._by_node.pop(node_id, []):
            endpoint.listener.close()
            relays = list(endpoint.relays)
            for task in relays:
                task.cancel()
            try:
                await asyncio.wait_for(_settle(endpoint, relays), timeout=_CLOSE_TIMEOUT_S)
            except asyncio.TimeoutError:
                logger.warning("mcp endpoint: node {!r} did not settle in {}s", node_id, _CLOSE_TIMEOUT_S)
            try:
                if endpoint.path is not None:
                    _unlink_socket(endpoint.dir_fd, endpoint.path)
            finally:
                if endpoint.dir_fd is not None:
                    os.close(endpoint.dir_fd)

    async def aclose(self) -> None:
        for node_id in list(self._by_node):
            await self.close(node_id)
