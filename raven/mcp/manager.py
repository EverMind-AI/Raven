"""Per-server MCP connection lifecycle.

The live path for every MCP server the agent loop talks to: each server owns
a private ``AsyncExitStack`` so it can be attached, detached, and reconnected
independently while the loop runs (plugin install/uninstall, re-auth, config
edits -- no restart).

Ordering constraint worth flagging: ``disconnect`` withdraws the server's
tools *before* closing its stack, so the agent never sees a tool whose session
is already gone. A turn already in flight had those tools in its prompt, so its
next call lands on the registry's not-found answer, which names both readings
("unloaded, or the name is wrong") rather than accusing the model of guessing.

Locking model: the manager lock guards only the connection map and the
begin/commit edges of a connect. The transport handshake itself runs
*outside* the lock — an OAuth connect legitimately blocks for minutes while
the user is in the browser, and the 5s ``reload.mcp`` poll must keep getting
answers meanwhile. Each connect attempt carries an ``epoch`` token; commit
verifies the record still wants this attempt (same epoch, still
``connecting``) and rolls the attempt back otherwise, so a concurrent
disconnect/config-change during the handshake wins cleanly.

State transitions (``apply_config``/``connect`` drive them):

    disconnected -> connecting -> connected
                        |-> auth_required   (OAuth needed / token expired /
                        |                    parked at the browser step)
                        `-> error           (kept until config changes or an
                                             explicit connect() retries it —
                                             the 5s reload poll must not turn
                                             a dead server into a retry storm)

``auth_required`` is reached two ways. A connect that *failed* with an auth
error rests there until an explicit ``connect()``. A background connect that
*parked* at the browser-authorization step is moved there immediately — while
its attempt keeps running: ``sync`` stops awaiting it, the state tells every
poller who the wait is on, and if the user completes the authorization the
still-live attempt commits and the server flips to ``connected`` on its own.
The commit/abort checks therefore accept ``auth_required`` alongside
``connecting`` when the epoch matches.
"""

from __future__ import annotations

import asyncio
import time
from contextlib import AsyncExitStack, suppress
from dataclasses import dataclass, field
from functools import partial
from typing import Any, Callable

from loguru import logger

from raven.agent.tools.registry import ToolRegistry, admit_tool
from raven.mcp.client import (
    Connected,
    MCPToolWrapper,
    _session_transport_dead,
    connect_mcp_server,
    is_transport_closed,
    resolve_transport,
)
from raven.mcp.naming import tool_name as _resolve_name
from raven.mcp.oauth import OAUTH_FLOW_TIMEOUT
from raven.mcp.report import ApplyReport
from raven.sandbox import SandboxInitError

MCPState = str  # "disconnected" | "connecting" | "connected" | "auth_required" | "error"

_ERROR_MAX = 300

# Handshake progress bound. Generous: a cold stdio server may download its
# package on first run. A connect parked at the browser-authorization step
# does not count against it (see _handshake_watchdog).
_HANDSHAKE_TIMEOUT = 90.0
# How long a server may stay exempt from that bound because it is parked at the
# browser-authorization step. Derived, not chosen: it has to outlast the OAuth
# flow's own timeout so a real flow always resolves first and only a leaked one
# hits this. A literal here would invert the moment that timeout is raised.
_REAP_ROUNDS = 5
"""How many times ``reap_attempts`` re-reads the task sets before giving up.

More than one because a connect can be registered while the previous batch is
being awaited; bounded because the alternative is a shutdown a busy reload can
hold open indefinitely."""

_AUTH_PARK_GRACE = 120.0
_AUTH_PARK_MAX = OAUTH_FLOW_TIMEOUT + _AUTH_PARK_GRACE


def _log_detached_connect(task: "asyncio.Task") -> None:
    """Report a connect attempt that finished after sync stopped awaiting it.

    Success needs no line here -- the commit already logs it and broadcasts
    ``mcp.status``. A failure would otherwise vanish: no caller holds this
    task any more.
    """
    if task.cancelled():
        return
    exc = task.exception()
    if exc is not None:
        logger.warning("MCP: a connect left running behind an authorization failed: {}", exc)


_OWNER_TEARDOWN_TIMEOUT = 10.0


def _budget_clock() -> float:
    """aclose()'s budget clock; apart from the loop clock so tests can script it."""
    return time.monotonic()


class _Occupied:
    """Membership view: live registry names plus names claimed in this batch."""

    def __init__(self, live: ToolRegistry, claimed: set[str]) -> None:
        self._live, self._claimed = live, claimed

    def __contains__(self, name: str) -> bool:
        return name in self._claimed or name in self._live


class _StagedTools:
    """Off-registry landing zone for one attempt's tool wrappers.

    ``connect_mcp_server`` registers into this instead of the live registry; the
    manager publishes the wrappers only inside the epoch-checked commit, so a
    superseded or cancelled attempt never leaves anything live. Name clashes are
    judged against the live registry minus this server's own (stale) names, so
    other servers' tools still force a suffix but a reconnect keeps its names.
    """

    def __init__(self, live: ToolRegistry, server: str) -> None:
        self._live = live
        self._server = server
        self.tools: dict[str, tuple[Any, Any]] = {}

    def __contains__(self, name: str) -> bool:
        if name in self.tools:
            return True
        ref = self._live.origin_of(name)
        return name in self._live and not (ref is not None and ref.server == self._server)

    def register(self, tool: Any, *, origin: Any = None) -> None:
        admit_tool(tool)
        self.tools[tool.name] = (tool, origin)

    def unregister(self, name: str) -> None:
        self.tools.pop(name, None)

    def names_from(self, server: str) -> list[str]:
        return [n for n, (_, o) in self.tools.items() if o is not None and o.server == server]

    def get(self, name: str) -> Any:
        entry = self.tools.get(name)
        return entry[0] if entry else None

    def has(self, name: str) -> bool:
        return name in self.tools

    def names(self) -> list[str]:
        return list(self.tools)


class _OwnedStack:
    """AsyncExitStack entered and closed on one dedicated owner task.

    AnyIO task groups / cancel scopes inside MCP transports (e.g.
    ``stdio_client`` and ``ClientSession``) must exit on the same asyncio task
    that entered them; closing from another task raises ``RuntimeError`` and
    can leave teardown incomplete. Running both ``connect_mcp_server`` and
    ``stack.aclose()`` inside one owner task guarantees same-task teardown
    regardless of which task later disconnects, reconnects, or calls
    ``aclose()``.
    """

    def __init__(
        self,
        close_event: asyncio.Event,
        task: asyncio.Task,
        ready: asyncio.Future[Connected],
        staged: "_StagedTools | None" = None,
    ) -> None:
        self._close_event = close_event
        self._task = task
        self.ready = ready
        self.task = task
        self.staged = staged

    def signal_close(self) -> None:
        """Ask the owner to stop, without waiting for it."""
        if not self._close_event.is_set():
            self._close_event.set()
            if (not self.ready.done() or self.ready.cancelled()) and not self._task.cancelling():
                self._task.cancel()

    async def aclose(self) -> None:
        self.signal_close()
        try:
            await asyncio.wait_for(asyncio.shield(self._task), timeout=_OWNER_TEARDOWN_TIMEOUT)
        except asyncio.TimeoutError:
            logger.warning("MCP owner task teardown exceeded {}s; cancelling", _OWNER_TEARDOWN_TIMEOUT)
            self._task.cancel()
            await asyncio.wait({self._task}, timeout=_OWNER_TEARDOWN_TIMEOUT)
        except asyncio.CancelledError:
            if asyncio.current_task().cancelling():
                raise


