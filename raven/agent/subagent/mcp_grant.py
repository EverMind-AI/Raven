"""Resolve one dispatch's MCP server grant and project it to a backend."""

from __future__ import annotations

from collections.abc import Callable, Iterator, Mapping, Sequence
from contextlib import contextmanager
from dataclasses import dataclass, field, replace
from typing import Any, Literal, Protocol

from raven.agent.tools.registry import ToolRegistry
from raven.config.schema import MCPServerConfig
from raven.mcp.client import MCPToolWrapper, resolve_transport, server_env
from raven.mcp.endpoint import bridge_command
from raven.mcp.naming import MCPToolRef

GrantKind = Literal["raven-loop", "raven-cli", "acp"]
Transport = Literal["stdio", "http", "sse"]
MissingReason = Literal[
    "not_configured",
    "disabled",
    "invalid_transport",
    "not_connected",
    "auth_required",
    "credential_missing",
    "no_tools",
    "command_not_found",
]
WithheldReason = Literal[
    "oauth_interaction",
    "secret_export_denied",
]


@dataclass(frozen=True)
class McpServerView:
    """One configured MCP server and its host-side connection state.

    ``scope`` is set only when a run-scoped definition answered to the name: it
    is the credential scope that run's playbook owns, and the sign that
    ``state`` describes nothing (the host's manager never dials such a server).
    """

    name: str
    config: MCPServerConfig = field(repr=False)
    state: str | None
    scope: str | None = None


class McpSource(Protocol):
    """Read-only view of the host's live MCP configuration and tools."""

    def server(self, name: str) -> McpServerView | None: ...

    def tools(self, name: str) -> tuple["GrantedTool", ...]: ...

    def disabled_tools(self) -> frozenset[str]: ...

    def executor_provider(self) -> Any | None:
        """The sandbox executor a bridged upstream must be spawned inside.

        Carried here rather than threaded separately because this object already
        is the host's MCP view, and the setter that hands it to a backend already
        exists. ``None`` means no confinement is configured; a backend that
        cannot reach one still refuses a stdio server the sandbox would have had
        to contain, rather than spawning it on the host.
        """
        return None


def _names_the_same_service(a: MCPServerConfig, b: MCPServerConfig) -> bool:
    """Whether two definitions name the same service, whatever their provenance.

    ``source`` says who configured a server, not which service it is: a portable
    playbook that re-declares the host's own definition -- including a PlugHub
    catalog install -- still names the same service, so its in-process nodes keep
    the host's wrappers. A package server stays out of that fold -- its content
    travels with the package, so equality of the remaining fields is not evidence
    of the same service.
    """
    if {getattr(a, "source", "host"), getattr(b, "source", "host")} <= {"host", "catalog", "playbook"}:
        return a.model_dump(exclude={"source"}) == b.model_dump(exclude={"source"})
    return a == b


