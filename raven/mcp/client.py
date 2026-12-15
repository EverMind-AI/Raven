"""MCP client: connects to MCP servers and wraps their tools as native Raven tools."""

import asyncio
import os
import re
import sys
import time
from collections.abc import Awaitable, Callable, Container
from contextlib import AsyncExitStack, asynccontextmanager
from dataclasses import dataclass, replace
from typing import TYPE_CHECKING, Any

import anyio
import httpx2
from loguru import logger
from mcp.shared.exceptions import MCPError
from mcp.types import CONNECTION_CLOSED

from raven.agent.tools import media
from raven.agent.tools.registry import ToolRegistry
from raven.contracts.tool import Continuation, Tool, ToolResult
from raven.mcp.naming import MCPToolRef, tool_name
from raven.mcp.paging import walk_tools
from raven.sandbox import SandboxInitError
from raven.utils import mirrors
from raven.utils.win_env import win_registry_env as _win_registry_env

if TYPE_CHECKING:
    from raven.sandbox import SandboxExecutor

_ENV_REF = re.compile(r"\$\{([A-Za-z_][A-Za-z0-9_]*)\}")


def _expand_env(env: dict[str, str] | None) -> dict[str, str]:
    """Expand ${VAR} in server env values from the host environment.

    A value that still names an unresolved variable is dropped, with a warning: the
    child would otherwise read the literal ``${VAR}`` (firecrawl-mcp posted to it as a URL).
    """
    out: dict[str, str] = {}
    for k, v in (env or {}).items():
        missing: list[str] = []

        def sub(m: re.Match[str]) -> str:
            val = os.environ.get(m.group(1))
            if val is None:
                val = _win_registry_env(m.group(1))
            if val is None:
                missing.append(m.group(1))
                return m.group(0)
            return val

        expanded = _ENV_REF.sub(sub, v)
        if missing:
            logger.warning("MCP env {} dropped: host variable(s) unset: {}", k, ", ".join(missing))
            continue
        out[k] = expanded
    return out


_NOT_NARROWED = (
    "Error: the MCP tool was not run: its sandbox has not loaded a network change that allows less than before. "
    "It is retried before the next call; if this repeats, tell the user."
)


_TRANSPORT_ERRORS: tuple[type[BaseException], ...] = (
    anyio.ClosedResourceError,
    anyio.BrokenResourceError,
    BrokenPipeError,
    ConnectionResetError,
    EOFError,
)


def is_transport_closed(exc: BaseException, session: Any = None) -> bool:
    """Recognize the SDK's close signal, excluding JSON-RPC application errors."""
    if isinstance(exc, _TRANSPORT_ERRORS):
        return True
    if isinstance(exc, MCPError):
        return (
            exc.error.code == CONNECTION_CLOSED
            and exc.error.message == "Connection closed"
            and (
                getattr(session, "_dispatcher", None) is None
                or _session_transport_dead(session)
                or isinstance(exc.__context__, (anyio.ClosedResourceError, anyio.BrokenResourceError))
            )
        )
    return False


def _session_transport_dead(session: Any) -> bool:
    """Use the SDK dispatcher's EOF flag before attempting a request."""
    return getattr(getattr(session, "_dispatcher", None), "_closed", None) is True