def _is_local_stdio_server(cfg: Any, executor: Any) -> bool:
    """True when server uses local (non-sandboxed) stdio transport.

    Auto-reconnect on transport death is restricted to local stdio child
    processes: HTTP/SSE transports have distinct OAuth/auth_required failure
    modes and sandboxed stdio processes are owned by the sandbox executor's
    ``executor_lost`` lifecycle.
    """
    return resolve_transport(cfg) == "stdio" and (
        executor is None or not (executor.is_sandboxed or executor.supports_process_spawning)
    )


@dataclass
class MCPConnection:
    """Live record for one configured server."""

    name: str
    config: Any
    stack: _OwnedStack | None = None
    state: MCPState = "disconnected"
    error: str | None = None
    epoch: object | None = None
    """Identity of the in-flight connect attempt; commit checks it so a
    disconnect/reconfigure that raced the handshake invalidates the result."""
    auth_parked: asyncio.Event | None = None
    """Set when the current attempt reaches the browser-authorization step,
    so a caller that must not wait on a person can stop awaiting it."""
    session: Any = None
    """The live ``mcp.ClientSession``, for callers that address a server by name
    rather than through one of its tool wrappers.

    Written only at commit, under the same epoch check that accepts the tool
    registrations, and cleared the moment the stack closes. That is what makes
    ``session_of`` safe without a generation of its own: a losing attempt never
    stores its session, so nobody can be handed one whose stack is gone."""
    capabilities: Any = None
    """``ServerCapabilities`` from this server's handshake, or None until it
    connects. Which primitives it offers is stated once, at initialize, and
    cannot be asked again."""
    local_stdio: bool = False
    # Automatic reconnect preserves this epoch; explicit connect or reload replaces it.
    recovery_epoch: object | None = None
    executor_provider: Any = None
    fingerprint: Any = field(default=None, init=False)

    def __post_init__(self) -> None:
        self.fingerprint = _cfg_fingerprint(self.config)

    def set_config(self, cfg: Any) -> None:
        self.config = cfg
        self.fingerprint = _cfg_fingerprint(cfg)


def _cfg_fingerprint(cfg: Any) -> Any:
    """Comparable view of a server config, for change detection."""
    dump = getattr(cfg, "model_dump", None)
    return dump() if callable(dump) else cfg


def _same_config(conn: MCPConnection, cfg: Any) -> bool:
    if conn.config is cfg:
        return True
    return conn.fingerprint == _cfg_fingerprint(cfg)


def _drain_exception(task: "asyncio.Future") -> None:
    """Mark a finished task's exception retrieved, so asyncio stays quiet.

    A task nobody holds is not an error here -- see the call site -- but an
    unretrieved exception is printed at loop shutdown, and a wall of stack after
    a run that degraded correctly reads as a crash.
    """
    if task.cancelled():
        return
    task.exception()