class LiveMcpSource:
    """Combine public manager and registry seams into a live MCP source.

    ``run_servers`` is the second definition mapping this source may answer from:
    the servers one graph run brought with it, which shadow the host's by name
    (see ``raven.agent.subagent.dag_mcp_scope``). Precedence is realized here
    rather than in a merged mapping handed to ``config_getter``, because the three
    seams below have to agree on *which* definition they are describing. A merged
    mapping loses that: the config would be the run's while the state and the
    wrappers still described the host server that happens to share the name, and
    an in-process node would be granted live wrappers onto a different service
    than the one its config names.
    """

    def __init__(
        self,
        config_getter: Callable[[], dict[str, MCPServerConfig]],
        manager_getter: Callable[[], Any | None],
        registry: ToolRegistry,
        disabled_tools_getter: Callable[[], frozenset[str]],
        executor_provider: Any | None = None,
        run_servers: Callable[[], Mapping[str, MCPServerConfig]] | None = None,
        scope_of: Callable[[str], str | None] | None = None,
    ) -> None:
        self._config_getter = config_getter
        self._manager_getter = manager_getter
        self._registry = registry
        self._disabled_tools_getter = disabled_tools_getter
        self._executor_provider = executor_provider
        self._run_servers = run_servers
        # The credential scope of a server the host's own manager dialled, by
        # name. The host loop leaves it unset (every server is the host's); the
        # playbook pre-flight dials carried servers through the same manager and
        # answers their playbook's scope, so the grant hands the endpoint the
        # scope the pre-flight already dialled under, not the host's.
        self._scope_of = scope_of

    def _selected(self, name: str) -> tuple[MCPServerConfig | None, bool]:
        """The definition answering to ``name``, and whether host live state describes it.

        Run-scoped definitions are never dialled by this process: the host's
        manager was configured from ``tools.mcpServers`` and nothing adds to it
        for a run, which is deliberate -- a bridged sub-agent's upstream is dialled
        per (dispatch, server) by ``raven.mcp.endpoint``. So a shadowing definition
        has no connection state and no tool wrappers of its own, and the host's
        cannot be borrowed for it.

        Equality is the one case where they can: a run that re-declares a server
        the host already has, field for field, has named the same service. The
        provenance marker is not part of that comparison -- it says who
        configured the server, not which service it is. That is what keeps a
        portable playbook -- one that ships a definition so it runs anywhere --
        from costing an in-process node the wrappers it would have had on a host
        that also has it.

        Except for an OAuth server under a run credential scope: its credential
        lives outside the definition, in the token file under the playbook's
        scope, so an equal definition still names a possibly different account
        and the host's connection cannot stand in for it.
        """
        host = self._config_getter().get(name)
        run = self._run_servers().get(name) if self._run_servers is not None else None
        if run is None:
            return host, True
        if host is None or not _names_the_same_service(run, host):
            return run, False
        from raven.agent.subagent.dag_mcp_scope import run_mcp_credential_scope

        return run, not (run.auth == "oauth" and run_mcp_credential_scope() is not None)

    def server(self, name: str) -> McpServerView | None:
        config, host_state_applies = self._selected(name)
        if config is None:
            return None
        if not host_state_applies:
            from raven.agent.subagent.dag_mcp_scope import run_mcp_credential_scope

            return McpServerView(name=name, config=config, state=None, scope=run_mcp_credential_scope())
        manager = self._manager_getter()
        states = {row["name"]: row.get("state") for row in manager.status()} if manager is not None else {}
        scope = self._scope_of(name) if self._scope_of is not None else None
        return McpServerView(name=name, config=config, state=states.get(name), scope=scope)

    def tools(self, name: str) -> tuple["GrantedTool", ...]:
        if not self._selected(name)[1]:
            return ()
        granted: list[GrantedTool] = []
        for registered in self._registry.names_from(name):
            wrapper = self._registry.get(registered)
            ref = self._registry.origin_of(registered)
            if isinstance(wrapper, MCPToolWrapper) and ref is not None:
                granted.append(GrantedTool(wrapper=wrapper, ref=ref))
        return tuple(granted)

    def disabled_tools(self) -> frozenset[str]:
        return self._disabled_tools_getter()

    async def refresh_live_config(self, *, force: bool = False) -> Any:
        """Refresh the underlying host registry's live config off the event loop."""
        return await self._registry.refresh_live_config(force=force)

    def executor_provider(self) -> Any | None:
        return self._executor_provider


@dataclass(frozen=True)
class McpGrantTarget:
    """All receiver-specific policy needed to decide a grant."""

    kind: GrantKind
    require_connected: bool
    allow_secrets: bool = False
    stdio_path: str | None = None
    disabled_tools: Literal["live", "copy", "bridge", "ignore"] = "ignore"
    """Who applies the host's tool off-switch for this receiver.

    ``live`` -- nobody has to: the receiver shares the host's registry, which
    already withholds a disabled tool per request. ``copy`` -- the set is
    written into the child's own config, which is the only handle a separate
    raven process offers. ``bridge`` -- the relay enforces it on the wire, the
    one place a transparently bridged child can be held to it. ``ignore`` --
    nothing enforces it, which is only ever right for a receiver that gets no
    MCP at all."""
    exports_definition: bool = False
    """Whether this receiver reads the server definition itself.

    True only for the vendored CLI child, whose config file carries ``env`` and
    ``headers`` (host-sourced env after expansion, carried definitions verbatim).
    The two credential gates below hang off this rather
    than off ``kind``, because what they are about is a definition crossing a
    process boundary -- and on a bridged path nothing crosses: the sub-agent is
    handed one stdio stanza naming a socket, with an empty ``env``."""