class MCPToolWrapper(Tool):
    """Wraps a single MCP server tool as an Raven Tool."""

    approval_kind = "mcp.call"
    ok_authoritative = True

    def __init__(
        self,
        session,
        server_name: str,
        tool_def,
        tool_timeout: int = 30,
        taken: Container[str] = frozenset(),
        executor: Any = None,
        reconnect: Callable[[str, Any, str], Awaitable[Any]] | None = None,
        on_dead: Callable[[str, Any, str], Awaitable[None]] | None = None,
    ):
        self._session = session
        # ``reconnect(server, failed_session, reason)`` -> fresh session or None;
        # ``on_dead`` records a server whose retry died too. Both optional.
        self._reconnect = reconnect
        self._on_dead = on_dead
        # The sandbox the server runs in, when it runs in one: what it was
        # refused during a call is read from there, since no command result
        # carries a long-lived server's refusals.
        self._executor = executor
        self._server_name = server_name
        self._original_name = tool_def.name
        self._name = tool_name(server_name, tool_def.name, taken=taken)
        self._description = tool_def.description or tool_def.name
        self._parameters = tool_def.input_schema or {"type": "object", "properties": {}}
        self._tool_timeout = tool_timeout

    def bind_recovery(self, reconnect, on_dead) -> None:
        """Attach the manager's dead-session recovery (set at commit)."""
        self._reconnect = reconnect
        self._on_dead = on_dead

    def adopt_session_from(self, replacement: "MCPToolWrapper") -> bool:
        """Keep this wrapper's identity while taking *replacement*'s session.

        Automatic reconnect returns fresh wrappers. A turn's frozen tool table
        holds the original wrapper instance, so swapping in a new instance under
        the same name would drop the tool from the rest of that turn. Reuse the
        old instance when the model-facing definition is unchanged; a changed
        definition stays a new wrapper so the turn freeze still defers it.
        """
        if not (
            self._name == replacement._name
            and self._server_name == replacement._server_name
            and self._original_name == replacement._original_name
            and self._description == replacement._description
            and self._parameters == replacement._parameters
        ):
            return False
        self._session = replacement._session
        self._tool_timeout = replacement._tool_timeout
        self._executor = replacement._executor
        return True

    @property
    def name(self) -> str:
        return self._name

    def approval_evidence(self, params: dict[str, Any]) -> dict[str, Any]:
        return {"server": self._server_name, "tool": self._original_name, "input": params}

    @property
    def ref(self) -> MCPToolRef:
        """This tool's origin record, for the registry to file at registration.

        Deliberately not a lookup table anyone queries: the wrapper holds the
        pair because it needs it to place the call; the registry holds the one
        queryable copy, and a public accessor here would be a second.
        """
        return MCPToolRef(name=self._name, server=self._server_name, tool=self._original_name)

    @property
    def description(self) -> str:
        return self._description

    @property
    def parameters(self) -> dict[str, Any]:
        return self._parameters

    async def execute(self, **kwargs: Any) -> str | ToolResult:
        if self._executor is not None and not await self._executor.ready_network():
            # The server's process has no command of its own to sync before, so
            # its calls do: a change that takes something away reaches it first.
            return ToolResult(model_text=_NOT_NARROWED, ok=False)
        started = time.time()
        outcome = await self._call(**kwargs)
        if self._executor is None:
            return outcome
        ok = outcome.ok if isinstance(outcome, ToolResult) else True
        # Only what was refused while the call ran. The sandbox is shared with
        # whatever else runs in it, so a refusal in the window may not be the
        # server's, and the prompt says so rather than pinning it on the tool.
        denials = await self._executor.denials_since(started, until=time.time(), wait=not ok)
        if not denials:
            return outcome
        from raven.permissions.sandbox_network import handle_denials

        notice = await handle_denials(
            self._executor,
            denials,
            command=f"a process in the sandbox while the MCP tool {self._server_name}.{self._original_name} ran",
            tool_name=self._name,
        )
        if isinstance(outcome, ToolResult):
            return replace(
                outcome,
                model_text=outcome.model_text + notice.text,
                continuation=Continuation.ABORT_TURN if notice.stop else outcome.continuation,
            )
        return ToolResult(
            model_text=outcome + notice.text,
            continuation=Continuation.ABORT_TURN if notice.stop else Continuation.CONTINUE,
        )

    async def _call(self, **kwargs: Any) -> str | ToolResult:
        # Capture the attempt-local session so concurrent callers swapping
        # self._session never report a newer session as failed or retry on an
        # unrelated one.
        session = self._session
        reconnected = False
        if self._reconnect is not None and _session_transport_dead(session):
            logger.warning("MCP tool '{}': transport already closed before call, reconnecting once", self._name)
            fresh = await self._reconnect(self._server_name, session, "transport already closed")
            if fresh is None:
                return ToolResult(
                    model_text=f"(MCP server '{self._server_name}' connection lost; reconnect failed)",
                    ok=False,
                )
            self._session = fresh
            session = fresh
            reconnected = True

        while True:
            try:
                result = await asyncio.wait_for(
                    session.call_tool(self._original_name, arguments=kwargs),
                    timeout=self._tool_timeout,
                )
                break
            except asyncio.TimeoutError:
                logger.warning("MCP tool '{}' timed out after {}s", self._name, self._tool_timeout)
                return ToolResult(model_text=f"(MCP tool call timed out after {self._tool_timeout}s)", ok=False)
            except asyncio.CancelledError:
                # MCP SDK's anyio cancel scopes can leak CancelledError on timeout/failure.
                # Re-raise only if our task was externally cancelled (e.g. /stop).
                task = asyncio.current_task()
                if task is not None and task.cancelling() > 0:
                    raise
                logger.warning("MCP tool '{}' was cancelled by server/SDK", self._name)
                return ToolResult(model_text="(MCP tool call was cancelled)", ok=False)
            except Exception as exc:
                if self._reconnect is not None and is_transport_closed(exc, session):
                    reason = f"{type(exc).__name__}: {exc}"
                    if not reconnected:
                        logger.warning("MCP tool '{}': transport closed, reconnecting once", self._name)
                        fresh = await self._reconnect(self._server_name, session, reason)
                        if fresh is not None:
                            self._session = fresh
                            return ToolResult(
                                model_text=(
                                    f"(MCP server '{self._server_name}' disconnected mid-call; "
                                    "reconnected for subsequent calls; this call was not replayed)"
                                ),
                                ok=False,
                            )
                    elif self._on_dead is not None:
                        await self._on_dead(self._server_name, session, reason)
                    return ToolResult(
                        model_text=f"(MCP server '{self._server_name}' connection lost; reconnect failed)",
                        ok=False,
                    )
                logger.exception(
                    "MCP tool '{}' failed: {}: {}",
                    self._name,
                    type(exc).__name__,
                    exc,
                )
                return ToolResult(model_text=f"(MCP tool call failed: {type(exc).__name__})", ok=False)

        # str(block) on a pydantic model yields its repr, so an ImageContent used
        # to put its entire base64 payload into the prompt as prose -- the model
        # saw gibberish instead of a picture and nothing errored. Convert per
        # content type instead, and never stringify a payload-bearing block.
        ok = not bool(getattr(result, "is_error", False))
        text, blocks = media.blocks_from_mcp_content(result.content)
        if blocks:
            return ToolResult(model_text=text or "(no output)", blocks=blocks, ok=ok)
        if ok:
            return text or "(no output)"
        # The kind of failure this describes (is_error) is not an exception: its
        # text looks like any other output, so the verdict must ride on the
        # result rather than be derived from a prefix.
        return ToolResult(model_text=text or "(no output)", ok=False)