class MCPConnectionManager:
    """Owns every MCP connection of one agent loop.

    ``post_connect`` runs after each successful connect — the loop passes
    ``_report_reserved_disabled_tools``, so an off switch naming a freshly
    registered MCP tool is reported if it names one of the meta-tools the loop
    owns. Withholding the tool itself needs nothing here: it is decided per
    request from the tool array. ``on_state_change`` receives a status snapshot on
    every transition (the gateway broadcasts it as ``mcp.status``);
    ``on_oauth_event`` receives ``(event, payload)`` from the OAuth flow
    (``oauth.pending`` / ``oauth.done``).

    ``executor_provider`` is an async callable resolving to the sandbox
    executor; it is awaited only when a connect actually happens, so a
    no-op ``apply_config`` never has to spin up the executor.
    """

    def __init__(
        self,
        registry: ToolRegistry,
        *,
        post_connect: Callable[[], None] | None = None,
        on_state_change: Callable[[dict], None] | None = None,
        on_oauth_event: Callable[[str, dict], None] | None = None,
        allow_auth_park: bool = True,
        credential_scope: str | Callable[[str], str | None] | None = None,
        handshake_timeout: float | None = None,
    ) -> None:
        self._registry = registry
        self._post_connect = post_connect
        self.on_state_change = on_state_change
        self.on_oauth_event = on_oauth_event
        # Where this manager's OAuth providers keep their tokens. None is the
        # host's own store; a manager built to authorize a playbook-carried
        # server passes that playbook's scope, so the carried server and a host
        # server of the same name never share a token file. A callable answers
        # per server name, for a manager that dials host and carried servers
        # side by side (the playbook pre-flight).
        self._credential_scope = credential_scope
        # A sub-agent connecting a session's servers inside ``session/new`` runs
        # under the host's ``readyTimeoutMs`` budget; its own bound has to be the
        # smaller one, or a wedged upstream fails the whole session on the host's
        # clock instead of costing this session that one server. None means the
        # module bound, read when the watchdog runs rather than bound here, so a
        # test that narrows ``_HANDSHAKE_TIMEOUT`` still reaches every manager.
        self._handshake_timeout = handshake_timeout
        # A manager owned by a short-lived batch (a playbook pre-flight) cannot
        # hold its caller for a browser round-trip: nobody is standing by to
        # finish one, and the run must not pay the flow timeout per server.
        self._allow_auth_park = allow_auth_park
        self._conns: dict[str, MCPConnection] = {}
        # Handshakes still running. Held because every wait on one is shielded,
        # so a parked OAuth attempt outlives its waiter -- and a task still
        # pending when the loop closes has its exception printed by
        # ``asyncio.run`` itself, whoever did or did not retrieve it. `aclose`
        # is where they get reaped.
        self._handshakes: set[asyncio.Future[Connected]] = set()
        self._owners: set[asyncio.Task] = set()
        self._lock = asyncio.Lock()
        # Names already warned about, so a config poll does not repeat itself.
        self._warned_names: set[str] = set()
        # Every live attempt task. A cancel of whoever started a sync reaches the
        # coroutine that was awaiting an attempt, not the attempt itself, and a
        # deliberately detached one has no awaiter at all -- so shutdown needs a
        # handle on them or the handshakes, transports and stdio children outlive
        # the manager that owns them.
        self._attempt_tasks: set[asyncio.Task] = set()
        self._reconnects: dict[str, asyncio.Task] = {}
        self._closing = False

    # ── Introspection ──────────────────────────────────────────────

    def status(self) -> list[dict]:
        """Snapshot of every known server, stable-ordered by name."""
        return [self._snapshot(c) for c in sorted(self._conns.values(), key=lambda c: c.name)]

    def session_of(self, server: str) -> Any:
        """The live session for one server, or None when it has none right now.

        The plain snapshot a caller uses when it holds a server *name* and nothing
        else. The resource and prompt meta-tools call :meth:`session_for_call`
        instead so a dead local stdio transport is respawned before their request.

        Safe without a generation of its own, because of where the session is
        written rather than what is checked here: only a committing attempt
        stores one, under the epoch check, and ``_disconnect_locked`` clears it
        in the same breath as closing the stack. A losing attempt therefore
        never publishes its session, so there is no way to be handed one whose
        stack is gone.

        ``connected`` is required on top of that: a record parked in
        ``auth_required`` may still have a live attempt behind it, and handing
        out its half-built session would let a caller talk to a server the user
        has not finished authorizing.
        """
        conn = self._conns.get(server)
        if conn is None or conn.state != "connected":
            return None
        return conn.session

    async def session_for_call(self, server: str) -> Any:
        """A session for one meta-tool call, respawning a dead local stdio transport.

        Resource and prompt tools address a server by name and have no wrapper to
        borrow ``MCPToolWrapper``'s pre-call check from. A locally spawned stdio
        session whose dispatcher already saw EOF is respawned once here before the
        call; other transports return their session untouched.
        """
        conn = self._conns.get(server)
        if conn is None or conn.state != "connected":
            return None
        session = conn.session
        if not conn.local_stdio or not _session_transport_dead(session):
            return session
        logger.warning("MCP server '{}': transport already closed before call, reconnecting once", server)
        return await self.reconnect_after_transport_error(
            server,
            session,
            "transport already closed",
            expected=(conn, conn.recovery_epoch, conn.fingerprint),
        )

    async def note_transport_error(self, server: str, session: Any, error: BaseException) -> None:
        """Reconnect after a meta-tool request hit a closed local stdio transport.

        The interrupted request is not replayed; the fresh session serves later calls.
        """
        if not is_transport_closed(error, session):
            return
        conn = self._conns.get(server)
        if conn is None or conn.state != "connected" or conn.session is not session or not conn.local_stdio:
            return
        logger.warning("MCP server '{}': transport closed, reconnecting once", server)
        await self.reconnect_after_transport_error(
            server,
            session,
            f"{type(error).__name__}: {error}",
            expected=(conn, conn.recovery_epoch, conn.fingerprint),
        )

    def servers_offering(self, primitive: str) -> list[str]:
        """Connected servers whose handshake declared ``primitive``, sorted.

        ``primitive`` is a field name on the SDK's ``ServerCapabilities`` --
        ``resources`` or ``prompts``. A server states what it offers once, at
        initialize, and cannot be asked again, so this reads what was captured
        then.

        The gate for whether the meta-tools exist at all. Most MCP servers offer
        only tools; advertising ``read_mcp_resource`` to a deploy where nothing
        serves resources spends schema on five calls that can only fail. This
        moves the tool list when a server connects or disconnects, which costs
        the prompt-cache prefix -- but that list was already moving at exactly
        those moments, because the server's own tools appear and disappear with
        it.
        """
        out = []
        for name, conn in self._conns.items():
            if conn.state != "connected" or conn.capabilities is None:
                continue
            if getattr(conn.capabilities, primitive, None) is not None:
                out.append(name)
        return sorted(out)

    def tool_map(self) -> dict[str, str]:
        """Registered tool name -> owning server name."""
        return {n: ref.server for n in self._registry.names() if (ref := self._registry.origin_of(n))}

    def _snapshot(self, conn: MCPConnection) -> dict:
        from raven.mcp.oauth import pending_url

        return {
            "name": conn.name,
            "transport": resolve_transport(conn.config) or "unknown",
            "state": conn.state,
            "connected": conn.state == "connected",
            "tool_count": len(self._registry.names_from(conn.name)),
            "error": conn.error,
            "enabled": bool(getattr(conn.config, "enabled", True)),
            # Present on every snapshot, null included. A reader that seeds this
            # from a pull needs the later `mcp.status` to carry the key in order
            # to clear it -- omitted, the merge leaves a settled server showing
            # the authorization link it was parked on.
            "auth_url": pending_url(conn.name),
        }

    def _set_state(self, conn: MCPConnection, state: MCPState, error: str | None = None) -> None:
        conn.state = state
        conn.error = error
        cb = self.on_state_change
        if cb is not None:
            try:
                cb(self._snapshot(conn))
            except Exception as e:  # noqa: BLE001 — a broken listener must not corrupt the connection
                logger.warning("MCP state listener failed for '{}': {}", conn.name, e)

    # ── Lifecycle ──────────────────────────────────────────────────

    async def connect(self, name: str, cfg: Any, *, executor_provider=None, interactive: bool = True) -> dict:
        """Connect (or force-reconnect) one server.

        Already-connected servers with unchanged config are left alone;
        anything else (disconnected / error / auth_required / config
        changed) is torn down and connected fresh — this is the explicit
        retry entry point for plug.auth and install flows.

        ``interactive`` defaults to True because this *is* the explicit retry
        entry point: a caller pressing it is watching. A caller that is only
        relaying the result to someone elsewhere -- the agent's ``plugin`` tool,
        whose asker may be on an IM channel -- passes False, so the flow mints
        the URL without taking this host's screen.
        """
        async with self._lock:
            conn = self._conns.get(name)
            if conn is not None and conn.state == "connected" and _same_config(conn, cfg):
                return self._snapshot(conn)
            if conn is not None and conn.state == "connecting":
                # A handshake is already running for this server. Starting a
                # second one would leave two live transports racing to commit,
                # and each holds a subprocess for up to the handshake bound -- so
                # a retry button pressed twice costs two servers, not one.
                return self._snapshot(conn)
            begun = await self._begin_connect_locked(name, cfg)
            if begun is None:
                conn = self._conns.get(name)
                return self._snapshot(conn) if conn is not None else {"name": name, "state": "disconnected"}
            conn, epoch = begun
        return await self._run_connect(conn, epoch, executor_provider, interactive=interactive)

    async def disconnect(self, name: str, *, drop: bool = False) -> None:
        """Detach one server. ``drop=True`` forgets the record entirely
        (server removed from config); ``drop=False`` keeps it visible as
        ``disconnected`` (server merely disabled).

        """
        async with self._lock:
            reconnect = await self._disconnect_locked(name, drop=drop)
        if reconnect is not None:
            await asyncio.wait({reconnect})

    async def executor_lost(self, reason: str) -> list[str]:
        """Every connected stdio server just lost its child process: the
        sandbox executor those transports ran under closed. Detach them and
        park the records in ``error`` -- the state the retry door
        (``connect``/authorize) owns -- instead of letting ``connected``
        stand for processes that are gone, which no reload would ever retry
        (the config did not change). HTTP and SSE transports do not ride the
        executor and are untouched; the next connect brings a fresh executor,
        because connects take a provider, not an instance.
        """
        lost: list[str] = []
        stacks: list[_OwnedStack] = []
        async with self._lock:
            # Phase 1: every sibling record leaves ``connected`` before any await.
            for conn in list(self._conns.values()):
                if conn.state != "connected" or resolve_transport(conn.config) != "stdio":
                    continue
                conn.epoch = None
                for t in self._registry.names_from(conn.name):
                    self._registry.unregister(t)
                stack, conn.stack = conn.stack, None
                conn.session = None
                conn.capabilities = None
                self._set_state(conn, "error", reason)
                lost.append(conn.name)
                if stack is not None:
                    stack.signal_close()
                    stacks.append(stack)
        # Phase 2, outside the lock: await teardown of everything collected.
        for stack in stacks:
            await self._close_stack(stack)
        if lost:
            logger.warning("MCP: sandbox executor closed under connected stdio server(s): {}", ", ".join(lost))
        return lost

    async def reconnect_after_transport_error(
        self, name: str, failed_session: Any, reason: str, *, expected: tuple[MCPConnection, object | None, Any]
    ) -> Any:
        """Respawn a local stdio server whose transport died; return the new session or None.

        Revalidation and ``_begin_connect_locked`` happen atomically under
        ``self._lock`` so a removed, disabled, or replaced server can never be
        revived or duplicated by a queued reconnect. Callers holding the same
        dead ``failed_session`` coalesce on one reconnect task.
        """
        async with self._lock:
            conn = self._conns.get(name)
            expected_conn, recovery_epoch, fingerprint = expected
            if (
                self._closing
                or conn is not expected_conn
                or conn.epoch is None
                or conn.recovery_epoch is not recovery_epoch
                or _cfg_fingerprint(conn.config) != fingerprint
                or not getattr(conn.config, "enabled", True)
                or not conn.local_stdio
            ):
                return None

            task = self._reconnects.get(name)
            if conn.state == "connected":
                if conn.session is not failed_session:
                    return None if _session_transport_dead(conn.session) else conn.session

                logger.warning(
                    "MCP server '{}': transport closed ({}); reconnecting",
                    name,
                    reason[:_ERROR_MAX],
                )
                previous_tools = {old: self._registry.registered(old) for old in self._registry.names_from(name)}
                begun = await self._begin_connect_locked(name, conn.config, recovery_epoch=recovery_epoch)
                if begun is None:
                    return None
                conn, epoch = begun
                task = asyncio.create_task(self._reconnect(conn, epoch, conn.executor_provider, previous_tools))
                self._reconnects[name] = task

                def _cleanup_reconnect(done_task: asyncio.Task) -> None:
                    _drain_exception(done_task)
                    if self._reconnects.get(name) is done_task:
                        del self._reconnects[name]

                task.add_done_callback(_cleanup_reconnect)
            elif conn.state != "connecting" or task is None or task.done() or task.cancelling():
                return None

        try:
            session = await asyncio.shield(task)
        except asyncio.CancelledError:
            if asyncio.current_task().cancelling():
                raise
            return None
        except Exception:  # noqa: BLE001 — _reconnect already parked the record in error
            return None
        async with self._lock:
            if (
                not self._closing
                and conn.recovery_epoch is recovery_epoch
                and conn.state == "connected"
                and conn.session is session
            ):
                return session
            return None

    async def _reconnect(
        self,
        conn: MCPConnection,
        epoch: object,
        executor_provider: Any,
        previous_tools: dict[str, Any] | None = None,
    ) -> Any:
        try:
            await self._run_connect(conn, epoch, executor_provider, local_stdio_only=True, reuse_tools=previous_tools)
        except Exception as e:  # noqa: BLE001
            logger.warning("MCP server '{}': reconnect failed: {}", conn.name, e)
            async with self._lock:
                current = self._conns.get(conn.name)
                if current is conn and current.epoch is epoch:
                    self._set_state(current, "error", f"reconnect failed: {e}"[:_ERROR_MAX])
            return None

        if conn.epoch is epoch and conn.state == "connected":
            return conn.session
        return None

    async def session_dead(self, name: str, session: Any, reason: str) -> None:
        """The retry on a fresh session died too: park the record in ``error``."""
        async with self._lock:
            conn = self._conns.get(name)
            if conn is None or conn.state != "connected" or conn.session is not session:
                return
            conn.epoch = None
            for t in self._registry.names_from(name):
                self._registry.unregister(t)
            stack, conn.stack = conn.stack, None
            conn.session = None
            conn.capabilities = None
            self._set_state(conn, "error", f"transport closed: {reason}"[:_ERROR_MAX])
            await self._close_stack(stack)

    def config_changed(self, cfg_servers: dict) -> bool:
        """Whether :meth:`apply_config` would do anything -- without doing it.

        This and :meth:`apply_config` are a pair, split because their costs
        differ by kind, not by degree: this one compares config in memory and
        is safe to call on a timer, that one talks to transports. Anything that
        can fire often asks here first. (An earlier revision declared the pair
        as two ``Protocol``
        classes; nothing referenced them, this repo runs no type checker, so
        they asserted a contract that nothing could check. The contract is
        stated here instead, where a reader of the implementation sees it.)

        The cheap gate in front of the expensive path: no connect, no
        subprocess, no network. Everything that can fire often (the reload RPC,
        a file-watch tick) asks this first, so a poll against unchanged config
        costs one ``model_dump`` per configured server instead of a reconnect
        storm. Cheap, not free -- worth knowing before putting it on a tight
        timer with a large server set.

        A server parked in ``error``/``auth_required`` with unchanged config
        reads as unchanged on purpose, matching what ``apply_config`` does with
        it: retrying a dead server on every poll is the storm this gate exists
        to prevent, and ``connect()`` is the explicit retry.
        """
        desired = {n: c for n, c in cfg_servers.items() if getattr(c, "enabled", True)}
        if set(desired) - set(self._conns):
            return True
        for name, conn in self._conns.items():
            if name not in desired:
                # A record config no longer wants. Only counts as work if there
                # is something to take away -- a record already down with no
                # tools is what a previous apply left behind. Note this must
                # not return the negative case: another record further along
                # may still have changed.
                if self._registry.names_from(name) or conn.state != "disconnected":
                    return True
            elif not _same_config(conn, desired[name]):
                return True
            elif conn.state == "disconnected":
                return True
        return False

    def _warn_unsanitary_names(self, cfg_servers: dict) -> None:
        """Say so when a server name will not survive into its tools' names.

        Not a rejection. A config file that this build refuses costs the user a
        raven that will not start, over a character -- too steep for a problem
        whose whole effect is that some names get rewritten. What is worth a
        line is that the rewriting is otherwise silent: the names the model
        sees, and the ones ``ext.list`` and the web panel show, are not the ones
        the config file spells, and nothing else says so.

        Deliberately *not* claimed here: that a ``disabled_tools`` entry stops
        matching. It does not. ``spellings`` generates the pre-sanitising form
        for every origin and ``resolve_configured`` tests an entry against them,
        which is what :func:`raven.mcp.naming.legacy_tool_name` exists for.

        Measured before choosing this: all 40 MCP servers in the shipped
        catalogue are already clean, and dashes survive sanitising, so the
        warning should be rare in practice.
        """
        from raven.mcp.naming import PREFIX, SEPARATOR
        from raven.providers.tool_names import is_sanitary, sanitary_form

        for name in cfg_servers:
            if name in self._warned_names or is_sanitary(name):
                continue
            self._warned_names.add(name)
            logger.warning(
                "MCP server '{}' has characters no provider accepts in a tool name; its tools "
                "register under '{}' instead, which is the name the model and the panels see. "
                "Existing tools.disabled_tools entries keep matching either spelling.",
                name,
                f"{PREFIX}{SEPARATOR}{sanitary_form(name)}{SEPARATOR}<tool>",
            )

    async def apply_config(
        self, cfg_servers: dict, *, executor_provider=None, attempts: dict | None = None
    ) -> ApplyReport:
        """Reconcile live connections with the desired config.

        Reconciling, not restarting: a server whose config is unchanged and
        whose connection is live is not touched at all, so applying config
        while turns are running costs nothing for the servers nobody edited.
        Servers in ``error``/``auth_required`` with unchanged config are NOT
        retried here (see module docstring); ``connect()`` retries them.

        """
        reloaded = 0
        tools_changed = False
        pending: list[tuple[MCPConnection, object]] = []
        retired: set[asyncio.Task] = set()

        self._warn_unsanitary_names(cfg_servers)
        async with self._lock:
            if self._closing:
                return ApplyReport(reloaded=0, tools_changed=False)
            desired = {n: c for n, c in cfg_servers.items() if getattr(c, "enabled", True)}

            for name in [n for n in self._conns if n not in desired]:
                conn = self._conns.get(name)
                if conn is None:  # a deadline-expired aclose() detached it
                    continue
                had_tools = bool(self._registry.names_from(name))
                was_live = conn.state != "disconnected"
                if name in cfg_servers:
                    # Merely disabled: keep the record visible, but track the
                    # new config so the snapshot reflects enabled=False.
                    conn.set_config(cfg_servers[name])
                reconnect = await self._disconnect_locked(name, drop=name not in cfg_servers)
                if reconnect is not None:
                    retired.add(reconnect)
                if was_live or had_tools:
                    reloaded += 1
                    tools_changed = tools_changed or had_tools

            for name, cfg in desired.items():
                conn = self._conns.get(name)
                if conn is not None:
                    if _same_config(conn, cfg):
                        if conn.state != "disconnected":
                            continue  # connected / connecting / parked in error
                    else:
                        # Recorded before the teardown, like the removal branch
                        # above: withdrawing a server's tools moves the
                        # model-facing surface whether or not the reconnect puts
                        # anything back, and a reconnect that fails or comes
                        # back empty otherwise reported the surface unchanged.
                        tools_changed = tools_changed or bool(self._registry.names_from(name))
                        reconnect = await self._disconnect_locked(name, drop=True)
                        if reconnect is not None:
                            retired.add(reconnect)
                if self._closing:  # shutdown began during a teardown await above
                    break
                begun = await self._begin_connect_locked(name, cfg)
                if begun is None:
                    break
                pending.append(begun)

        # Every pending server gets its attempt before anything is re-raised.
        # _begin_connect_locked already marked them all `connecting`, and the
        # guard above skips a record that is not `disconnected` -- so abandoning
        # the tail on the first failure would park those servers in `connecting`
        # permanently, which no later apply would retry.
        #
        # The attempts run concurrently: they share no state but the registry
        # (single-threaded asyncio dict ops) and the commit lock, and connecting
        # serially meant one slow server delayed every server behind it -- the
        # measured cost was a whole turn spent waiting on a handshake that had
        # nothing to do with it. The executor is resolved once, under a lock,
        # because ``_start_executor`` was written for one caller at a time.
        # Filled before the gather, so a caller whose apply is cancelled mid-flight
        # still holds what it began. It belongs to the caller and not to this
        # object: a manager-wide slot is overwritten by whichever apply started
        # most recently, and a reaper reading that slot resets the attempt the
        # NEWER apply owns -- which discards that attempt's transport on commit
        # while the loop still reports MCP as connected. See `reset_for_retry`.
        if attempts is not None:
            attempts.update({c.name: e for c, e in pending})

        first_error: SandboxInitError | None = None
        shared_executor = self._shared_executor_provider(executor_provider)
        results = await asyncio.gather(
            *[self._attempt_or_detach(conn, epoch, shared_executor) for conn, epoch in pending],
            return_exceptions=True,
        )
        if retired:
            await asyncio.wait(retired)
        for res in results:
            # ``reloaded`` counts records touched, not connections that came up:
            # the detach branch above counts too, and a detach is not a connect.
            # A caller wanting "did it work" reads the per-server states.
            reloaded += 1
            if isinstance(res, SandboxInitError):
                first_error = first_error or res
                continue
            if isinstance(res, BaseException):
                raise res
            tools_changed = tools_changed or res["tool_count"] > 0
        if first_error is not None:
            raise first_error

        return ApplyReport(reloaded=reloaded, tools_changed=tools_changed)

    def _shared_executor_provider(self, executor_provider):
        """Memoise ``executor_provider`` across one sync's concurrent attempts."""
        if executor_provider is None:
            return None
        lock = asyncio.Lock()
        cache: list = []

        async def _shared():
            async with lock:
                if not cache:
                    if self._closing:  # queued behind another attempt while shutdown began
                        return None
                    cache.append(await executor_provider())
                return cache[0]

        return _shared

    async def _attempt_or_detach(self, conn: MCPConnection, epoch: object, executor_provider) -> dict:
        """Await one connect attempt -- until it parks on a person.

        The moment the attempt reaches the browser-authorization step it stops
        being sync's business: the server is already marked ``auth_required``
        (the oauth.pending hook did that), the URL is already published, and
        the only thing left to wait on is the user. The attempt is left
        running -- not cancelled, its PKCE state is what the authorization
        link resolves against -- and commits or aborts on its own; the epoch
        check covers anything that changes meanwhile.
        """
        parked = conn.auth_parked
        task = asyncio.ensure_future(self._run_connect(conn, epoch, executor_provider))
        self._attempt_tasks.add(task)
        task.add_done_callback(self._attempt_tasks.discard)
        if parked is None:
            return await task
        park_wait = asyncio.ensure_future(parked.wait())
        try:
            done, _ = await asyncio.wait({task, park_wait}, return_when=asyncio.FIRST_COMPLETED)
        except asyncio.CancelledError:
            # ``asyncio.wait`` does not cancel what it waits on, so without this
            # the handshake -- and the stdio child and transport inside it --
            # survives the cancel and keeps using a sandbox executor the
            # canceller is about to close. Taken with us and awaited, so the
            # attempt's own abort path has run by the time this returns.
            task.cancel()
            with suppress(BaseException):
                await task
            raise
        finally:
            park_wait.cancel()
        if task in done:
            return await task
        task.add_done_callback(_log_detached_connect)
        return self._snapshot(conn)

    async def reap_attempts(self, remaining: Callable[[], float] | None = None) -> int:
        """Cancel and await every live attempt. Returns how many were live.

        The one place attempts are reaped. Two kinds reach here and neither has
        an awaiter that can stop it: one whose sync was cancelled (``asyncio.wait``
        does not cancel what it waits on), and one deliberately detached at the
        browser-authorization step -- right while the process lives, a leak once
        it is stopping.

        Both levels, because neither set covers the other. ``_attempt_tasks``
        holds only what ``apply_config`` started: ``connect()`` -- the explicit
        retry behind ``plug.auth`` and the installs -- awaits ``_run_connect``
        inline, so there is no attempt task to hold and its shielded handshake is
        the only handle anyone has on it. Going the other way, cancelling an
        attempt does reach the handshake inside it (``_handshake_watchdog`` takes
        its shielded task down when its own caller is cancelled), so for an
        ``apply_config`` attempt the second pass finds nothing.

        Re-read rather than snapshotted, because a connect can be started while
        this is awaiting the last batch -- a reload or an install landing on a
        stack that is shutting down. Bounded so a caller that never stops
        starting them cannot hold shutdown open.
        """
        reaped: set[asyncio.Task] = set()
        for _ in range(_REAP_ROUNDS):
            attempts = [t for t in self._attempt_tasks if not t.done()]
            reconnects = [t for t in self._reconnects.values() if not t.done()]
            # Whatever no attempt task spoke for -- see the docstring.
            live = attempts + reconnects + [t for t in self._handshakes if not t.done()]
            if not live:
                return len(reaped)
            reaped.update(attempts + reconnects)
            for t in attempts + reconnects:
                if not t.cancelling():
                    t.cancel()
            for ready in self._handshakes:
                ready.cancel()
            timeout = 5 if remaining is None else remaining()
            if timeout <= 0:
                break
            await asyncio.wait(live, timeout=timeout)
        # Neither set is cleared anywhere: the done callback each task carries is
        # what removes it, and dropping a reference to one this call did not
        # cancel is how a handshake registered mid-await survived an `aclose`
        # that then reported itself finished.
        logger.warning(
            "MCP: still starting connects after {} reap rounds; shutting down with {} left",
            _REAP_ROUNDS,
            len([t for t in (*self._attempt_tasks, *self._reconnects.values(), *self._handshakes) if not t.done()]),
        )
        return len(reaped)

    async def reset_for_retry(self, attempts: dict) -> list[str]:
        """Make one cancelled ``apply_config``'s attempts retryable.

        ``apply_config`` skips any record that is not ``disconnected``, and a
        reload deliberately does not retry an ``error`` row -- both correct for a
        server that failed on its own, and both fatal for one whose attempt was
        cancelled out from under it, which is then never tried again for the life
        of the process. This is the seam that makes such a cancel recoverable, so
        it is called by whoever did the cancelling.

        ``attempts`` is the name/epoch mapping THAT apply filled, held by the
        caller for the life of its own call. Never a scan of every record and
        never a shared "most recent apply" slot: both reach attempts this caller
        never began, and resetting one of those is worse than the bug this fixes.
        Its commit checks the state being rewritten, so the transport is
        discarded while the loop still reports MCP as connected, and the server
        is lost with no error anywhere.

        The epoch is the discriminator even within the mapping: a record whose
        epoch has moved on was taken over after this apply began, by a
        ``plug.auth`` or another apply, and belongs to that one now.
        ``connected`` and ``auth_required`` are left alone regardless -- the
        first holds a live session, the second a park whose attempt is still
        running and commits when the user clicks.
        """
        async with self._lock:
            names = []
            for name, epoch in attempts.items():
                conn = self._conns.get(name)
                if conn is None or conn.epoch is not epoch:
                    continue
                if conn.state in ("error", "connecting"):
                    self._set_state(conn, "disconnected", None)
                    names.append(name)
            return names

    async def _lock_within(self, timeout: float) -> bool:
        """Acquire ``self._lock`` within ``timeout``; the caller must release on True."""
        try:
            await asyncio.wait_for(self._lock.acquire(), timeout=timeout)
        except asyncio.TimeoutError:
            return False
        return True

    async def aclose(self) -> None:
        """Detach everything and forget all records (loop shutdown).

        One deadline, taken before anything else, bounds every wait below --
        lock acquisitions included -- and nothing waits once it has passed.
        """
        deadline = _budget_clock() + _OWNER_TEARDOWN_TIMEOUT

        def left() -> float:
            return max(0.0, deadline - _budget_clock())

        self._closing = True
        locked = await self._lock_within(left())
        try:
            reconnects = set(self._reconnects.values())
            for conn in list(self._conns.values()):
                if conn.stack is not None:
                    conn.stack.signal_close()
        finally:
            if locked:
                self._lock.release()
        # Reaping first: detaching wakes a parked handshake into failing, and a
        # handshake still running holds a stack the detach is about to close.
        await self.reap_attempts(left)
        if await self._lock_within(left()):
            try:
                for name in list(self._conns):
                    await self._disconnect_locked(name, drop=True, wait_stack=False)
            finally:
                self._lock.release()
        else:
            # Deadline spent: still withdraw tools and records. The detach has
            # no awaits of its own (wait_stack=False), so it needs no lock.
            logger.warning("MCP: shutdown deadline passed waiting for the manager lock; detaching without it")
            for name in list(self._conns):
                await self._disconnect_locked(name, drop=True, wait_stack=False)
        rem = left()
        if reconnects and rem > 0:
            await asyncio.wait(reconnects, timeout=rem)
        owners = [t for t in self._owners if not t.done()]
        if owners:
            pending = set(owners)
            rem = left()
            if rem > 0:
                _, pending = await asyncio.wait(owners, timeout=rem)
            for t in pending:
                t.cancel()
            if pending:
                logger.warning(
                    "MCP: {} owner task(s) survived shutdown: {}",
                    len(pending),
                    ", ".join(t.get_name() for t in pending),
                )

    # ── Connect machinery ──────────────────────────────────────────

    async def _begin_connect_locked(
        self, name: str, cfg: Any, *, recovery_epoch: object | None = None
    ) -> tuple[MCPConnection, object] | None:
        """Start a connect attempt; ``None`` when the manager is shutting down."""
        from raven.mcp.oauth import cancel_pending

        if self._closing:  # no record, no `connecting` notification
            return None
        existing = self._conns.get(name)
        if existing is not None and existing.state == "connected":
            # Withdrawn before the new attempt starts rather than after it
            # fails: a reconnect that does not come back would otherwise leave
            # the model holding tools whose session is gone. What a turn already
            # in flight sees instead is the registry's miss, which names both
            # readings (see ``ToolRegistry.execute``).
            await self._disconnect_locked(name, drop=False)
            if self._closing:  # shutdown began while the teardown yielded
                return None
        # A superseded attempt's authorization link must go stale NOW, not when
        # its flow times out: the new epoch below already dooms its commit, and
        # a link that still redeems would show success for an attempt whose
        # result is dropped while the new attempt waits on a click of its own.
        cancel_pending(name)

        conn = self._conns.get(name)
        if conn is None:
            conn = MCPConnection(name=name, config=cfg)
        else:
            conn.set_config(cfg)
        epoch = object()
        conn.epoch = epoch
        conn.recovery_epoch = recovery_epoch if recovery_epoch is not None else epoch
        conn.auth_parked = asyncio.Event()
        self._conns[name] = conn
        self._set_state(conn, "connecting")
        return conn, epoch

    def _connect_with_owned_stack(
        self,
        name: str,
        cfg: Any,
        executor: Any,
        http_auth: Any,
    ) -> _OwnedStack:
        """Run ``connect_mcp_server`` inside one owner task that also closes its stack.

        Keeping ``AsyncExitStack`` entry and exit inside the same asyncio task
        prevents AnyIO cancel-scope cross-task ``RuntimeError`` during later
        disconnect / reconnect / ``aclose()`` teardown.
        """
        loop = asyncio.get_running_loop()
        ready: asyncio.Future[Connected] = loop.create_future()
        ready.add_done_callback(_drain_exception)
        close_event = asyncio.Event()

        staged = _StagedTools(self._registry, name)

        async def _owner() -> None:
            try:
                async with AsyncExitStack() as stack:
                    connected = await connect_mcp_server(
                        name,
                        cfg,
                        staged,
                        stack,
                        executor=executor,
                        http_auth=http_auth,
                    )
                    ready.set_result(connected)
                    await close_event.wait()
            except BaseException as exc:
                if ready.done():
                    raise
                ready.set_exception(exc)

        owner_task = asyncio.create_task(_owner())
        owner_task.add_done_callback(_drain_exception)
        self._owners.add(owner_task)
        owner_task.add_done_callback(self._owners.discard)
        return _OwnedStack(close_event, owner_task, ready, staged)

    async def _run_connect(
        self,
        conn: MCPConnection,
        epoch: object,
        executor_provider,
        *,
        interactive: bool = False,
        local_stdio_only: bool = False,
        reuse_tools: dict[str, Any] | None = None,
    ) -> dict:
        """The unlocked half of a connect attempt: handshake, then commit.

        ``interactive`` travels to the OAuth seam and nowhere else: it decides
        whether this attempt may open a browser, not what it connects to.
        """
        name, cfg, fingerprint = conn.name, conn.config, conn.fingerprint
        stack: _OwnedStack | None = None
        try:
            reconnect = self._reconnects.get(name)
            if reconnect is not None and reconnect is not asyncio.current_task():
                await asyncio.wait({reconnect})
            if self._closing:
                async with self._lock:  # shutdown began: leave no transient record
                    if self._conns.get(name) is conn and conn.epoch is epoch and conn.state == "connecting":
                        del self._conns[name]
                return self._snapshot(conn)
            executor = await executor_provider() if executor_provider is not None else None
            if self._closing:
                async with self._lock:
                    if self._conns.get(name) is conn and conn.epoch is epoch and conn.state == "connecting":
                        del self._conns[name]
                return self._snapshot(conn)
            local_stdio = _is_local_stdio_server(cfg, executor)
            if local_stdio_only and not local_stdio:
                raise RuntimeError("MCP auto-reconnect requires local stdio")
            http_auth = None if local_stdio_only else await self._auth_for(conn, interactive=interactive)
            async with self._lock:
                if self._closing or self._conns.get(name) is not conn or conn.epoch is not epoch:
                    return self._snapshot(conn)
                if local_stdio_only and (
                    not getattr(conn.config, "enabled", True) or _cfg_fingerprint(conn.config) != fingerprint
                ):
                    return self._snapshot(conn)
                stack = self._connect_with_owned_stack(name, cfg, executor, http_auth)
            result = await self._handshake_watchdog(name, stack.ready)
            return await self._commit_connect(
                conn,
                epoch,
                stack,
                result,
                local_stdio,
                executor_provider,
                auto_reconnect=local_stdio_only,
                previous_tools=reuse_tools,
            )
        except SandboxInitError as e:
            try:
                await self._close_stack(stack)
            finally:
                await self._abort_attempt_resilient(conn, epoch, "error", str(e)[:_ERROR_MAX])
            raise
        except BaseException as e:
            if stack is not None and conn.stack is stack:
                raise
            if not isinstance(e, (Exception, BaseExceptionGroup)):
                # A cancelled turn or a shutdown, not the server's failure. Three
                # things still have to happen, and skipping any of them was a
                # worse bug than the leak this branch was added for:
                #
                # * the stack is ours and nothing else will reap it -- and the
                #   record reset below must run even when closing it re-raises
                #   our own cancellation, hence the ``finally``;
                # * the handshake's tool wrappers were staged off-registry, so
                #   there is nothing live to take back;
                # * the record must leave `connecting`. `apply_config` skips a
                #   record that is not `disconnected`, so one left mid-connect is
                #   never retried again for the life of the process.
                try:
                    await self._close_stack(stack)
                finally:
                    await self._abort_attempt_resilient(conn, epoch, "disconnected", "")
                raise
            state = "auth_required" if not local_stdio_only and self._is_auth_error(e) else "error"
            # anyio wraps the real failure in ExceptionGroup shells whose str()
            # is just "unhandled errors in a TaskGroup" — unwrap to the leaf so
            # logs and the GUI status pill name the actual cause.
            leaf: BaseException = e
            while isinstance(leaf, BaseExceptionGroup) and leaf.exceptions:
                leaf = leaf.exceptions[0]
            detail = f"{type(leaf).__name__}: {leaf}" if str(leaf) else type(leaf).__name__
            try:
                await self._close_stack(stack)
            finally:
                await self._abort_attempt_resilient(conn, epoch, state, detail[:_ERROR_MAX])
            logger.error("MCP server '{}': failed to connect: {}", name, detail)
            return self._snapshot(conn)

    async def _commit_connect(
        self,
        conn: MCPConnection,
        epoch: object,
        stack: _OwnedStack,
        result: Connected,
        local_stdio: bool,
        executor_provider: Any,
        *,
        auto_reconnect: bool = False,
        previous_tools: dict[str, Any] | None = None,
    ) -> dict:
        name = conn.name
        async with self._lock:
            # `auth_required` is a live state here, not a terminal one: the
            # oauth.pending hook moves a background attempt there while its
            # handshake keeps running, and this commit is that handshake
            # finishing. The epoch is what says whether the attempt still owns
            # the record.
            if (
                self._closing
                or self._conns.get(name) is not conn
                or conn.epoch is not epoch
                or conn.state not in ("connecting", "auth_required")
            ):
                # A shutdown, disconnect, or reconfigure won the race. The
                # wrappers were staged off-registry, so dropping them is all the
                # rollback needed: nothing stale is live and the winner's names
                # are intact.
                await self._close_stack(stack)
                return self._snapshot(conn)
            conn.stack = stack
            conn.session = result.session
            conn.capabilities = result.capabilities
            conn.local_stdio = local_stdio
            conn.executor_provider = executor_provider
            staged = stack.staged.tools if stack.staged is not None else {}
            claimed: set[str] = set()
            # This server's previous tools are replaced by the batch: withdraw
            # them first so every final name is checked against every live tool.
            old_tools = dict(previous_tools) if previous_tools is not None else {}
            for old in self._registry.names_from(name):
                old_tools.setdefault(old, self._registry.registered(old))
                self._registry.unregister(old)
            for staged_name in result.names:
                if staged_name not in staged:
                    continue
                tool, origin = staged[staged_name]
                if staged_name in claimed or staged_name in self._registry:
                    # Taken by this batch or by a live tool: re-resolve.
                    tool._name = self._free_name(name, origin.tool, claimed)
                    origin = tool.ref
                if auto_reconnect and isinstance(tool, MCPToolWrapper) and tool.name not in claimed:
                    previous = old_tools.pop(tool.name, None)
                    if isinstance(previous, MCPToolWrapper) and previous.adopt_session_from(tool):
                        tool, origin = previous, previous.ref
                claimed.add(tool.name)
                self._registry.register(tool, origin=origin)
            if local_stdio:
                reconnect = partial(
                    self.reconnect_after_transport_error,
                    expected=(conn, conn.recovery_epoch, conn.fingerprint),
                )
                for tool_name in self._registry.names_from(name):
                    wrapper = self._registry.registered(tool_name)
                    if isinstance(wrapper, MCPToolWrapper):
                        wrapper.bind_recovery(reconnect, self.session_dead)
            # No local copy of ``registered``: the blacklist may have just
            # unregistered some of those names, and the registry is what knows.
            live = self._registry.names_from(name)
            self._set_state(conn, "connected")
            # After the state flip, not before: post_connect runs the loop's
            # meta-tool sync, and ``servers_offering`` only counts a record
            # once it is "connected" -- pre-flip, the sync could never see the
            # server this commit just connected, so a plug.auth connect of the
            # sole resources server never gained (or, on a forced reconnect,
            # silently lost) the five meta-tools. The old order guarded a
            # blacklist that unregistered names at connect; it is report-only
            # now.
            if self._post_connect is not None:
                self._post_connect()
            logger.info("MCP server '{}': connected, {} tools registered", name, len(live))
            return self._snapshot(conn)

    async def _handshake_watchdog(self, name: str, ready: asyncio.Future[Connected]) -> Connected:
        """Await the handshake, but never forever.

        The MCP SDK's streamable-http transport can wedge: an exception in
        its HTTP auth flow (e.g. a failed dynamic client registration) dies
        in the transport's read task and never reaches ``initialize()``,
        which then waits for a response that cannot come. Without a bound
        the connection is 'connecting' for the rest of the process.

        A server parked at the browser-authorization step is exempt while
        it stays parked - that wait blocks on the user, and the OAuth flow
        enforces its own timeout. Only an *interactive* park earns that, though:
        a background connect nobody was asked to authorize has no click coming,
        so extending its leash buys nothing and costs the caller the whole flow
        timeout before the same degrade happens anyway.
        """
        self._handshakes.add(ready)
        ready.add_done_callback(self._handshakes.discard)
        deadline = asyncio.get_running_loop().time() + _AUTH_PARK_MAX
        bound = self._handshake_timeout if self._handshake_timeout is not None else _HANDSHAKE_TIMEOUT
        while True:
            try:
                return await asyncio.wait_for(asyncio.shield(ready), timeout=bound)
            except asyncio.TimeoutError:
                from raven.mcp.oauth import auth_wait_servers

                # The exemption is bounded. A flow whose redirect registered but
                # whose callback never arrives (the transport dying inside the
                # SDK's auth path is exactly what this watchdog exists for) leaks
                # its pending entry, and an unbounded exemption would then park
                # this server in `connecting` for the life of the process.
                if name in auth_wait_servers(parkable_only=True) and asyncio.get_running_loop().time() < deadline:
                    continue
                raise TimeoutError(f"MCP handshake made no progress for {_HANDSHAKE_TIMEOUT:.0f}s") from None
            except asyncio.CancelledError:
                if ready.cancelled() or asyncio.current_task().cancelling():
                    raise
                # The SDK cancelled the handshake from within (a leaked anyio
                # cancel scope around a failed HTTP auth flow). Letting the
                # CancelledError propagate would kill the whole connect task
                # and park the server in 'connecting' forever; it is a
                # connect FAILURE, so surface it as one.
                raise RuntimeError(
                    "MCP handshake was aborted by the transport - usually a failed "
                    "authorization flow (see the OAuth error above in the logs)"
                ) from None

    async def _abort_attempt_resilient(self, conn: MCPConnection, epoch: object, state: MCPState, error: str) -> None:
        """Run the abort under the lock even if more cancellations land while waiting for it."""
        cancelled = False
        while True:
            try:
                async with self._lock:
                    self._abort_attempt_locked(conn, epoch, state, error)
                break
            except asyncio.CancelledError:
                cancelled = True
        if cancelled:
            raise asyncio.CancelledError

    def _free_name(self, server: str, tool: str, claimed: set[str]) -> str:
        """A tool name no live tool and no earlier tool of this batch holds."""
        taken = _Occupied(self._registry, claimed)
        base = _resolve_name(server, tool, taken=taken)
        name, n = base, 1
        while name in taken:
            n += 1
            name = f"{base[: 64 - len(str(n)) - 1]}_{n}"
        return name

    def _abort_attempt_locked(
        self,
        conn: MCPConnection,
        epoch: object,
        state: MCPState,
        error: str,
    ) -> None:
        if self._conns.get(conn.name) is conn and conn.epoch is epoch and conn.state in ("connecting", "auth_required"):
            self._set_state(conn, state, error or None)

    async def _disconnect_locked(self, name: str, *, drop: bool, wait_stack: bool = True) -> asyncio.Task | None:
        """Detach one server's transport and withdraw its tools."""
        from raven.mcp.oauth import cancel_pending

        reconnect = self._reconnects.get(name)
        if reconnect is not None and not reconnect.done() and not reconnect.cancelling():
            reconnect.cancel()
        conn = self._conns.get(name)
        if conn is None:
            return reconnect
        conn.epoch = None  # invalidates any in-flight attempt
        # Detach, not a newer attempt: this is the last thing a short-lived host
        # does, and a waiter told it was superseded sends the reader after a
        # second flow that never existed.
        cancel_pending(name, reason=f"MCP server {name!r} was detached before authorization completed")
        for t in self._registry.names_from(name):
            self._registry.unregister(t)
        # State leaves `connected` and the stack is detached BEFORE the teardown
        # await: a cancelled caller must never strand a connected record with no
        # tools and a closing transport. The shielded stack still finishes closing.
        stack, conn.stack = conn.stack, None
        # Dropped with the stack that owns them: the session is dead the moment
        # the stack closes, and the capabilities describe a connection that no
        # longer exists.
        conn.session = None
        conn.capabilities = None
        if drop:
            self._conns.pop(name, None)
        else:
            self._set_state(conn, "disconnected")
        if wait_stack:
            await self._close_stack(stack)
        elif stack is not None:
            stack.signal_close()  # the caller reaps owners under one shared deadline
        return reconnect

    @staticmethod
    async def _close_stack(stack: _OwnedStack | None) -> None:
        if stack is None:
            return
        try:
            await stack.aclose()
        except (Exception, BaseExceptionGroup) as exc:
            logger.warning("MCP transport teardown failed: {}", exc)

    # ── OAuth seam ─────────────────────────────────────────────────

    async def _auth_for(self, conn: MCPConnection, *, interactive: bool = False):
        """httpx.Auth for this server's HTTP transport; None = no auth."""
        cfg = conn.config
        if getattr(cfg, "auth", "none") != "oauth":
            return None
        from raven.mcp.oauth import provider_for

        parked = conn.auth_parked

        def notify(event: str, payload: dict) -> None:
            if event == "oauth.pending":
                # The connect just parked on a person. Say so in the state
                # machine right away -- a background caller stops awaiting on
                # the event, and every poller sees who the wait is on -- while
                # the attempt itself keeps running so a completed authorization
                # still commits. Only a background connect flips the state: an
                # interactive one (plug.install / plug.auth) is being watched
                # by the flow that asked for it.
                if not interactive and conn.state == "connecting":
                    self._set_state(conn, "auth_required", "waiting for browser authorization")
                if parked is not None:
                    parked.set()
            if self.on_oauth_event is not None:
                self.on_oauth_event(event, payload)

        return await provider_for(
            conn.name,
            cfg,
            notify=notify,
            interactive=interactive,
            can_park=self._allow_auth_park,
            scope=self._credential_scope(conn.name) if callable(self._credential_scope) else self._credential_scope,
        )

    @staticmethod
    def _is_auth_error(exc: BaseException) -> bool:
        """Whether a connect failure means "user must (re)authorize"."""
        from raven.mcp.oauth import is_auth_error

        return is_auth_error(exc)


__all__ = ["MCPConnection", "MCPConnectionManager"]