@dataclass(frozen=True)
class GrantedTool:
    """One live host MCP wrapper and its recorded origin."""

    wrapper: MCPToolWrapper = field(repr=False)
    ref: MCPToolRef


@dataclass(frozen=True)
class GrantedServer:
    """One server that passed every policy check for this receiver."""

    name: str
    transport: Transport
    config: MCPServerConfig = field(repr=False)
    tools: tuple[GrantedTool, ...] = ()
    command: str | None = None
    socket_path: str | None = field(default=None, repr=False)
    """The endpoint a bridged sub-agent connects to, filled in by
    :meth:`McpGrant.with_endpoints` once the host has opened it."""
    scope: str | None = None
    """The credential scope the host dials this server's upstream under -- the
    owning playbook's for a carried server, None for one of the host's own."""


@dataclass(frozen=True)
class MissingServer:
    """A declared server that cannot be delivered in the current state."""

    name: str
    reason: MissingReason
    scope: str | None = None
    """Set for a run-scoped server, so the note can say which playbook's tab
    holds the authorization the host cannot perform on its own."""


@dataclass(frozen=True)
class WithheldServer:
    """A valid server definition held back by receiver policy."""

    name: str
    reason: WithheldReason
    transport: Transport | None = None


@dataclass(frozen=True)
class McpGrant:
    """The final server grant for one sub-agent dispatch."""

    granted: tuple[GrantedServer, ...] = ()
    missing: tuple[MissingServer, ...] = ()
    withheld: tuple[WithheldServer, ...] = ()
    disabled_tools: tuple[str, ...] = ()
    """The host's off-switch, for the receiver whose policy says it has to carry
    it (:attr:`McpGrantTarget.disabled_tools`). One field rather than one per
    mode: it is one fact -- which tools the host withheld -- and the mode
    decides who applies it, not what it says."""

    def for_registry(self) -> tuple[tuple[MCPToolWrapper, MCPToolRef], ...]:
        """Live wrappers to register in an in-process Raven tool registry."""
        return tuple((tool.wrapper, tool.ref) for server in self.granted for tool in server.tools)

    def for_child_config(self, child_disabled_tools: Sequence[str] = ()) -> dict[str, Any]:
        """A Raven ``tools`` stanza for a vendored CLI launcher.

        Host-sourced env expands here, before the child's own launch environment
        is built (which need not carry this process's variables), while carried
        definitions keep their literal placeholders. The exported stanza marks
        ``envExpanded`` so a Raven-shaped child keeps the exported values as they
        are and does not expand them again.
        """
        servers: dict[str, Any] = {}
        for server in self.granted:
            payload = server.config.model_dump(by_alias=True, exclude={"enabled", "auth", "oauth"})
            payload["env"] = server_env(server.config)
            payload["envExpanded"] = True
            servers[server.name] = payload
        disabled = sorted(set(self.disabled_tools) | set(child_disabled_tools))
        return {"mcpServers": servers, "disabledTools": disabled}

    def with_endpoints(self, paths: Mapping[str, str]) -> "McpGrant":
        """A copy whose granted servers carry the endpoints the host opened."""
        return replace(
            self,
            granted=tuple(
                replace(server, socket_path=paths[server.name]) if server.name in paths else server
                for server in self.granted
            ),
        )

    def for_acp(self, bridge_argv: Sequence[str]) -> list[dict[str, Any]]:
        """ACP SDK wire objects for ``session/new``, ``session/load`` and ``session/resume``.

        Every server projects to the same shape whatever its upstream transport
        is: one stdio stanza pointing at a host endpoint. ``env`` is empty by
        construction -- the definition and its secrets stay on the host, and the
        endpoint uses Unix permissions or a per-endpoint loopback token.
        """
        out: list[dict[str, Any]] = []
        for server in self.granted:
            if server.socket_path is None:
                raise ValueError(f"MCP server {server.name!r} has no endpoint; call with_endpoints first")
            out.append(
                {
                    "name": server.name,
                    "command": bridge_argv[0],
                    "args": [*bridge_argv[1:], server.socket_path],
                    "env": [],
                }
            )
        return out

    def note_text(self) -> str:
        """Human-readable, secret-free explanation of every degraded server."""
        notes = [_missing_note(item) for item in self.missing]
        notes.extend(_withheld_note(item) for item in self.withheld)
        return "; ".join(notes)