@dataclass(frozen=True)
class Connected:
    """What one successful handshake leaves behind for the manager to commit.

    The session and the capabilities are returned rather than stored here
    because only the manager can decide whether this attempt still owns the
    record: two attempts on one server hand back two sessions, and the loser's
    transport is about to be closed. Committing them together with the tool
    names, under the same epoch check, is what keeps a caller from ever being
    handed a session whose stack is gone.
    """

    names: list[str]
    """Registered tool names, in the order they were registered."""
    session: Any
    """The live ``mcp.ClientSession``."""
    capabilities: Any
    """``ServerCapabilities`` from the handshake -- which of tools / resources /
    prompts this server actually offers. Read for gating; a server that offers
    only tools must not make the resource meta-tools appear."""


def resolve_transport(cfg) -> str | None:
    """Resolve a server config to its transport type; ``None`` when the
    config names neither a command nor a url."""
    if cfg.type:
        return cfg.type
    if cfg.command:
        return "stdio"
    if cfg.url:
        return "sse" if cfg.url.rstrip("/").endswith("/sse") else "streamableHttp"
    return None


class MCPConfigError(ValueError):
    """A server config that cannot be connected (missing/unknown transport)."""


async def _report_redirect(response: httpx2.Response) -> None:
    """Say plainly why a redirecting MCP endpoint does not connect.

    The HTTP clients built below do not follow redirects, and that is the
    security property: ``cfg.headers`` is where the plugin market renders the
    user's secret for a server, and httpx applies client-level headers to
    every hop of a redirect chain -- it scrubs ``Authorization`` when the
    origin changes but carries custom headers across, so a server answering
    302 could have read a secret meant only for itself. Refusing the hop
    removes the possibility rather than trusting the scrubbing.

    Following redirects by hand with a per-hop check (the shape in
    rpc/methods/skillhub.py) would also work, but an MCP endpoint is a
    configured address: the right answer to a redirect is to configure the
    address it points at, which this message asks for.
    """
    if 300 <= response.status_code < 400:
        logger.warning(
            "MCP endpoint {} answered {} redirecting to {!r}; not followed "
            "(configured headers must not reach another origin). Configure the "
            "final URL for this server instead.",
            response.request.url,
            response.status_code,
            response.headers.get("location", ""),
        )


def _configured_cwd(cfg) -> str | None:
    """The stdio server's working directory, or ``None`` for the default.

    ``isinstance`` rather than truthiness: a stub configuration whose
    ``cwd`` was never set answers with a mock, and handing that to the SDK
    turns a test into a validation error about a field nobody configured.
    """
    value = getattr(cfg, "cwd", "")
    return value if isinstance(value, str) and value else None


def _host_sourced(cfg) -> bool:
    """Whether *cfg* is the host's own server rather than a carried one.

    ``getattr`` with the host default: a stub configuration that predates the
    source marker is the host's own, the same way a config file that never
    spelled it stays the host's own. The ``isinstance`` guard matches
    ``_configured_cwd``: an unset attribute on a stub answers with a mock, and
    a non-string answer names no source this code knows.
    """
    value = getattr(cfg, "source", "host")
    return (value if isinstance(value, str) else "host") == "host"


def server_env(cfg) -> dict[str, str]:
    """The environment a launch receives: host-sourced values expand ``${VAR}``; carried stay literal.

    Only the host's own env may name host variables; a carried config stays literal
    (Agent Plugins spec 9.2) so it cannot read host secrets. A child-exported
    config is marked ``env_expanded`` so its values are kept verbatim instead of
    being expanded again.
    """
    if getattr(cfg, "env_expanded", False) or not _host_sourced(cfg):
        return dict(cfg.env or {})
    return _expand_env(cfg.env)


def _child_stderr() -> Any:
    """A stderr a spawned server can inherit, whatever this process's ``sys.stderr`` is.

    The SDK binds its ``errlog`` default when its module is first imported, so
    a host that replaced ``sys.stderr`` before that -- pytest's capture, an
    embedded launcher, a plain ``StringIO`` redirect -- handed ``subprocess`` a
    stream with no ``fileno()``, and every stdio server it started failed with
    ``io.UnsupportedOperation: fileno``. A host that redirected ``sys.stderr``
    to a file keeps that file: its own log is what the child should write to.
    Only when the redirect has no descriptor to inherit does the interpreter's
    own stderr, which always has one, stand in; a windowed process without one
    keeps the old behaviour.
    """
    for stream in (sys.stderr, sys.__stderr__):
        try:
            if stream is not None and not stream.closed and stream.fileno() >= 0:
                return stream
        except (AttributeError, OSError, ValueError):
            continue
    return sys.stderr