class McpDispatchError(RuntimeError):
    """A failed dispatch plus the secret-free MCP degradation that accompanied it."""


@contextmanager
def annotate_mcp_failure(grant: McpGrant) -> Iterator[None]:
    """Keep degradation details on a failed dispatch without mutating its exception."""
    try:
        yield
    except Exception as exc:
        if note := grant.note_text():
            from raven.contracts.subagent_backend import SubagentActionAbortedError

            if isinstance(exc, SubagentActionAbortedError):
                raise
            raise McpDispatchError(f"{exc}\n\n[raven] {note}.") from exc
        raise


def raven_loop_target() -> McpGrantTarget:
    """Policy for sharing the host's already-connected wrappers."""
    return McpGrantTarget(kind="raven-loop", require_connected=True, disabled_tools="live")


def raven_cli_target(*, allow_secrets: bool) -> McpGrantTarget:
    """Policy for a vendored Raven CLI child config."""
    return McpGrantTarget(
        kind="raven-cli",
        require_connected=False,
        allow_secrets=allow_secrets,
        disabled_tools="copy",
        exports_definition=True,
    )


def acp_target(*, allow_secrets: bool, stdio_path: str | None) -> McpGrantTarget:
    """Policy for an ACP sub-agent, which is handed bridge endpoints only.

    No transport gate: every upstream reaches the adapter as one stdio stanza,
    so what the adapter advertised about http or sse no longer decides anything.

    ``disabled_tools="bridge"``, not ``"ignore"``: the child speaks MCP straight
    to the real server, so nothing between them withholds a tool on its own --
    it would list and call one the host had switched off. The set therefore
    travels with the grant and the endpoint enforces it on the wire, which is
    what keeps the registry's promise that a withheld tool is unreachable
    everywhere.
    """
    return McpGrantTarget(
        kind="acp",
        require_connected=False,
        allow_secrets=allow_secrets,
        stdio_path=stdio_path,
        disabled_tools="bridge",
    )


def resolve_grant(names: Sequence[str] | None, source: McpSource | None, target: McpGrantTarget) -> McpGrant:
    """Resolve server names once, applying all receiver policy before projection."""
    requested = tuple(dict.fromkeys(names or ()))
    if not requested:
        return McpGrant(disabled_tools=_disabled_tools(source, target))
    if source is None:
        return McpGrant(missing=tuple(MissingServer(name, "not_connected") for name in requested))

    granted: list[GrantedServer] = []
    missing: list[MissingServer] = []
    withheld: list[WithheldServer] = []
    for name in requested:
        view = source.server(name)
        if view is None:
            missing.append(MissingServer(name, "not_configured"))
            continue
        cfg = view.config
        if not cfg.enabled:
            missing.append(MissingServer(name, "disabled"))
            continue
        transport = _transport(cfg)
        if transport is None:
            missing.append(MissingServer(name, "invalid_transport"))
            continue
        if view.scope is not None:
            from raven.agent.subagent.dag_mcp_scope import run_mcp_credential_gaps

            # Withheld rather than dialled headerless: the note names where the
            # credential is set, which the reader can act on, where a 401 on the
            # first tool call reads as a broken server.
            if name in run_mcp_credential_gaps():
                missing.append(MissingServer(name, "credential_missing", scope=view.scope))
                continue
        if target.require_connected:
            if view.state == "auth_required":
                missing.append(MissingServer(name, "auth_required"))
                continue
            if view.state != "connected":
                missing.append(MissingServer(name, "not_connected"))
                continue
            tools = source.tools(name)
            if not tools:
                missing.append(MissingServer(name, "no_tools"))
                continue
            granted.append(GrantedServer(name, transport, cfg, tools=tools))
            continue
        if target.exports_definition:
            if cfg.auth == "oauth":
                withheld.append(WithheldServer(name, "oauth_interaction", transport))
                continue
            if (cfg.auth == "apikey" or cfg.env or cfg.headers) and not target.allow_secrets:
                withheld.append(WithheldServer(name, "secret_export_denied", transport))
                continue
        elif cfg.auth == "oauth":
            # A bridged receiver never sees the credential, so the ``auth`` label
            # decides nothing on its own -- but an endpoint whose upstream is
            # still unauthorized hands the sub-agent a server that 401s on its
            # first call, which reads as a broken tool rather than a missing one.
            #
            # A run-scoped server has no host connection to read (``view.state``
            # is None by construction), so the credential file under its
            # playbook's scope is the only fact there is: tokens present means
            # the endpoint will dial with them.
            if view.scope is not None:
                from raven.mcp.oauth import has_stored_tokens

                if not has_stored_tokens(name, scope=view.scope):
                    missing.append(MissingServer(name, "auth_required", scope=view.scope))
                    continue
            elif view.state != "connected":
                missing.append(MissingServer(name, "auth_required"))
                continue
        command = None
        if target.kind == "acp":
            # What has to be findable is raven, not the server: the adapter is
            # handed a bridge command, and the server's own command is spawned
            # on this side.
            argv = bridge_command(path=target.stdio_path)
            if argv is None:
                missing.append(MissingServer(name, "command_not_found"))
                continue
            command = argv[0]
        granted.append(GrantedServer(name, transport, cfg, command=command, scope=view.scope))

    return McpGrant(tuple(granted), tuple(missing), tuple(withheld), _disabled_tools(source, target))