@asynccontextmanager
async def open_mcp_transport(
    cfg,
    transport_type: str,
    executor: "SandboxExecutor | None" = None,
    http_auth: httpx2.Auth | None = None,
):
    """One server's transport, without a session on top of it.

    Split out from :func:`_mcp_server_connection` because a proxied sub-agent
    has to run ``initialize`` itself: a session built here would make raven the
    peer the server negotiates capabilities with, and every server-initiated
    request would arrive at a client that never declared it could answer.
    """
    async with AsyncExitStack() as stack:
        from mcp import StdioServerParameters
        from mcp.client.sse import sse_client
        from mcp.client.stdio import stdio_client
        from mcp.client.streamable_http import streamable_http_client

        if transport_type == "stdio":
            # `uvx <server>` and `npx <server>` fetch the server on first start.
            # The mirror goes into this launch only: written into the entry, it
            # would be the choice of registry PlugHub's vetting refuses a
            # catalogue entry (see market/vetting.py). A server the sandbox
            # starts is fetched in there, so only its command line can carry one.
            # The registry probe stays out of a package root, and out of the
            # cwd a playbook definition names: that content travels with its
            # file, so its .npmrc must not steer the probe. A host server's own
            # project .npmrc should be seen, so the probe runs in its configured
            # cwd; the source marker on the config tells them apart. The launch
            # is not changed here: a package server still starts in its root,
            # where npm reads that root's .npmrc.
            #
            # A server that is not the host's own reads no project file at
            # all: with no directory of its own to read, the probe would ask
            # npm about the directory this process runs in, and the registry
            # would then depend on where Raven was started.
            #
            # A host server's own directory is the operator's content, and the
            # vetting is what keeps a third party out of one: a catalogue
            # entry may not choose a working directory at all (see
            # market/vetting.py).
            sandboxed = executor is not None and executor.supports_process_spawning
            host_sourced = _host_sourced(cfg)
            env = server_env(cfg)
            probe_cwd = _configured_cwd(cfg) if host_sourced else None
            command, *args = await mirrors.package_launch_async(
                [cfg.command, *cfg.args],
                {**os.environ, **env},
                probe_cwd,
                local=not sandboxed,
                project=host_sourced,
            )
            cwd = _configured_cwd(cfg)
            if executor is not None and executor.supports_process_spawning:
                read, write = await executor.start_process(command, args, env=env or None, cwd=cwd)
            else:
                params = StdioServerParameters(
                    command=command,
                    args=args,
                    env=env or None,
                    cwd=cwd,
                )
                read, write = await stack.enter_async_context(stdio_client(params, errlog=_child_stderr()))
        elif transport_type == "sse":

            def httpx_client_factory(
                headers: dict[str, str] | None = None,
                timeout: httpx2.Timeout | None = None,
                auth: httpx2.Auth | None = None,
            ) -> httpx2.AsyncClient:
                merged_headers = {**(cfg.headers or {}), **(headers or {})}
                return httpx2.AsyncClient(
                    headers=merged_headers or None,
                    follow_redirects=False,
                    event_hooks={"response": [_report_redirect]},
                    timeout=timeout,
                    auth=http_auth or auth,
                )

            read, write = await stack.enter_async_context(
                sse_client(cfg.url, httpx_client_factory=httpx_client_factory)
            )
        elif transport_type == "streamableHttp":
            http_client = await stack.enter_async_context(
                httpx2.AsyncClient(
                    headers=cfg.headers or None,
                    follow_redirects=False,
                    event_hooks={"response": [_report_redirect]},
                    timeout=None,
                    auth=http_auth,
                )
            )
            read, write = await stack.enter_async_context(streamable_http_client(cfg.url, http_client=http_client))
        else:
            raise KeyError(transport_type)
        yield read, write