def _disabled_tools(source: McpSource | None, target: McpGrantTarget) -> tuple[str, ...]:
    """The host off-switch this grant has to carry, or empty when it need not.

    Read once here rather than at each projection so the snapshot a dispatch
    acts on is the one taken when it was resolved.
    """
    if source is None or target.disabled_tools not in {"copy", "bridge"}:
        return ()
    return tuple(sorted(source.disabled_tools()))


def _transport(cfg: MCPServerConfig) -> Transport | None:
    transport = resolve_transport(cfg)
    if transport == "stdio" and cfg.command:
        return "stdio"
    if transport == "sse" and cfg.url:
        return "sse"
    if transport == "streamableHttp" and cfg.url:
        return "http"
    return None


def _missing_note(item: MissingServer) -> str:
    reasons = {
        "not_configured": "is not configured",
        "disabled": "is disabled",
        "invalid_transport": "has no valid transport",
        "not_connected": "is not connected on the host",
        "auth_required": "is waiting for host authorization",
        "credential_missing": "is filled from a secret param that is not set on this machine",
        "no_tools": "has no tools to share with an in-process agent",
        "command_not_found": "needs raven on the ACP adapter PATH to reach the host bridge",
    }
    note = f"MCP server {item.name!r} was not delivered because it {reasons[item.reason]}"
    if item.reason == "credential_missing" and item.scope is not None:
        playbook = item.scope.removeprefix("playbooks/")
        return (
            note + f"; set it on the Credentials tab of playbook {playbook!r} (or with `raven playbook secret set "
            f"{playbook} <param>`), then continue this node -- nothing needs to be typed into this conversation"
        )
    if item.reason == "auth_required" and item.scope is not None:
        # Carried by a playbook: the host never authorizes it on its own, so the
        # reader is told where the one-time authorization lives and that a
        # continue after it is enough -- the credential is read at dispatch.
        playbook = item.scope.removeprefix("playbooks/")
        note += (
            f"; this server is carried by playbook {playbook!r} -- authorize it on that playbook's Credentials tab "
            f"(or `raven playbook auth {playbook} {item.name}`), then continue this node"
        )
    return note


def _withheld_note(item: WithheldServer) -> str:
    reasons = {
        "oauth_interaction": "OAuth needs user interaction that a background sub-agent cannot perform",
        "secret_export_denied": "exporting its environment values or headers requires allowMcpSecrets=true on this sub-agent",
    }
    return f"MCP server {item.name!r} was withheld because {reasons[item.reason]}"


__all__ = [
    "LiveMcpSource",
    "McpDispatchError",
    "McpGrant",
    "McpGrantTarget",
    "McpServerView",
    "McpSource",
    "annotate_mcp_failure",
    "acp_target",
    "raven_cli_target",
    "raven_loop_target",
    "resolve_grant",
]