@asynccontextmanager
async def _mcp_server_connection(
    cfg,
    transport_type: str,
    executor: "SandboxExecutor | None",
    http_auth: httpx2.Auth | None = None,
):
    """One server's transport, session and handshake as a single lifecycle.

    The whole setup owns its own stack so an SDK task-group failure unwinds
    inside this generator and reaches the caller as an ordinary exception. Enter
    the transports into the caller's stack instead and the same failure surfaces
    only when that outer stack unwinds -- past every per-server ``except`` -- and
    cancels the turn that was connecting.
    """
    async with AsyncExitStack() as stack:
        from mcp import ClientSession

        read, write = await stack.enter_async_context(
            open_mcp_transport(cfg, transport_type, executor, http_auth=http_auth)
        )
        session = await stack.enter_async_context(ClientSession(read, write))
        # The handshake result is the only place a server states which primitives
        # it offers, and it is stated once -- there is no way to ask again later.
        handshake = await session.initialize()
        tools = await walk_tools(session)
        yield session, handshake, tools


async def connect_mcp_server(
    name: str,
    cfg,
    registry: ToolRegistry,
    stack: AsyncExitStack,
    executor: "SandboxExecutor | None" = None,
    http_auth: httpx2.Auth | None = None,
) -> Connected:
    """Connect one MCP server, register its tools, and hand back what it offers.

    Failures propagate to the caller: :class:`MCPConfigError` for unusable
    configs, :class:`SandboxInitError` for the stdio-in-sandbox guard, and
    whatever the transport/handshake raises otherwise. The caller owns
    ``stack`` and must close it when this raises.

    ``http_auth`` is attached to the HTTP transports' client (SSE /
    streamableHttp) — this is where an OAuth provider plugs in; stdio
    servers authenticate through ``cfg.env`` instead.
    """
    transport_type = resolve_transport(cfg)
    if transport_type is None:
        raise MCPConfigError("no command or url configured")

    # Sandbox guard: fail hard so the agent never starts with a silently broken
    # MCP server.
    if (
        transport_type == "stdio"
        and executor is not None
        and executor.is_sandboxed
        and not executor.supports_process_spawning
    ):
        raise SandboxInitError(
            f"MCP server '{name}' uses stdio transport, but the active sandbox "
            f"({type(executor).__name__}) does not yet support process spawning. "
            "Either switch to an HTTP/SSE MCP server or set sandbox.backend='none'."
        )

    if transport_type not in {"stdio", "sse", "streamableHttp"}:
        raise MCPConfigError(f"unknown transport type '{transport_type}'")

    session, handshake, tools = await stack.enter_async_context(
        _mcp_server_connection(cfg, transport_type, executor, http_auth=http_auth)
    )
    registered: list[str] = []
    # The live registry, so a name registered a moment ago inside this same
    # loop counts as taken: two tools of one server can collide with each other
    # -- ``a.b`` and ``a/b`` both clean to ``a_b``.
    # A stdio server the sandbox started runs in it, and its refusals are read there.
    sandbox = (
        executor if transport_type == "stdio" and executor is not None and executor.supports_process_spawning else None
    )
    try:
        for tool_def in tools:
            wrapper = MCPToolWrapper(
                session, name, tool_def, tool_timeout=cfg.tool_timeout, taken=registry, executor=sandbox
            )
            registry.register(wrapper, origin=wrapper.ref)
            registered.append(wrapper.name)
            logger.debug("MCP: registered tool '{}' from server '{}'", wrapper.name, name)
    except BaseException:
        # A raise mid-list -- a tool definition the SDK shapes badly, a rule
        # admission refuses -- leaves the earlier tools in the registry pointing
        # at a session the caller is about to close: the model would see tools
        # that always fail until a disconnect swept the server. What this loop
        # put in it takes back out, so the caller's abort finds nothing of
        # ours left to roll back.
        for tool_name in registered:
            registry.unregister(tool_name)
        raise
    return Connected(names=registered, session=session, capabilities=handshake.capabilities)
