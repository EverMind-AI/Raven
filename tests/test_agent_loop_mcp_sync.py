"""The seam between a real ``AgentLoop`` and the MCP connection manager.

These use a real loop instance, not a fake one. The whole ``plug.*`` surface
calls ``loop.apply_mcp_config`` / ``loop.mcp_manager`` / ``loop.mcp_executor_provider``, and a
test that stands those up itself proves nothing about whether the loop has them
-- which is exactly how an earlier revision shipped an RPC surface where every
one of those calls was an AttributeError.
"""

from __future__ import annotations

import asyncio
import json
import tempfile
from pathlib import Path
from typing import Any
from unittest.mock import patch

import httpx
import pytest

from raven.agent.loop.checkpoint import StagingTimeoutError
from raven.agent.loop.main import AgentLoop
from raven.agent.loop.recovery import RecoveryLimits
from raven.config.schema import MCPServerConfig
from raven.contracts.llm_provider import ChatDelta, ProviderHTTPError
from raven.contracts.tool import Tool
from raven.mcp.naming import MCPToolRef
from raven.providers import relay_wire
from raven.providers.base import LLMProvider
from raven.providers.call_timeout import CallTimeoutError
from raven.providers.first_byte import FirstByteTimeoutError, StreamIdleTimeoutError
from raven.providers.relay import RelayFaultError
from raven.providers.relay_wire import RelayedProviderError
from raven.spine.message import ChatType, Source
from raven.spine.turn import AnswerlessTurnError, Origin, TurnRequest
from tests._notice_log import NoticeLog
from tests._wiring import wire

_PATCH = "raven.mcp.manager.connect_mcp_server"


class _Caps:
    """Minimal stand-in for the SDK's ``ServerCapabilities``.

    A field left None means "this server does not offer that primitive", which
    is what ``servers_offering`` reads. Defaults to tools-only, matching the
    majority of real servers.
    """

    def __init__(self, *, resources=None, prompts=None, tools=object()) -> None:
        self.resources = resources
        self.prompts = prompts
        self.tools = tools


def _connected(names, *, session=None, capabilities=None):
    """The shape ``connect_mcp_server`` returns, for a patched stub to hand back."""
    from raven.mcp.client import Connected

    return Connected(
        names=list(names),
        session=session if session is not None else object(),
        capabilities=capabilities if capabilities is not None else _Caps(),
    )


class _StubProvider(LLMProvider):
    def __init__(self) -> None:
        super().__init__(api_key="test")

    async def chat(self, messages, **kwargs):  # pragma: no cover - no turn is run here
        raise AssertionError("no completion in these tests")

    def get_default_model(self) -> str:
        return "stub"


class _FakeTool(Tool):
    def __init__(self, name: str) -> None:
        self._name = name

    @property
    def name(self) -> str:
        return self._name

    @property
    def description(self) -> str:
        return "fake"

    @property
    def parameters(self) -> dict[str, Any]:
        return {"type": "object", "properties": {}}

    async def execute(self, **kwargs: Any) -> str:
        return "ok"


def _fake_connect(tool_names: list[str]):
    async def fake(name, cfg, registry, stack, executor=None, http_auth=None):
        out = []
        for t in tool_names:
            full = f"mcp_{name}_{t}"
            # Registered the way a real connect does -- with its origin. The
            # registry's origin index is what the manager reads its own teardown
            # list back out of, so a stub without one is invisible to it.
            registry.register(_FakeTool(full), origin=MCPToolRef(name=full, server=name, tool=t))
            out.append(full)
        return _connected(out)

    return fake


@pytest.fixture
def workspace():
    with tempfile.TemporaryDirectory() as td:
        yield Path(td)


def _loop(workspace: Path, servers: dict | None = None, provider: LLMProvider | None = None, **kw) -> AgentLoop:
    return AgentLoop(
        provider=provider or _StubProvider(),
        workspace=workspace,
        model="stub",
        mcp_servers=servers or {},
        **wire(max_iterations=1, **kw),
    )


def test_the_loop_exposes_exactly_what_the_plug_handlers_call(workspace) -> None:
    """`plug.*` reaches for these three by name; nothing else asserts they exist."""
    loop = _loop(workspace)

    assert callable(loop.apply_mcp_config)
    assert callable(loop.mcp_executor_provider)
    manager = loop.mcp_manager
    for method in ("status", "connect", "disconnect", "apply_config", "config_changed", "aclose", "tool_map"):
        assert callable(getattr(manager, method)), method
    # plug.auth passes the executor provider straight through to connect().
    assert loop.mcp_manager is manager, "the manager must be stable across calls"


async def test_apply_mcp_config_attaches_a_server_while_the_loop_runs(workspace) -> None:
    loop = _loop(workspace)

    with patch(_PATCH, new=_fake_connect(["search"])):
        result = await loop.apply_mcp_config({"svc": MCPServerConfig(url="https://svc.test/mcp")})

    assert result.tools_changed is True
    assert loop.tools.has("mcp_svc_search")
    (snap,) = loop.mcp_manager.status()
    assert snap["state"] == "connected"


async def test_apply_mcp_config_detaches_a_server_the_config_dropped(workspace) -> None:
    loop = _loop(workspace)

    with patch(_PATCH, new=_fake_connect(["search"])):
        await loop.apply_mcp_config({"svc": MCPServerConfig(url="https://svc.test/mcp")})
        await loop.apply_mcp_config({})

    assert not loop.tools.has("mcp_svc_search")
    assert loop.mcp_manager.status() == []


async def test_an_unloaded_tool_leaves_the_schema_and_answers_both_readings(workspace) -> None:
    """What a turn in flight gets when its server is unloaded under it.

    That turn's prompt was assembled while the tool existed -- the model was
    told it exists -- so the answer must not read as "you got the name wrong".
    An earlier revision kept a tombstone naming the server to say so; the same
    thing is now said by naming both readings in the miss itself, which costs
    twelve tokens and no state.
    """
    loop = _loop(workspace)

    with patch(_PATCH, new=_fake_connect(["search"])):
        await loop.apply_mcp_config({"svc": MCPServerConfig(url="https://svc.test/mcp")})
        await loop.apply_mcp_config({})

    # Gone from the schema, so the next turn never offers it.
    assert "mcp_svc_search" not in [d["function"]["name"] for d in loop.tools.get_definitions()]
    out = await loop.tools.execute("mcp_svc_search", {})
    assert "may have been unloaded" in out
    # And no catalog dump: the other tools are not named back at the model.
    assert "read_file" not in out


async def test_the_server_coming_back_makes_its_tools_callable_again(workspace) -> None:
    loop = _loop(workspace)
    cfg = {"svc": MCPServerConfig(url="https://svc.test/mcp")}

    with patch(_PATCH, new=_fake_connect(["search"])):
        await loop.apply_mcp_config(cfg)
        await loop.apply_mcp_config({})
        assert not loop.tools.has("mcp_svc_search")
        await loop.apply_mcp_config(cfg)

    assert loop.tools.has("mcp_svc_search")


async def test_a_probe_against_unchanged_config_reports_no_work(workspace) -> None:
    loop = _loop(workspace)
    servers = {"svc": MCPServerConfig(url="https://svc.test/mcp")}

    with patch(_PATCH, new=_fake_connect(["search"])):
        await loop.apply_mcp_config(servers)

    assert loop.mcp_config_changed(servers) is False
    assert loop.mcp_config_changed({}) is True


async def test_apply_marks_mcp_as_up_so_the_lazy_connect_does_not_re_walk_it(workspace) -> None:
    """``_connect_mcp`` short-circuits on ``_mcp_connected``.

    Left unset by ``apply_mcp_config``, a server this apply already attached
    would be walked a second time by the one-shot lazy connect on the next turn.
    """
    loop = _loop(workspace)

    with patch(_PATCH, new=_fake_connect(["search"])):
        await loop.apply_mcp_config({"svc": MCPServerConfig(url="https://svc.test/mcp")})

    assert loop._mcp_connected is True


async def test_a_disabled_server_is_not_connected(workspace) -> None:
    """`enabled` has to be honoured by the path the loop actually runs.

    Writing the flag and never reading it means the market's toggle looks like it
    worked and changes nothing, now or after a restart.
    """
    cfg = MCPServerConfig(url="https://svc.test/mcp", enabled=False)
    loop = _loop(workspace, {"svc": cfg})

    with patch(_PATCH, new=_fake_connect(["search"])):
        await loop._connect_mcp()

    assert not loop.tools.has("mcp_svc_search")
    assert loop.mcp_manager.status() == []


async def test_disabling_a_connected_server_disconnects_it(workspace) -> None:
    loop = _loop(workspace)

    with patch(_PATCH, new=_fake_connect(["search"])):
        await loop.apply_mcp_config({"svc": MCPServerConfig(url="https://svc.test/mcp")})
        assert loop.tools.has("mcp_svc_search")
        await loop.apply_mcp_config({"svc": MCPServerConfig(url="https://svc.test/mcp", enabled=False)})

    assert not loop.tools.has("mcp_svc_search")
    (snap,) = loop.mcp_manager.status()
    assert snap["state"] == "disconnected"
    assert snap["enabled"] is False


async def test_lazy_connect_still_runs_once(workspace) -> None:
    calls: list[str] = []

    def _counting(tool_names):
        inner = _fake_connect(tool_names)

        async def fake(name, *a, **k):
            calls.append(name)
            return await inner(name, *a, **k)

        return fake

    loop = _loop(workspace, {"svc": MCPServerConfig(url="https://svc.test/mcp")})
    with patch(_PATCH, new=_counting(["search"])):
        await loop._connect_mcp()
        await loop._connect_mcp()

    assert calls == ["svc"]
    assert loop.tools.has("mcp_svc_search")


async def test_a_blacklisted_mcp_tool_is_withheld_however_late_it_arrives(workspace) -> None:
    """An MCP server can register a name the operator switched off, and it may do
    so on any connect rather than only the first.

    Nothing has to be re-applied for that now: withholding is decided when the
    tool array is assembled, so a name arriving later is covered by the same read
    as a name that was there all along. What this pins is the outcome -- the tool
    is not offered -- and the two facts that follow from getting there by
    withholding rather than by unregistering.
    """
    loop = _loop(workspace, disabled_tools=["mcp_svc_search"])

    with patch(_PATCH, new=_fake_connect(["search", "fetch"])):
        await loop.apply_mcp_config({"svc": MCPServerConfig(url="https://svc.test/mcp")})

    offered = {d["function"]["name"] for d in loop.tools.get_definitions()}
    assert "mcp_svc_search" not in offered
    assert "mcp_svc_fetch" in offered

    # Both are registered, so the server's record and the registry agree again.
    # It used to hold 1 of the 2 it had connected, because the blacklist had
    # unregistered the other behind its back -- and a record that disagrees with
    # the registry is what made a later disconnect have to be careful about
    # unregistering a name it never owned.
    (snap,) = loop.mcp_manager.status()
    assert snap["tool_count"] == 2
    assert loop.tools.has("mcp_svc_search")


async def test_close_mcp_detaches_everything(workspace) -> None:
    loop = _loop(workspace)

    with patch(_PATCH, new=_fake_connect(["search"])):
        await loop.apply_mcp_config({"svc": MCPServerConfig(url="https://svc.test/mcp")})
    await loop.close_mcp()

    assert not loop.tools.has("mcp_svc_search")


async def test_the_loop_hands_the_manager_its_executor_provider(workspace) -> None:
    """A stdio server inside a sandbox needs the executor; dropping the provider
    would connect it outside the sandbox instead, silently."""
    loop = _loop(workspace)
    asked: list[bool] = []
    real = loop.mcp_executor_provider

    async def _recording():
        asked.append(True)
        return await real()

    loop.mcp_executor_provider = _recording

    with patch(_PATCH, new=_fake_connect(["search"])):
        await loop.apply_mcp_config({"svc": MCPServerConfig(url="https://svc.test/mcp")})

    assert asked == [True]


async def test_state_changes_reach_the_event_sink(workspace) -> None:
    """The client listens for `mcp.status`; nothing used to send it.

    Without this an OAuth connect cannot be completed from a browser at all: the
    authorization URL only reaches the gateway host's own `webbrowser.open`, and
    the page has no way to learn the connect finished.
    """
    loop = _loop(workspace)
    seen: list[tuple] = []

    async def _sink(method, params):
        seen.append((method, params))

    loop.set_mcp_event_sink(_sink)

    with patch(_PATCH, new=_fake_connect(["search"])):
        await loop.apply_mcp_config({"svc": MCPServerConfig(url="https://svc.test/mcp")})
    await asyncio.sleep(0)  # the bridge is fire-and-forget

    methods = [m for m, _ in seen]
    assert methods.count("mcp.status") >= 2, methods  # connecting, then connected
    states = [p["state"] for m, p in seen if m == "mcp.status"]
    assert states[0] == "connecting" and states[-1] == "connected", states
    assert seen[-1][1]["name"] == "svc"
    assert seen[-1][1]["tool_count"] == 1


async def test_the_oauth_flow_reaches_the_same_sink(workspace) -> None:
    """`oauth.pending` carries the URL the user has to visit, so it has to leave
    the process the same way a status change does."""
    loop = _loop(workspace)
    seen: list[tuple] = []

    async def _sink(method, params):
        seen.append((method, params))

    loop.set_mcp_event_sink(_sink)
    manager = loop.mcp_manager
    assert manager.on_oauth_event is not None
    manager.on_oauth_event("oauth.pending", {"server": "svc", "url": "https://idp.example/authorize?x=1"})
    await asyncio.sleep(0)

    assert seen == [("oauth.pending", {"server": "svc", "url": "https://idp.example/authorize?x=1"})]


async def test_a_turn_does_not_wait_for_a_server_that_is_waiting_on_a_person(workspace) -> None:
    """A turn hands the connect off instead of bounding it.

    A server parked at the browser-authorization step blocks on a human for up to
    the OAuth flow's timeout, and that once held a user's message for 10m35s. The
    turn used to survive it with a 90s bound; now it does not join the handshake
    at all, and the connect must still not be cancelled to get there.
    """
    released = asyncio.Event()

    async def parked(name, cfg, registry, stack, executor=None, http_auth=None):
        await released.wait()
        registry.register(
            _FakeTool(f"mcp_{name}_late"), origin=MCPToolRef(name=f"mcp_{name}_late", server=name, tool="late")
        )
        return _connected([f"mcp_{name}_late"])

    loop = _loop(workspace, {"parks": MCPServerConfig(url="https://parks.test/mcp")})

    with patch(_PATCH, new=parked):
        loop.prewarm_mcp()
        # The turn is free to go, and the connect was not cancelled to get there.
        assert not loop.tools.has("mcp_parks_late")
        assert loop._mcp_connecting is True

        released.set()
        # The task, not the registry: the handshake registers the tool before
        # the manager takes its lock to commit, and the loop flips
        # ``_mcp_connected`` only once the whole apply has returned. A poll on
        # ``tools.has`` can wake between those two points and read the flag as
        # still unset, which is how this test flaked on a loaded runner.
        await asyncio.wait_for(loop._mcp_prewarm_task, timeout=5)

    # It finished on its own afterwards, so its tools are there for the next turn.
    assert loop.tools.has("mcp_parks_late")
    assert loop._mcp_connected is True


async def test_the_awaited_caller_still_waits_for_the_whole_sync(workspace) -> None:
    """`run()` has nothing else to do and keeps the old behaviour, which is also
    what keeps a SandboxInitError reaching its handler there."""
    loop = _loop(workspace, {"svc": MCPServerConfig(url="https://svc.test/mcp")})

    with patch(_PATCH, new=_fake_connect(["search"])):
        await loop._connect_mcp()

    assert loop.tools.has("mcp_svc_search")
    assert loop._mcp_connected is True
    assert loop._mcp_connecting is False


# ── An unauthorized plugin says so in the turn's context ───────────


async def test_an_auth_required_server_surfaces_in_the_tool_notices(workspace) -> None:
    """A server whose tools are absent because it awaits authorization must be
    named in the runtime context, or the model reads the gap as a missing
    capability and tells the user it cannot be done."""
    from raven.mcp.oauth import OAuthWaitTimeoutError

    async def refused(name, cfg, registry, stack, executor=None, http_auth=None):
        raise OAuthWaitTimeoutError("nobody clicked")

    loop = _loop(workspace, {"asana": MCPServerConfig(url="https://asana.test/mcp", auth="oauth")})
    with patch(_PATCH, new=refused):
        await loop._connect_mcp()

    assert loop.mcp_manager.status()[0]["state"] == "auth_required"
    notes = loop._mcp_tool_notices()
    assert len(notes) == 1
    assert "asana" in notes[0]
    assert "plugin panel" in notes[0]


async def test_healthy_and_absent_managers_produce_no_notices(workspace) -> None:
    loop = _loop(workspace, {"svc": MCPServerConfig(url="https://svc.test/mcp")})
    assert loop._mcp_tool_notices() == []

    with patch(_PATCH, new=_fake_connect(["search"])):
        await loop._connect_mcp()
    assert loop._mcp_tool_notices() == []


async def test_a_folded_catalog_names_its_connected_servers(workspace) -> None:
    """A connected server is silent until the fold hides it.

    With the catalog folded the model has no inventory anywhere else -- nothing
    in the prompt names an installed server -- so one that does not think to
    search reports a capability it holds as missing."""
    from raven.config.schema import ToolSearchConfig

    loop = _loop(
        workspace,
        {"svc": MCPServerConfig(url="https://svc.test/mcp")},
        tool_search_config=ToolSearchConfig(enabled=True, compaction_threshold=0),
    )
    with patch(_PATCH, new=_fake_connect(["search", "create"])):
        await loop._connect_mcp()

    notes = loop._mcp_tool_notices()
    assert len(notes) == 1, notes
    assert "svc" in notes[0] and "2 tool(s)" in notes[0]
    # No route named on purpose: this block is rendered once per turn, and what
    # the request finally carries is decided per model call, after a hook may
    # have narrowed the array. An inventory survives that; a promise does not.
    assert "tool_search" not in notes[0] and "tool_call" not in notes[0]

    # The gate is the fold, not the connection: below the threshold those tools
    # are in the array and the sentence would be false.
    unfolded = _loop(
        workspace,
        {"svc": MCPServerConfig(url="https://svc.test/mcp")},
        tool_search_config=ToolSearchConfig(enabled=True, compaction_threshold=500),
    )
    with patch(_PATCH, new=_fake_connect(["search", "create"])):
        await unfolded._connect_mcp()
    assert unfolded._mcp_tool_notices() == []


async def test_the_count_is_what_the_array_carries_not_what_the_server_registered(workspace) -> None:
    """A switched-off tool is on no surface at all, so counting it advertises a
    capability the model cannot reach however the request is finally assembled."""
    from raven.config.schema import ToolSearchConfig

    one_off = _loop(
        workspace,
        {"svc": MCPServerConfig(url="https://svc.test/mcp")},
        tool_search_config=ToolSearchConfig(enabled=True, compaction_threshold=0),
        disabled_tools=["mcp_svc_create"],
    )
    with patch(_PATCH, new=_fake_connect(["search", "create"])):
        await one_off._connect_mcp()
    notes = one_off._mcp_tool_notices()
    assert len(notes) == 1 and "1 tool(s)" in notes[0], notes

    all_off = _loop(
        workspace,
        {"svc": MCPServerConfig(url="https://svc.test/mcp")},
        tool_search_config=ToolSearchConfig(enabled=True, compaction_threshold=0),
        disabled_tools=["mcp_svc_search", "mcp_svc_create"],
    )
    with patch(_PATCH, new=_fake_connect(["search", "create"])):
        await all_off._connect_mcp()
    assert all_off._mcp_tool_notices() == [], "a server offering nothing gets no line"


class _StatusManager:
    """The manager surface ``_mcp_tool_notices`` reads, with the state handed to it."""

    def __init__(self, *snaps: dict) -> None:
        self._snaps = list(snaps)

    def status(self) -> list[dict]:
        return self._snaps

    def servers_offering(self, primitive: str) -> list[str]:
        return []


def _snap(name: str, state: str, *, enabled: bool = True) -> dict:
    return {
        "name": name,
        "state": state,
        "connected": state == "connected",
        "enabled": enabled,
        "tool_count": 0,
    }


async def test_a_server_connected_mid_session_joins_at_the_next_refresh(workspace) -> None:
    loop = _loop(workspace)
    with loop.tools.session_scope_for("s1"):
        loop.tools.get_definitions()
        loop.tools.register(
            _FakeTool("mcp_svc_search"), origin=MCPToolRef(name="mcp_svc_search", server="svc", tool="search")
        )
        loop._mcp_manager = _StatusManager(_snap("svc", "connected"))
        notes = loop._mcp_tool_notices()

    assert len(notes) == 1, notes
    assert "1 tool(s)" in notes[0]
    assert "next compaction or new conversation" in notes[0]


async def test_a_server_still_connecting_joins_at_the_next_refresh(workspace) -> None:
    loop = _loop(workspace)
    with loop.tools.session_scope_for("s1"):
        loop.tools.get_definitions()
        loop._mcp_manager = _StatusManager(_snap("svc", "connecting"))
        notes = loop._mcp_tool_notices()

    assert len(notes) == 1, notes
    assert "next compaction or new conversation" in notes[0]


async def test_a_disconnected_server_keeps_its_tools_in_the_list(workspace) -> None:
    loop = _loop(workspace)
    loop.tools.register(
        _FakeTool("mcp_svc_search"), origin=MCPToolRef(name="mcp_svc_search", server="svc", tool="search")
    )
    with loop.tools.session_scope_for("s1"):
        assert "mcp_svc_search" in {d["function"]["name"] for d in loop.tools.get_definitions()}
        # The manager unregisters its tools on disconnect. The snapshot's
        # origin record is what still knows which server they belonged to.
        loop.tools.unregister("mcp_svc_search")
        loop._mcp_manager = _StatusManager(_snap("svc", "disconnected"))
        notes = loop._mcp_tool_notices()

    assert len(notes) == 1, notes
    assert "remain in this conversation's tool list" in notes[0]


async def test_a_removed_server_still_gets_a_notice(workspace) -> None:
    loop = _loop(workspace)
    loop.tools.register(
        _FakeTool("mcp_svc_search"), origin=MCPToolRef(name="mcp_svc_search", server="svc", tool="search")
    )
    with loop.tools.session_scope_for("s1"):
        assert "mcp_svc_search" in {d["function"]["name"] for d in loop.tools.get_definitions()}
        loop.tools.unregister("mcp_svc_search")
        # A removed server is dropped from the manager entirely: status() has
        # no row to hang the disconnected line on.
        loop._mcp_manager = _StatusManager()
        notes = loop._mcp_tool_notices()

    assert len(notes) == 1, notes
    assert "svc" in notes[0] and "no longer loaded" in notes[0]


async def test_a_reconnected_server_that_gained_tools_says_they_join_at_the_next_refresh(workspace) -> None:
    loop = _loop(workspace)
    loop.tools.register(
        _FakeTool("mcp_svc_search"), origin=MCPToolRef(name="mcp_svc_search", server="svc", tool="search")
    )
    with loop.tools.session_scope_for("s1"):
        assert "mcp_svc_search" in {d["function"]["name"] for d in loop.tools.get_definitions()}
        loop.tools.register(
            _FakeTool("mcp_svc_create"), origin=MCPToolRef(name="mcp_svc_create", server="svc", tool="create")
        )
        loop._mcp_manager = _StatusManager(_snap("svc", "connected"))
        notes = loop._mcp_tool_notices()

    assert len(notes) == 1, notes
    assert "1 new tool(s)" in notes[0] and "next compaction" in notes[0]


async def test_tool_notices_ride_the_runtime_context_block(workspace) -> None:
    from datetime import datetime

    from raven.context_engine.segments import render

    block = render.build_runtime_context(
        lambda: datetime(2026, 8, 17, 12, 0),
        "tui",
        "abc",
        tool_notices=["MCP plugin 'asana' is installed but awaiting authorization."],
    )
    assert block.startswith(render.RUNTIME_CONTEXT_TAG)
    assert "awaiting authorization" in block

    plain = render.build_runtime_context(lambda: datetime(2026, 8, 17, 12, 0), "tui", "abc")
    assert "awaiting authorization" not in plain


async def test_the_assembler_asks_the_loop_for_notices_each_turn(workspace) -> None:
    from raven.context_engine.assembler import ContextAssembler
    from raven.contracts.assembled import TokenBudget
    from raven.contracts.context import AssemblyContext

    notes = ["MCP plugin 'x' is installed but awaiting authorization."]
    asm = ContextAssembler([], get_tool_definitions=lambda: [], get_tool_notices=lambda: notes)
    ctx = AssemblyContext(
        session_key="tui:t",
        current_message="hi",
        media=None,
        channel="tui",
        chat_id="t",
        session_messages=[],
        budget=TokenBudget(
            context_length=8192,
            reserved_output=1024,
            reserved_tools=0,
            reserved_system=0,
            available_history=4096,
        ),
    )
    user = asm._build_user(ctx)
    assert "awaiting authorization" in user["content"]

    notes.clear()
    assert "awaiting authorization" not in asm._build_user(ctx)["content"]


async def test_prewarm_brings_mcp_up_with_no_turn_involved(workspace) -> None:
    loop = _loop(workspace, {"svc": MCPServerConfig(url="https://svc.test/mcp")})

    with patch(_PATCH, new=_fake_connect(["search"])):
        loop.prewarm_mcp()
        await loop._mcp_prewarm_task

    assert loop._mcp_connected is True
    assert loop._mcp_connecting is False
    assert loop.tools.has("mcp_svc_search")
    (snap,) = loop.mcp_manager.status()
    assert snap["state"] == "connected"


async def test_prewarm_claims_the_connect_before_it_yields(workspace) -> None:
    """The claim has to be synchronous. A coroutine given to ``create_task`` does
    not run until the loop next yields, and a turn arriving in that gap would read
    ``_mcp_connecting`` as unset and run the whole blocking connect itself.
    """
    loop = _loop(workspace, {"svc": MCPServerConfig(url="https://svc.test/mcp")})

    with patch(_PATCH, new=_fake_connect(["search"])):
        loop.prewarm_mcp()
        # No await between the call above and this line, on purpose.
        assert loop._mcp_connecting is True
        await loop._mcp_prewarm_task


async def test_a_turn_overtaking_the_prewarm_does_not_wait_for_it(workspace) -> None:
    """The point of the whole change: the turn-side bound is never reached
    because the turn no longer joins the handshake at all.
    """
    import asyncio

    gate = asyncio.Event()
    entered = asyncio.Event()

    async def slow(name, cfg, registry, stack, executor=None, http_auth=None):
        entered.set()
        await gate.wait()
        return _connected([])

    loop = _loop(workspace, {"svc": MCPServerConfig(url="https://svc.test/mcp")})
    with patch(_PATCH, new=slow):
        loop.prewarm_mcp()
        # The handshake is genuinely in flight before the turn arrives, which is
        # what a served turn meets: the transport starts listening well after
        # build_rpc_stack returns.
        await asyncio.wait_for(entered.wait(), timeout=2.0)
        # What a turn now does. Would have blocked on the handshake before.
        loop.prewarm_mcp()
        assert loop._mcp_connected is False, "the handshake is still gated, so nothing is up yet"
        gate.set()
        await loop._mcp_prewarm_task

    assert loop._mcp_connected is True


async def test_a_turn_overtaking_the_prewarm_is_told_the_servers_are_connecting(workspace) -> None:
    """Absent tools with no explanation is how the model reports a configured
    plugin as a capability that does not exist.
    """
    import asyncio

    gate = asyncio.Event()
    entered = asyncio.Event()

    async def slow(name, cfg, registry, stack, executor=None, http_auth=None):
        entered.set()
        await gate.wait()
        return _connected([])

    loop = _loop(workspace, {"svc": MCPServerConfig(url="https://svc.test/mcp")})
    with patch(_PATCH, new=slow):
        loop.prewarm_mcp()
        await asyncio.wait_for(entered.wait(), timeout=2.0)
        loop.prewarm_mcp()

        (note,) = loop._mcp_tool_notices()
        assert "svc" in note
        assert "still connecting" in note
        assert "later turn" in note

        gate.set()
        await loop._mcp_prewarm_task

    # Up: the reason to mention it is gone with it.
    assert loop._mcp_tool_notices() == []


async def test_every_notice_names_its_plugin_the_way_the_engine_reads_it(workspace) -> None:
    """The engine sends a plugin's line again only when it changes, keyed by the
    name it reads back out of the line; a line it cannot key is sent every turn."""
    import asyncio

    from raven.config.schema import ToolSearchConfig
    from raven.context_engine.runtime_context import notice_subject
    from raven.mcp.oauth import OAuthWaitTimeoutError

    async def refused(name, cfg, registry, stack, executor=None, http_auth=None):
        raise OAuthWaitTimeoutError("nobody clicked")

    waiting = _loop(workspace, {"asana": MCPServerConfig(url="https://asana.test/mcp", auth="oauth")})
    with patch(_PATCH, new=refused):
        await waiting._connect_mcp()
    assert [notice_subject(n) for n in waiting._mcp_tool_notices()] == ["asana"]

    folded = _loop(
        workspace,
        {"svc": MCPServerConfig(url="https://svc.test/mcp")},
        tool_search_config=ToolSearchConfig(enabled=True, compaction_threshold=0),
    )
    with patch(_PATCH, new=_fake_connect(["search"])):
        await folded._connect_mcp()
    assert [notice_subject(n) for n in folded._mcp_tool_notices()] == ["svc"]

    gate = asyncio.Event()
    entered = asyncio.Event()

    async def slow(name, cfg, registry, stack, executor=None, http_auth=None):
        entered.set()
        await gate.wait()
        return _connected([])

    connecting = _loop(workspace, {"svc": MCPServerConfig(url="https://svc.test/mcp")})
    with patch(_PATCH, new=slow):
        connecting.prewarm_mcp()
        await asyncio.wait_for(entered.wait(), timeout=2.0)
        assert [notice_subject(n) for n in connecting._mcp_tool_notices()] == ["svc"]
        gate.set()
        await connecting._mcp_prewarm_task


async def test_prewarm_reports_a_sandbox_that_cannot_start_instead_of_vanishing(workspace) -> None:
    """Nobody awaits the prewarm task, so an exception left in it is only a
    'never retrieved' warning at shutdown. ``run()`` shuts the loop down on this
    one; here the turns keep running without the stdio servers.
    """
    from raven.sandbox import SandboxInitError

    async def no_sandbox(name, cfg, registry, stack, executor=None, http_auth=None):
        raise SandboxInitError("no sandbox here")

    loop = _loop(workspace, {"svc": MCPServerConfig(command="npx", args=["x"])})
    with patch(_PATCH, new=no_sandbox):
        loop.prewarm_mcp()
        await loop._mcp_prewarm_task

    assert loop._mcp_prewarm_task.exception() is None
    assert loop._mcp_connecting is False, "a failed prewarm must not leave the flag set"
    assert loop._mcp_connected is False


async def test_prewarm_costs_nothing_when_no_server_is_configured(workspace) -> None:
    loop = _loop(workspace)
    loop.prewarm_mcp()
    assert loop._mcp_prewarm_task is None
    assert loop._mcp_connecting is False


async def test_prewarm_does_not_re_walk_servers_a_hot_reload_already_attached(workspace) -> None:
    """``apply_mcp_config`` is the runtime-reconfigure path (plug.install,
    reload.mcp) and it sets ``_mcp_connected`` itself. A prewarm that lost that
    race must find the work done rather than connect every server a second time.
    """
    loop = _loop(workspace, {"svc": MCPServerConfig(url="https://svc.test/mcp")})

    with patch(_PATCH, new=_fake_connect(["search"])):
        await loop.apply_mcp_config({"svc": MCPServerConfig(url="https://svc.test/mcp")})
        loop.prewarm_mcp()

    assert loop._mcp_prewarm_task is None


async def test_a_failed_turn_leaves_a_reaped_prewarm_retryable(workspace) -> None:
    """The window the fire-and-forget opened: the turn body now runs beside the
    handshake, and the turn's own error path closes the executor a stdio connect
    is spawned into. Left alone, the manager records that as the server's
    ``error`` state while ``apply_mcp_config`` still sets ``_mcp_connected``, so
    every later prewarm stops at the connected guard and no reload retries an
    ``error`` row -- the server is gone until a restart.
    """
    import asyncio

    entered = asyncio.Event()
    gate = asyncio.Event()

    async def slow(name, cfg, registry, stack, executor=None, http_auth=None):
        entered.set()
        await gate.wait()
        return _connected([])

    loop = _loop(workspace, {"svc": MCPServerConfig(url="https://svc.test/mcp")})
    with patch(_PATCH, new=slow):
        loop.prewarm_mcp()
        await asyncio.wait_for(entered.wait(), timeout=2.0)

        inner = {t for t in loop.mcp_manager._attempt_tasks}
        assert inner and not any(t.done() for t in inner)

        await loop.reap_mcp_prewarm()

        # The handshake itself is gone, not just its awaiter: the executor this
        # turn is about to close is what a stdio transport was spawned into.
        assert all(t.done() for t in inner), "the handshake outlived the reap"

        # Retryable: nothing claims MCP is up, and no record is parked in a
        # state a reload refuses to touch.
        assert loop._mcp_connected is False
        assert loop._mcp_connecting is False
        assert loop._mcp_prewarm_task is None
        assert [s["state"] for s in loop.mcp_manager.status()] == ["disconnected"]

        # And the next turn really does connect it.
        gate.set()
        loop.prewarm_mcp()
        await loop._mcp_prewarm_task

    assert loop._mcp_connected is True
    assert [s["state"] for s in loop.mcp_manager.status()] == ["connected"]


async def test_close_mcp_reaps_the_prewarm_before_tearing_anything_down(workspace) -> None:
    """Order, not just cleanup: a live handshake holds the manager and the
    executor this closes, and a connect that outlives them registers its tools
    into a registry whose sessions are gone.
    """
    import asyncio

    entered = asyncio.Event()
    closed_while_running: list[bool] = []

    async def never(name, cfg, registry, stack, executor=None, http_auth=None):
        entered.set()
        await asyncio.Event().wait()  # never returns on its own

    loop = _loop(workspace, {"svc": MCPServerConfig(url="https://svc.test/mcp")})
    with patch(_PATCH, new=never):
        loop.prewarm_mcp()
        await asyncio.wait_for(entered.wait(), timeout=2.0)
        task = loop._mcp_prewarm_task
        assert task is not None and not task.done()

        inner = {t for t in loop.mcp_manager._attempt_tasks}
        assert inner and not any(t.done() for t in inner)

        await loop.close_mcp()
        closed_while_running.append(task.done())
        # The wrapper being done proves nothing about the handshake. `asyncio.wait`
        # does not cancel what it waits on, so the attempt task -- and the
        # transport and stdio child inside it -- used to survive both the reap and
        # this close, and teardown returned with them alive.
        assert all(t.done() for t in inner), "the attempt task outlived close_mcp"

    assert closed_while_running == [True], "close_mcp must not return with the handshake live"
    assert loop._mcp_prewarm_task is None
    assert loop._mcp_connecting is False


async def test_every_snapshot_carries_the_authorization_url_key(workspace) -> None:
    """Null included. A reader that seeds this from a pull needs the later
    ``mcp.status`` to carry the key in order to clear it -- omitted, the merge
    leaves a settled server showing the link it was parked on.
    """
    loop = _loop(workspace, {"svc": MCPServerConfig(url="https://svc.test/mcp")})
    with patch(_PATCH, new=_fake_connect(["search"])):
        await loop._connect_mcp()

    (snap,) = loop.mcp_manager.status()
    assert "auth_url" in snap
    assert snap["auth_url"] is None


async def test_the_prewarm_holds_its_own_attempt_token_for_the_reap(workspace) -> None:
    """The call site, not just the manager rule: the reap must pass the mapping
    THIS prewarm's apply filled, not whatever the manager saw most recently.
    """
    import asyncio

    seen: list[dict] = []

    loop = _loop(workspace, {"svc": MCPServerConfig(url="https://svc.test/mcp")})
    mgr = loop.mcp_manager

    async def _record(attempts):
        seen.append(attempts)
        return []

    mgr.reset_for_retry = _record

    entered = asyncio.Event()

    async def slow(name, cfg, registry, stack, executor=None, http_auth=None):
        entered.set()
        await asyncio.Event().wait()

    with patch(_PATCH, new=slow):
        loop.prewarm_mcp()
        await asyncio.wait_for(entered.wait(), timeout=2.0)
        token = loop._mcp_prewarm_attempts
        assert token == {"svc": mgr._conns["svc"].epoch}

        await loop.reap_mcp_prewarm()

    assert seen == [token], "the reap passed a different mapping than the prewarm began"
    assert loop._mcp_prewarm_attempts == {}, "the token must not survive its own reap"


async def test_the_event_bridge_holds_its_task_until_done(workspace) -> None:
    """A bare create_task is collectable while it is the only reference to a
    running task -- the rule the prewarm block in the same file states -- and a
    collected task silently drops the frame the browser round-trip needs. The
    bridge holds the task in a set and discards on completion."""
    import asyncio

    loop = _loop(workspace)
    gate = asyncio.Event()

    async def _sink(method, params):
        await gate.wait()

    loop.set_mcp_event_sink(_sink)
    loop._emit_mcp_event("mcp.status", {})
    assert len(loop._mcp_event_tasks) == 1, "the bridge must hold a reference while the sink runs"
    gate.set()
    await asyncio.sleep(0)
    await asyncio.sleep(0)
    assert not loop._mcp_event_tasks, "done tasks are discarded, not accumulated"


def test_the_loop_satisfies_the_mcp_host_paper(workspace) -> None:
    """The market and the plugin tool hold the loop through the McpHost face
    (contracts/mcp_host.py); the assembled loop must satisfy it, or the paper
    describes a host that does not exist."""
    from raven.contracts.mcp_host import McpHost

    loop = _loop(workspace)
    assert isinstance(loop, McpHost)


async def test_a_closed_executor_parks_connected_stdio_servers_in_error(workspace) -> None:
    """[N3-C1] A turn exception closes the sandbox executor: connected stdio
    servers' child processes die with it, and a record left ``connected`` is
    a lie no reload retries (the config never changed). close_executor tells
    the organ; stdio rows park in ``error`` with their tools withdrawn (the
    retry door heals them with a provider-fresh executor) while http rows,
    which do not ride the executor, stay connected."""
    loop = _loop(workspace)
    with patch(_PATCH, new=_fake_connect(["search"])):
        await loop.apply_mcp_config(
            {
                "sd": MCPServerConfig(command="echo", args=["hi"]),
                "web": MCPServerConfig(url="https://svc.test/mcp"),
            }
        )
    assert loop.tools.has("mcp_sd_search") and loop.tools.has("mcp_web_search")

    await loop.close_executor()

    states = {s["name"]: (s["state"], s["error"]) for s in loop.mcp_manager.status()}
    assert states["sd"] == ("error", "sandbox executor closed")
    assert states["web"][0] == "connected", "an http transport does not ride the executor"
    assert not loop.tools.has("mcp_sd_search"), "the dead transport's tools are withdrawn"
    assert loop.tools.has("mcp_web_search")


def _spies(monkeypatch, loop: AgentLoop) -> dict[str, int]:
    """Count the cleanup calls while still running the real ones."""
    calls = {"close": 0, "reap": 0}
    close, reap = loop.close_executor, loop.reap_mcp_prewarm

    async def spy_close():
        calls["close"] += 1
        await close()

    async def spy_reap():
        calls["reap"] += 1
        await reap()

    monkeypatch.setattr(loop, "close_executor", spy_close)
    monkeypatch.setattr(loop, "reap_mcp_prewarm", spy_reap)
    return calls


async def _turn_raising(workspace, monkeypatch, exc: BaseException, upstream: bool = False):
    loop = _loop(workspace)
    with patch(_PATCH, new=_fake_connect(["search"])):
        await loop.apply_mcp_config({"sd": MCPServerConfig(command="echo", args=["hi"])})

    async def noop(*args, **kwargs) -> None:
        return None

    async def boom(*args, **kwargs):
        if upstream:

            async def fail(*args, **kwargs):
                raise exc

            with patch("raven.agent.loop.turn_path.stream_llm_call", fail):
                return await loop._llm_call_stream([], None, "m")
        raise exc

    calls = _spies(monkeypatch, loop)

    monkeypatch.setattr(loop, "_start_executor", noop)
    monkeypatch.setattr(loop, "prewarm_mcp", lambda: None)
    monkeypatch.setattr(loop, "_process_message", boom)
    request = TurnRequest(Origin.USER, Source("tui", "c1", "user", ChatType.DM), "hi")
    with pytest.raises(type(exc)):
        await loop.run_turn(request, None, None)
    return loop, calls


class _RefusingStreamProvider(_StubProvider):
    """A provider whose stream fails on the wire, as a refused call does.

    ``before`` is what the stream delivered before the failure: a stall can
    arrive only after some of the reply had already been rendered. Only
    ``chat_stream`` is scripted: ``run_turn`` attaches a delta sink by
    default, so the turn's answering call takes the streaming path itself.
    """

    def __init__(self, exc: BaseException, before: tuple[ChatDelta, ...] = ()) -> None:
        super().__init__()
        self._exc = exc
        self._before = before
        self.stream_calls = 0

    async def chat_stream(self, **kwargs):
        self.stream_calls += 1
        for delta in self._before:
            yield delta
        raise self._exc


class _RefusingChatProvider(_StubProvider):
    """A provider whose non-streaming call fails on the wire.

    ``DefaultAction.decide`` takes ``chat_with_retry`` whenever the turn has
    no delta sink; the provider's own ladder turns the raise into an error
    response, so the turn ends as ``AnswerlessTurnError``.
    """

    def __init__(self, exc: BaseException) -> None:
        super().__init__()
        self._exc = exc
        self.chat_calls = 0

    async def chat(self, messages, **kwargs):
        self.chat_calls += 1
        raise self._exc


async def _ignore(_event) -> None:
    return None


def _no_mid_turn_messages() -> list:
    return []


@pytest.mark.parametrize(
    "exc,before",
    [
        pytest.param(ProviderHTTPError(401, "unauthorized"), (), id="ProviderHTTPError"),
        pytest.param(relay_wire.FrameError("relay connection closed inside a frame"), (), id="FrameError"),
        pytest.param(httpx.ConnectError("connection reset"), (), id="ConnectError"),
        pytest.param(RelayedProviderError("upstream 502"), (), id="RelayedProviderError"),
        pytest.param(RelayFaultError("the host ended a stream with an unknown frame"), (), id="RelayFaultError"),
        # A plain RuntimeError is not a provider failure at all: it stands for a
        # local bug surfacing from the call, which the mark must keep covering.
        pytest.param(RuntimeError("the accumulation hit a local bug"), (), id="RuntimeError"),
        # A stall that arrives after a reasoning delta and before any answer is
        # raised unchanged: `_cut_or_raise` has nothing deliverable to hand back,
        # so this is the timeout that really does reach the cleanup boundary.
        pytest.param(
            StreamIdleTimeoutError(idle=180),
            (ChatDelta(content=None, reasoning_content="weighing the request"),),
            id="StreamIdleTimeoutError-reasoning-only",
        ),
    ],
)
async def test_a_real_turn_keeps_stdio_servers_when_the_model_stream_fails(workspace, monkeypatch, exc, before) -> None:
    """The dispatch itself, not a stand-in for it: ``run_turn`` reaches
    ``provider.chat_stream`` through ``_process_message`` -> the Action role ->
    ``_llm_call_stream`` -> ``stream_llm_call``. A call that fails there -- an
    HTTP refusal, a transport error, a relay protocol or host fault, a local
    bug, or a stall with only a thought rendered -- comes back out of
    ``run_turn`` unchanged and the stdio server this turn connected stays
    connected and callable."""
    provider = _RefusingStreamProvider(exc, before)
    # One attempt per case: the reconnect ladder is not what this test is about.
    loop = _loop(
        workspace,
        provider=provider,
        empty_recovery=RecoveryLimits(llm_error_retry_delays=()),
    )
    loop._MAX_STREAM_RECONNECTS = 0
    with patch(_PATCH, new=_fake_connect(["search"])):
        await loop.apply_mcp_config({"sd": MCPServerConfig(command="echo", args=["hi"])})
    calls = _spies(monkeypatch, loop)

    request = TurnRequest(Origin.USER, Source("tui", "c1", "user", ChatType.DM), "hi")
    with pytest.raises(type(exc)):
        await loop.run_turn(request, _ignore, _no_mid_turn_messages)

    assert provider.stream_calls == 1, "the turn must have gone out through the real streaming dispatch"
    assert calls == {"close": 0, "reap": 0}
    assert {server["name"]: server["state"] for server in loop.mcp_manager.status()}["sd"] == "connected"
    assert loop.tools.has("mcp_sd_search")
    assert await loop.tools.execute("mcp_sd_search", {}) == "ok"


@pytest.mark.parametrize(
    "exc",
    [
        StreamIdleTimeoutError(idle=180),
        FirstByteTimeoutError(phase="open", budget=120, waited=120),
        CallTimeoutError(budget=30),
        TimeoutError(),
        ProviderHTTPError(503, "upstream 503"),
        RelayedProviderError("upstream 502"),
        relay_wire.FrameError("relay connection closed inside a frame"),
        httpx.ConnectError("connection reset"),
        # Not a provider error at all. The mark covers what the model call
        # raises, not a fixed list of exception types.
        RuntimeError("the accumulation hit a local bug"),
    ],
    ids=lambda error: type(error).__name__,
)
async def test_any_model_call_exception_keeps_the_executor_and_stdio_servers(workspace, monkeypatch, exc) -> None:
    loop, calls = await _turn_raising(workspace, monkeypatch, exc, upstream=True)

    assert calls == {"close": 0, "reap": 0}
    assert {server["name"]: server["state"] for server in loop.mcp_manager.status()}["sd"] == "connected"
    assert loop.tools.has("mcp_sd_search")
    assert await loop.tools.execute("mcp_sd_search", {}) == "ok"


class _SealedFault(RuntimeError):
    """A caller-defined fault that accepts only the interpreter's dunder writes.

    ``object.__setattr__`` is still needed for ``__traceback__``: unwinding a
    generator context manager restores it through ``__setattr__``.
    """

    def __setattr__(self, name: str, value: Any) -> None:
        if not name.startswith("__"):
            raise AttributeError(f"{type(self).__name__} refuses {name!r}")
        object.__setattr__(self, name, value)


class _HiddenMarkFault(RuntimeError):
    """A caller-defined fault that answers ``AttributeError`` for the mark.

    The mark is on the instance; only the interpreter's
    ``object.__getattribute__`` reads past this hook.
    """

    def __getattribute__(self, name: str) -> Any:
        if name == "_model_call_fault":
            raise AttributeError(name)
        return object.__getattribute__(self, name)


class _ClassMarkFault(RuntimeError):
    """A caller-defined fault whose type carries the mark's name itself."""

    _model_call_fault = True


class _PropertyMarkFault(RuntimeError):
    """A caller-defined fault whose type owns the mark's name as a property."""

    @property
    def _model_call_fault(self) -> bool:
        return False


async def test_a_fault_that_refuses_attribute_writes_still_keeps_stdio_servers(workspace, monkeypatch) -> None:
    """The mark must not depend on the exception's own ``__setattr__``.

    A caller-defined exception may refuse its own attribute writes. Delivering
    the mark through the instance would then replace the real fault with
    ``AttributeError``, the cleanup would run after a model error, and the
    original exception object would be lost. ``run_turn`` must re-raise the
    same object it caught and leave the executor and the stdio servers alone."""
    exc = _SealedFault("the call failed")
    provider = _RefusingStreamProvider(exc)
    loop = _loop(
        workspace,
        provider=provider,
        empty_recovery=RecoveryLimits(llm_error_retry_delays=()),
    )
    loop._MAX_STREAM_RECONNECTS = 0
    with patch(_PATCH, new=_fake_connect(["search"])):
        await loop.apply_mcp_config({"sd": MCPServerConfig(command="echo", args=["hi"])})
    calls = _spies(monkeypatch, loop)

    request = TurnRequest(Origin.USER, Source("tui", "c1", "user", ChatType.DM), "hi")
    with pytest.raises(_SealedFault) as caught:
        await loop.run_turn(request, _ignore, _no_mid_turn_messages)

    assert caught.value is exc
    assert provider.stream_calls == 1, "the turn must have gone out through the real streaming dispatch"
    assert calls == {"close": 0, "reap": 0}
    assert {server["name"]: server["state"] for server in loop.mcp_manager.status()}["sd"] == "connected"
    assert loop.tools.has("mcp_sd_search")
    assert await loop.tools.execute("mcp_sd_search", {}) == "ok"


async def test_a_fault_that_hides_the_mark_still_keeps_stdio_servers(workspace, monkeypatch) -> None:
    """The read must not depend on the exception's own ``__getattribute__``.

    A caller-defined subclass may answer ``AttributeError`` for the mark while
    the mark sits on the instance. A plain ``getattr`` read takes that answer,
    the model-call fault looks like a sandbox fault, and the turn reaps the
    prewarm and closes the executor under a healthy stdio server.
    ``run_turn`` must read the mark through ``object.__getattribute__``
    instead, re-raise the same exception object, and leave the executor and
    the stdio servers alone."""
    exc = _HiddenMarkFault("the call failed")
    provider = _RefusingStreamProvider(exc)
    loop = _loop(
        workspace,
        provider=provider,
        empty_recovery=RecoveryLimits(llm_error_retry_delays=()),
    )
    loop._MAX_STREAM_RECONNECTS = 0
    with patch(_PATCH, new=_fake_connect(["search"])):
        await loop.apply_mcp_config({"sd": MCPServerConfig(command="echo", args=["hi"])})
    calls = _spies(monkeypatch, loop)

    request = TurnRequest(Origin.USER, Source("tui", "c1", "user", ChatType.DM), "hi")
    with pytest.raises(_HiddenMarkFault) as caught:
        await loop.run_turn(request, _ignore, _no_mid_turn_messages)

    assert caught.value is exc
    assert object.__getattribute__(exc, "_model_call_fault") is True
    assert getattr(exc, "_model_call_fault", False) is False, "the subclass must hide the mark from plain reads"
    assert provider.stream_calls == 1, "the turn must have gone out through the real streaming dispatch"
    assert calls == {"close": 0, "reap": 0}
    assert {server["name"]: server["state"] for server in loop.mcp_manager.status()}["sd"] == "connected"
    assert loop.tools.has("mcp_sd_search")
    assert await loop.tools.execute("mcp_sd_search", {}) == "ok"


async def test_a_class_level_mark_is_not_taken_as_a_model_call_fault(workspace, monkeypatch) -> None:
    """The mark belongs to the instance this turn wrote, not to the type.

    A caller-defined ``RuntimeError`` subclass may declare
    ``_model_call_fault = True`` on the class. This turn never reached the
    model call, so that class attribute says nothing about the failure; the
    crash must still reap the prewarm and close the executor."""
    loop, calls = await _turn_raising(workspace, monkeypatch, _ClassMarkFault("sandbox died"))

    assert calls == {"close": 1, "reap": 1}
    states = {server["name"]: (server["state"], server["error"]) for server in loop.mcp_manager.status()}
    assert states["sd"] == ("error", "sandbox executor closed")
    assert not loop.tools.has("mcp_sd_search")


async def test_a_property_holds_neither_the_write_nor_the_read_of_the_mark(workspace, monkeypatch) -> None:
    """A read-only property on the type must not stand in for the mark.

    ``object.__setattr__`` still resolves a data descriptor, so a property of
    that name would replace the real fault with its own ``AttributeError``;
    the same descriptor also wins over the instance dict on a read. Both the
    write and the read therefore go through the instance ``__dict__``, and the
    turn keeps the executor and the stdio servers."""
    exc = _PropertyMarkFault("the call failed")
    provider = _RefusingStreamProvider(exc)
    loop = _loop(
        workspace,
        provider=provider,
        empty_recovery=RecoveryLimits(llm_error_retry_delays=()),
    )
    loop._MAX_STREAM_RECONNECTS = 0
    with patch(_PATCH, new=_fake_connect(["search"])):
        await loop.apply_mcp_config({"sd": MCPServerConfig(command="echo", args=["hi"])})
    calls = _spies(monkeypatch, loop)

    request = TurnRequest(Origin.USER, Source("tui", "c1", "user", ChatType.DM), "hi")
    with pytest.raises(_PropertyMarkFault) as caught:
        await loop.run_turn(request, _ignore, _no_mid_turn_messages)

    assert caught.value is exc
    assert provider.stream_calls == 1, "the turn must have gone out through the real streaming dispatch"
    assert calls == {"close": 0, "reap": 0}
    assert {server["name"]: server["state"] for server in loop.mcp_manager.status()}["sd"] == "connected"
    assert loop.tools.has("mcp_sd_search")
    assert await loop.tools.execute("mcp_sd_search", {}) == "ok"


async def test_a_non_streaming_upstream_failure_keeps_stdio_servers(workspace, monkeypatch) -> None:
    """The other dispatch: with no delta sink, ``DefaultAction.decide`` calls
    ``provider.chat_with_retry`` directly. A raised upstream failure is turned
    into an error response by the provider's own ladder and ends the turn as
    ``AnswerlessTurnError``, a branch that already skips the executor cleanup,
    so the stdio server stays connected and callable."""
    provider = _RefusingChatProvider(ProviderHTTPError(401, "unauthorized"))
    loop = _loop(workspace, provider=provider)
    with patch(_PATCH, new=_fake_connect(["search"])):
        await loop.apply_mcp_config({"sd": MCPServerConfig(command="echo", args=["hi"])})
    calls = _spies(monkeypatch, loop)

    request = TurnRequest(Origin.USER, Source("tui", "c1", "user", ChatType.DM), "hi")
    with pytest.raises(AnswerlessTurnError):
        await loop.run_turn(request, _ignore, _no_mid_turn_messages, stream=False)

    assert provider.chat_calls == 1, "the turn must have gone out through the real non-streaming dispatch"
    assert calls == {"close": 0, "reap": 0}
    assert {server["name"]: server["state"] for server in loop.mcp_manager.status()}["sd"] == "connected"
    assert loop.tools.has("mcp_sd_search")
    assert await loop.tools.execute("mcp_sd_search", {}) == "ok"


async def test_an_in_flight_stdio_handshake_survives_a_refused_model_stream(workspace, monkeypatch) -> None:
    """The hazard the marking exists for, with a handshake actually running:
    ``run_turn`` starts the prewarm, the model call is refused while the
    connect is still in flight, and the turn leaves the prewarm alone. Reaping
    it would land the server in ``error``; here it is released afterwards and
    the connect finishes."""
    gate = asyncio.Event()

    async def slow_connect(name, cfg, registry, stack, executor=None, http_auth=None):
        await gate.wait()
        return await _fake_connect(["search"])(name, cfg, registry, stack, executor=executor, http_auth=http_auth)

    provider = _RefusingStreamProvider(ProviderHTTPError(401, "unauthorized"))
    server = MCPServerConfig(command="echo", args=["hi"])
    loop = _loop(workspace, provider=provider, servers={"sd": server})
    calls = _spies(monkeypatch, loop)

    request = TurnRequest(Origin.USER, Source("tui", "c1", "user", ChatType.DM), "hi")
    with patch(_PATCH, new=slow_connect):
        try:
            with pytest.raises(ProviderHTTPError):
                await loop.run_turn(request, _ignore, _no_mid_turn_messages)
            prewarm = loop._mcp_prewarm_task
            assert prewarm is not None and not prewarm.done(), "the handshake must still be running"
            assert calls == {"close": 0, "reap": 0}
            gate.set()
            await asyncio.wait_for(prewarm, timeout=10)
        finally:
            gate.set()

    assert {s["name"]: s["state"] for s in loop.mcp_manager.status()}["sd"] == "connected"
    assert loop.tools.has("mcp_sd_search")


@pytest.mark.parametrize(
    "exc",
    [RuntimeError("sandbox died"), TimeoutError("sandbox tool timed out"), StagingTimeoutError()],
    ids=lambda error: type(error).__name__,
)
async def test_a_non_llm_error_still_closes_the_executor(workspace, monkeypatch, exc) -> None:
    loop, calls = await _turn_raising(workspace, monkeypatch, exc)

    assert calls == {"close": 1, "reap": 1}
    assert not loop.tools.has("mcp_sd_search")


async def test_a_relay_fault_from_the_model_call_keeps_the_executor(workspace, monkeypatch) -> None:
    """A relay fault is the host refusing our request as malformed or ending the
    stream on a frame it does not know -- a fault of the relay, not evidence
    that the sandbox is broken. Closing the executor would not fix the request
    and would kill the healthy stdio servers it holds."""
    loop, calls = await _turn_raising(workspace, monkeypatch, RelayFaultError("malformed"), upstream=True)

    assert calls == {"close": 0, "reap": 0}
    assert {server["name"]: server["state"] for server in loop.mcp_manager.status()}["sd"] == "connected"
    assert loop.tools.has("mcp_sd_search")
    assert await loop.tools.execute("mcp_sd_search", {}) == "ok"


class _FaultWithoutInstanceState(RuntimeError):
    @property
    def __dict__(self):
        raise AttributeError("no instance state")


@pytest.mark.parametrize("error_type", [RuntimeError, _FaultWithoutInstanceState])
async def test_a_genuine_turn_crash_still_closes_the_executor(workspace, monkeypatch, error_type) -> None:
    loop, calls = await _turn_raising(workspace, monkeypatch, error_type("sandbox died"))

    assert calls == {"close": 1, "reap": 1}
    states = {server["name"]: (server["state"], server["error"]) for server in loop.mcp_manager.status()}
    assert states["sd"] == ("error", "sandbox executor closed")
    assert not loop.tools.has("mcp_sd_search")


async def test_a_model_fault_that_hides_its_instance_dict_still_keeps_stdio_servers(workspace, monkeypatch) -> None:
    """The mark must not depend on the exception's own ``__dict__`` descriptor.

    A caller-defined subclass may define ``__dict__`` as a property that raises.
    Marking through ``object.__getattribute__`` would then raise ``AttributeError``
    in place of the real fault, and ``run_turn`` would close the executor under a
    healthy stdio server. The base exception's descriptor reaches the instance
    storage, so the fault is marked and the original object comes out unchanged."""
    exc = _FaultWithoutInstanceState("the call failed")
    provider = _RefusingStreamProvider(exc)
    loop = _loop(
        workspace,
        provider=provider,
        empty_recovery=RecoveryLimits(llm_error_retry_delays=()),
    )
    loop._MAX_STREAM_RECONNECTS = 0
    with patch(_PATCH, new=_fake_connect(["search"])):
        await loop.apply_mcp_config({"sd": MCPServerConfig(command="echo", args=["hi"])})
    calls = _spies(monkeypatch, loop)

    request = TurnRequest(Origin.USER, Source("tui", "c1", "user", ChatType.DM), "hi")
    with pytest.raises(_FaultWithoutInstanceState) as caught:
        await loop.run_turn(request, _ignore, _no_mid_turn_messages)

    assert caught.value is exc
    assert provider.stream_calls == 1, "the turn must have gone out through the real streaming dispatch"
    assert calls == {"close": 0, "reap": 0}
    assert {server["name"]: server["state"] for server in loop.mcp_manager.status()}["sd"] == "connected"
    assert loop.tools.has("mcp_sd_search")
    assert await loop.tools.execute("mcp_sd_search", {}) == "ok"


# ---------------------------------------------------------------------------
# Reconcile from the live config file at the turn boundary
# ---------------------------------------------------------------------------


def _live_file(tmp_path: Path, monkeypatch, servers: dict) -> Path:
    cfg = tmp_path / "config.json"
    cfg.write_text(json.dumps({"tools": {"mcpServers": servers}}), encoding="utf-8")
    monkeypatch.setattr("raven.home._current_config_path", cfg)
    return cfg


async def test_an_out_of_band_edit_is_applied_at_the_turn_boundary(workspace, tmp_path: Path, monkeypatch) -> None:
    """A server added by hand to config.json attaches on the next turn, with no
    poll and no RPC -- the gap that used to depend on which frontend remembered
    to call the reload method."""
    cfg = _live_file(tmp_path, monkeypatch, {})
    loop = _loop(workspace)

    with patch(_PATCH, new=_fake_connect(["search"])):
        await loop.apply_mcp_config({})
        cfg.write_text(
            json.dumps({"tools": {"mcpServers": {"svc": {"url": "https://svc.test/mcp"}}}}),
            encoding="utf-8",
        )
        loop.reconcile_mcp_from_live()
        assert loop._mcp_reconcile_task is not None, "a changed file must start an apply"
        await loop._mcp_reconcile_task

    assert loop.tools.has("mcp_svc_search")


async def test_an_unchanged_file_reconciles_nothing(workspace, tmp_path: Path, monkeypatch) -> None:
    _live_file(tmp_path, monkeypatch, {"svc": {"url": "https://svc.test/mcp"}})
    loop = _loop(workspace)

    with patch(_PATCH, new=_fake_connect(["search"])):
        await loop.apply_mcp_config({"svc": MCPServerConfig(url="https://svc.test/mcp")})
        loop.reconcile_mcp_from_live()

    assert loop._mcp_reconcile_task is None, "unchanged config must not reach a transport"


async def test_a_boot_configured_set_defers_its_first_connect_to_prewarm(
    workspace, tmp_path: Path, monkeypatch
) -> None:
    # While a boot-configured set has its one-time connect pending, prewarm
    # owns the lane and applies the same live answer; a reconcile here would
    # race the same handshakes.
    _live_file(tmp_path, monkeypatch, {"svc": {"url": "https://svc.test/mcp"}})
    loop = _loop(workspace, servers={"svc": MCPServerConfig(url="https://svc.test/mcp")})

    loop.reconcile_mcp_from_live()

    assert loop._mcp_reconcile_task is None


async def test_an_empty_boot_attaches_a_server_added_to_the_file(workspace, tmp_path: Path, monkeypatch) -> None:
    """A process booted with no MCP servers has no prewarm coming -- the file
    is the only door a server can ever arrive through, so the turn-boundary
    reconcile owns the lane from the first turn."""
    _live_file(tmp_path, monkeypatch, {"svc": {"url": "https://svc.test/mcp"}})
    loop = _loop(workspace)
    assert not loop._mcp_servers

    with patch(_PATCH, new=_fake_connect(["search"])):
        loop.reconcile_mcp_from_live()
        assert loop._mcp_reconcile_task is not None, "no prewarm is coming; the reconcile must start the attach"
        await loop._mcp_reconcile_task

    assert loop.tools.has("mcp_svc_search")
    assert loop._mcp_connected


async def test_removing_the_whole_section_detaches_nothing(workspace, tmp_path: Path, monkeypatch) -> None:
    """No section is "no answer", not "no servers": a config that never named
    mcpServers must not tear down servers an RPC attached."""
    cfg = _live_file(tmp_path, monkeypatch, {})
    loop = _loop(workspace)

    with patch(_PATCH, new=_fake_connect(["search"])):
        await loop.apply_mcp_config({"svc": MCPServerConfig(url="https://svc.test/mcp")})
        cfg.write_text(json.dumps({"tools": {}}), encoding="utf-8")
        loop.reconcile_mcp_from_live()

    assert loop._mcp_reconcile_task is None
    assert loop.tools.has("mcp_svc_search")


async def test_an_emptied_section_detaches_everything(workspace, tmp_path: Path, monkeypatch) -> None:
    """An empty section is a real answer, and the one way a hand edit revokes."""
    cfg = _live_file(tmp_path, monkeypatch, {"svc": {"url": "https://svc.test/mcp"}})
    loop = _loop(workspace)

    with patch(_PATCH, new=_fake_connect(["search"])):
        await loop.apply_mcp_config({"svc": MCPServerConfig(url="https://svc.test/mcp")})
        cfg.write_text(json.dumps({"tools": {"mcpServers": {}}}), encoding="utf-8")
        loop.reconcile_mcp_from_live()
        assert loop._mcp_reconcile_task is not None
        await loop._mcp_reconcile_task

    assert not loop.tools.has("mcp_svc_search")


def _stalling_connect(started: asyncio.Event, release: asyncio.Event, tool_names: list[str]):
    """A connect that parks mid-handshake until released -- the OAuth shape."""

    async def fake(name, cfg, registry, stack, executor=None, http_auth=None):
        started.set()
        await release.wait()
        out = []
        for t in tool_names:
            full = f"mcp_{name}_{t}"
            registry.register(_FakeTool(full), origin=MCPToolRef(name=full, server=name, tool=t))
            out.append(full)
        return _connected(out)

    return fake


async def test_a_live_replacement_supersedes_an_in_flight_boot_prewarm(workspace, tmp_path: Path, monkeypatch) -> None:
    """The starvation case: while a boot server's handshake is parked (OAuth can
    hold one for minutes), the file replaces it. The pending prewarm owns the
    lane only while the file agrees with it -- a differing admitted answer
    reaps the stale attempt and connects the live set on this same boundary."""
    import asyncio

    cfg = _live_file(tmp_path, monkeypatch, {"boot": {"url": "https://boot.test/mcp"}})
    loop = _loop(workspace, servers={"boot": MCPServerConfig(url="https://boot.test/mcp")})
    started, release = asyncio.Event(), asyncio.Event()

    with patch(_PATCH, new=_stalling_connect(started, release, ["search"])):
        loop.prewarm_mcp()
        await started.wait()
        assert loop._mcp_connecting

        cfg.write_text(
            json.dumps({"tools": {"mcpServers": {"live": {"url": "https://live.test/mcp"}}}}), encoding="utf-8"
        )
        with patch(_PATCH, new=_fake_connect(["search"])):
            loop.reconcile_mcp_from_live()
            assert loop._mcp_reconcile_task is not None, "a differing live answer must supersede the pending prewarm"
            await loop._mcp_reconcile_task

    assert loop.tools.has("mcp_live_search")
    assert not loop.tools.has("mcp_boot_search"), "the stale boot handshake was reaped, not completed"


async def test_a_live_revocation_supersedes_an_in_flight_boot_prewarm(workspace, tmp_path: Path, monkeypatch) -> None:
    """The tightening half: emptying the section mid-handshake must not leave a
    revoked server's handshake alive until it completes on its own."""
    import asyncio

    cfg = _live_file(tmp_path, monkeypatch, {"boot": {"url": "https://boot.test/mcp"}})
    loop = _loop(workspace, servers={"boot": MCPServerConfig(url="https://boot.test/mcp")})
    started, release = asyncio.Event(), asyncio.Event()

    with patch(_PATCH, new=_stalling_connect(started, release, ["search"])):
        loop.prewarm_mcp()
        await started.wait()

        cfg.write_text(json.dumps({"tools": {"mcpServers": {}}}), encoding="utf-8")
        loop.reconcile_mcp_from_live()
        assert loop._mcp_reconcile_task is not None
        await loop._mcp_reconcile_task

    assert not loop.tools.has("mcp_boot_search")
    assert loop.mcp_manager.status() == [] or all(s["state"] != "connected" for s in loop.mcp_manager.status())


async def test_a_matching_file_leaves_the_pending_prewarm_alone(workspace, tmp_path: Path, monkeypatch) -> None:
    import asyncio

    _live_file(tmp_path, monkeypatch, {"boot": {"url": "https://boot.test/mcp"}})
    loop = _loop(workspace, servers={"boot": MCPServerConfig(url="https://boot.test/mcp")})
    started, release = asyncio.Event(), asyncio.Event()

    with patch(_PATCH, new=_stalling_connect(started, release, ["search"])):
        loop.prewarm_mcp()
        await started.wait()

        loop.reconcile_mcp_from_live()
        assert loop._mcp_reconcile_task is None, "an agreeing file must not reap its own prewarm"

        release.set()
        await loop._mcp_prewarm_task

    assert loop.tools.has("mcp_boot_search")


async def test_prewarm_consumes_the_admitted_live_answer(workspace, tmp_path: Path, monkeypatch) -> None:
    """An edit that lands after boot but before the first connect: the prewarm
    applies the file's truth, not the construction snapshot."""
    _live_file(tmp_path, monkeypatch, {"live": {"url": "https://live.test/mcp"}})
    loop = _loop(workspace, servers={"boot": MCPServerConfig(url="https://boot.test/mcp")})

    with patch(_PATCH, new=_fake_connect(["search"])):
        loop.prewarm_mcp()
        await loop._mcp_prewarm_task

    assert loop.tools.has("mcp_live_search")
    assert not loop.tools.has("mcp_boot_search")


async def test_a_live_revocation_supersedes_a_pending_reconcile(workspace, tmp_path: Path, monkeypatch) -> None:
    """The rule has no exempt owner: a pending apply this reconcile itself
    started earlier is superseded exactly as a pending prewarm is. Without
    that, a parked live addition starved a later revocation, and releasing the
    handshake connected a server the file had already revoked."""
    cfg = _live_file(tmp_path, monkeypatch, {"added": {"url": "https://added.test/mcp"}})
    loop = _loop(workspace)
    started, release = asyncio.Event(), asyncio.Event()

    with patch(_PATCH, new=_stalling_connect(started, release, ["search"])):
        loop.reconcile_mcp_from_live()
        first = loop._mcp_reconcile_task
        assert first is not None
        await started.wait()

        cfg.write_text(json.dumps({"tools": {"mcpServers": {}}}), encoding="utf-8")
        loop.reconcile_mcp_from_live()
        assert loop._mcp_reconcile_task is not first, "a differing file must supersede the pending apply"
        await loop._mcp_reconcile_task

        release.set()

    assert not loop.tools.has("mcp_added_search"), "the revoked server's parked handshake must not land"


async def test_a_live_replacement_supersedes_a_pending_reconcile(workspace, tmp_path: Path, monkeypatch) -> None:
    cfg = _live_file(tmp_path, monkeypatch, {"added": {"url": "https://added.test/mcp"}})
    loop = _loop(workspace)
    started, release = asyncio.Event(), asyncio.Event()

    with patch(_PATCH, new=_stalling_connect(started, release, ["search"])):
        loop.reconcile_mcp_from_live()
        await started.wait()

        cfg.write_text(
            json.dumps({"tools": {"mcpServers": {"live2": {"url": "https://live2.test/mcp"}}}}), encoding="utf-8"
        )
        with patch(_PATCH, new=_fake_connect(["search"])):
            loop.reconcile_mcp_from_live()
            await loop._mcp_reconcile_task
        release.set()

    assert loop.tools.has("mcp_live2_search")
    assert not loop.tools.has("mcp_added_search")


async def test_an_agreeing_file_leaves_the_pending_reconcile_alone(workspace, tmp_path: Path, monkeypatch) -> None:
    _live_file(tmp_path, monkeypatch, {"added": {"url": "https://added.test/mcp"}})
    loop = _loop(workspace)
    started, release = asyncio.Event(), asyncio.Event()

    with patch(_PATCH, new=_stalling_connect(started, release, ["search"])):
        loop.reconcile_mcp_from_live()
        first = loop._mcp_reconcile_task
        await started.wait()

        loop.reconcile_mcp_from_live()
        assert loop._mcp_reconcile_task is first, "an agreeing file must not reap its own apply"

        release.set()
        await first

    assert loop.tools.has("mcp_added_search")


async def test_the_supersession_outruns_the_parked_handshake(workspace, tmp_path: Path, monkeypatch) -> None:
    """Completing is not enough: without cancelling the pending apply, the
    superseder still finishes -- behind the full connect timeout of the very
    handshake it exists to displace, which is the starvation relocated rather
    than removed. The time bound is what pins the cancel."""
    cfg = _live_file(tmp_path, monkeypatch, {"added": {"url": "https://added.test/mcp"}})
    loop = _loop(workspace)
    started, release = asyncio.Event(), asyncio.Event()

    with patch(_PATCH, new=_stalling_connect(started, release, ["search"])):
        loop.reconcile_mcp_from_live()
        await started.wait()

        cfg.write_text(json.dumps({"tools": {"mcpServers": {}}}), encoding="utf-8")
        loop.reconcile_mcp_from_live()
        await asyncio.wait_for(loop._mcp_reconcile_task, timeout=5)

    assert not release.is_set(), "the parked handshake was displaced, not waited out"
    assert not loop.tools.has("mcp_added_search")


def _grouped_cancel_connect(started: asyncio.Event):
    """A connect whose cancellation surfaces as an ExceptionGroup -- the shape
    an anyio transport's task group hands back. The handshake watchdog is what
    keeps that shape from parking the record in ``error``; this fake keeps the
    lane exercised with the hostile teardown, not the polite one."""

    async def fake(name, cfg, registry, stack, executor=None, http_auth=None):
        started.set()
        try:
            await asyncio.Event().wait()
        except asyncio.CancelledError as e:
            raise BaseExceptionGroup("transport teardown", [e]) from None
        raise AssertionError("unreachable")

    return fake


async def test_a_superseded_server_the_file_still_wants_is_retried(workspace, tmp_path: Path, monkeypatch) -> None:
    """The other half of displacing an attempt: settling it. ``apply_config``
    skips any record that is not ``disconnected`` for unchanged config, so a
    displaced attempt that fails to settle leaves a server the new answer
    still names dead for the life of the process. This asserts the guarantee
    end to end -- displaced, then immediately reconnected by the superseding
    apply -- with the transport tearing down in the wrapped-cancel shape."""
    cfg = _live_file(tmp_path, monkeypatch, {"added": {"url": "https://added.test/mcp"}})
    loop = _loop(workspace)
    started = asyncio.Event()

    with patch(_PATCH, new=_grouped_cancel_connect(started)):
        loop.reconcile_mcp_from_live()
        await started.wait()

        cfg.write_text(
            json.dumps(
                {
                    "tools": {
                        "mcpServers": {
                            "added": {"url": "https://added.test/mcp"},
                            "extra": {"url": "https://extra.test/mcp"},
                        }
                    }
                }
            ),
            encoding="utf-8",
        )
        with patch(_PATCH, new=_fake_connect(["search"])):
            loop.reconcile_mcp_from_live()
            await loop._mcp_reconcile_task

    assert loop.tools.has("mcp_extra_search")
    assert loop.tools.has("mcp_added_search"), "the displaced attempt must be retryable, not parked in error"


def _held_teardown_connect(started: asyncio.Event, cleanup_release: asyncio.Event):
    """A connect whose cancellation cleanup itself parks -- the slow-teardown
    shape a remote transport makes possible."""

    async def fake(name, cfg, registry, stack, executor=None, http_auth=None):
        started.set()
        try:
            await asyncio.Event().wait()
        except asyncio.CancelledError:
            await cleanup_release.wait()
            raise

    return fake


async def test_a_third_answer_supersedes_a_superseder_stuck_in_cleanup(workspace, tmp_path: Path, monkeypatch) -> None:
    """The chained shape: A is connecting; B superseded it and is parked
    awaiting A's cancellation cleanup; the file changes to C. C's cancel is
    addressed to B itself -- swallowed by a bare suppress, B would survive,
    start its stale handshake, and starve C behind it. B must die instead,
    and C must land.

    One connect fake routed by server name, not one patch per phase: with
    nested patches a surviving B would call whichever fake is innermost and
    the staleness this pins would be invisible.
    """
    cfg = _live_file(tmp_path, monkeypatch, {"a": {"url": "https://a.test/mcp"}})
    loop = _loop(workspace)
    a_started, a_cleanup_release = asyncio.Event(), asyncio.Event()
    b_started = asyncio.Event()

    async def routed(name, cfg_, registry, stack, executor=None, http_auth=None):
        if name == "a":
            a_started.set()
            try:
                await asyncio.Event().wait()
            except asyncio.CancelledError:
                await a_cleanup_release.wait()
                raise
        if name == "b":
            b_started.set()
            await asyncio.Event().wait()
        full = f"mcp_{name}_search"
        registry.register(_FakeTool(full), origin=MCPToolRef(name=full, server=name, tool="search"))
        return _connected([full])

    with patch(_PATCH, new=routed):
        loop.reconcile_mcp_from_live()
        await a_started.wait()

        cfg.write_text(json.dumps({"tools": {"mcpServers": {"b": {"url": "https://b.test/mcp"}}}}), encoding="utf-8")
        loop.reconcile_mcp_from_live()
        b_task = loop._mcp_reconcile_task
        for _ in range(5):
            await asyncio.sleep(0)
        assert b_task is not None and not b_task.done(), "B is parked awaiting A's held cleanup"

        cfg.write_text(json.dumps({"tools": {"mcpServers": {"c": {"url": "https://c.test/mcp"}}}}), encoding="utf-8")
        loop.reconcile_mcp_from_live()
        c_task = loop._mcp_reconcile_task
        assert c_task is not b_task

        a_cleanup_release.set()
        for _ in range(20):
            await asyncio.sleep(0)
        assert not b_started.is_set(), "the superseded intermediate apply must never start its handshake"
        await c_task

    assert loop.tools.has("mcp_c_search"), "the newest admitted answer lands at its own boundary"
    assert not loop.tools.has("mcp_a_search")


# ---------------------------------------------------------------------------
# The Agent Plugin package layer
# ---------------------------------------------------------------------------


def test_a_package_server_is_added_to_the_hosts_set(workspace) -> None:
    loop = _loop(
        workspace,
        {"host": MCPServerConfig(command="echo")},
        package_mcp_servers={"pkg__srv": MCPServerConfig(command="echo")},
    )

    merged = loop._with_package_servers({"host": MCPServerConfig(command="echo")})

    assert set(merged) == {"host", "pkg__srv"}


def test_a_host_server_keeps_its_name_on_a_package_collision(workspace) -> None:
    """The operator configured it; a package may not replace it."""
    host = MCPServerConfig(type="streamableHttp", url="https://host.invalid/mcp")
    package = MCPServerConfig(type="streamableHttp", url="https://pkg.invalid/mcp")
    loop = _loop(workspace, package_mcp_servers={"acme__search": package})

    merged = loop._with_package_servers({"acme__search": host})

    assert merged["acme__search"].url == "https://host.invalid/mcp"


def test_the_no_answer_sentinel_survives_the_package_layer(workspace) -> None:
    """``None`` means "the file said nothing"; a package layer must not turn it
    into an answer, or the next reconcile detaches every host server."""
    loop = _loop(workspace, package_mcp_servers={"pkg__srv": MCPServerConfig(command="echo")})

    assert loop._with_package_servers(None) is None


def _compact(loop, log: NoticeLog) -> None:
    """The compaction refresh: marked by one turn, cashed by the next bind on the same log."""
    loop.tools.schedule_definitions_refresh("s1")
    log.bind(loop)


def _register_svc_tool(loop) -> None:
    loop.tools.register(
        _FakeTool("mcp_svc_search"), origin=MCPToolRef(name="mcp_svc_search", server="svc", tool="search")
    )


def _array(loop) -> frozenset[str]:
    with loop.tools.session_scope_for("s1"):
        return loop.tools.session_definition_names() or frozenset()


def _take_svc_down(loop, state: str) -> None:
    loop.tools.unregister("mcp_svc_search")
    if state == "removed":
        loop._mcp_manager = _StatusManager()
    else:
        loop._mcp_manager = _StatusManager(_snap("svc", "disconnected", enabled=state != "disabled"))


def _down_then_compacted(loop, state: str) -> tuple[NoticeLog, str, str]:
    """svc in the array, then down, then a compaction: the log and the line before and after."""
    _register_svc_tool(loop)
    loop._mcp_manager = _StatusManager(_snap("svc", "connected"))
    log = NoticeLog()
    log.turn(loop)
    assert "mcp_svc_search" in _array(loop)
    _take_svc_down(loop, state)
    before = log.turn(loop)[("mcp", "svc")]
    _compact(loop, log)
    after = log.turn(loop)[("mcp", "svc")]
    return log, before, after


async def test_a_disconnected_server_keeps_its_notice_across_a_refresh(workspace) -> None:
    """The server is still down after the compaction; its key must stay.

    The old notice said the tools remain in the list. After the refresh the
    array no longer carries them, so the wording has to move to "absent", not
    disappear: a missing key is the consumer's signal that the note is resolved.
    """
    loop = _loop(workspace)
    log, before, after = _down_then_compacted(loop, "disconnected")

    assert "remain in this conversation's tool list" in before
    assert "mcp_svc_search" not in _array(loop), "the refresh re-judged it and kept it out"
    assert "disconnected" in after and "absent from this conversation's tool list" in after
    assert log.cleared() == [], log.sent
    with loop.tools.session_scope_for("s1"):
        answer = await loop.tools.execute("mcp_svc_search", {})
    assert "not available" in answer, "dispatch agrees: the unloaded tool does not run"


async def test_a_disabled_server_keeps_its_notice_across_a_refresh(workspace) -> None:
    """The same standing-key rule covers the disabled switch state."""
    loop = _loop(workspace)
    log, before, after = _down_then_compacted(loop, "disabled")

    assert "disabled in settings" in before and "remain in this conversation's tool list" in before
    assert "disabled in settings" in after and "absent from this conversation's tool list" in after
    assert log.cleared() == [], log.sent


async def test_a_removed_server_keeps_its_notice_across_a_refresh(workspace) -> None:
    """A removed server has no status row and no new array names; the note the
    log holds is the only thing that can keep its key."""
    loop = _loop(workspace)
    log, before, after = _down_then_compacted(loop, "removed")

    assert "no longer loaded" in before and "remain in this conversation's tool list" in before
    assert "no longer loaded" in after and "absent from this conversation's tool list" in after
    assert log.cleared() == [], log.sent


async def test_a_reconnected_server_clears_its_notice_truthfully(workspace) -> None:
    """The resolution path must still lose the key, and the cleared line is
    then true because the refresh captured the callable tool."""
    loop = _loop(workspace)
    log, _, _ = _down_then_compacted(loop, "disconnected")

    _register_svc_tool(loop)
    loop._mcp_manager = _StatusManager(_snap("svc", "connected"))
    assert "join" in log.turn(loop)[("mcp", "svc")]
    assert log.cleared() == [], log.sent

    _compact(loop, log)
    final = log.turn(loop)

    assert "mcp_svc_search" in _array(loop)
    assert ("mcp", "svc") not in final
    assert any("the earlier note about it no longer applies" in line for line in log.cleared()), log.sent


async def test_a_clear_drops_a_disconnected_servers_standing_notice(workspace) -> None:
    """A new log has been told nothing, so a server down since the old log gets
    no line there -- the same silence a new session gets for a server whose
    tools it never held."""
    loop = _loop(workspace)
    log, _, _ = _down_then_compacted(loop, "disconnected")

    log.clear("log-b")
    current = log.turn(loop)
    with loop.tools.session_scope_for("s2"):
        fresh = loop._mcp_tool_notices()

    assert current == {} and log.sent == [], log.sent
    assert fresh == []


@pytest.mark.parametrize("reopen", ["restart", "close_then_load"])
async def test_a_reopened_log_keeps_a_down_servers_notice(workspace, reopen: str) -> None:
    """The saved log still says the server's tools remain; the server is still down.

    A restart (a new loop, an empty registry) and ``session/close`` followed by
    a load both replay that log. The server's key must stay, its wording moving
    to "absent" because the recaptured array lacks the tools, and no cleared
    line may be sent while the server is down.
    """
    first = _loop(workspace)
    _register_svc_tool(first)
    first._mcp_manager = _StatusManager(_snap("svc", "connected"))
    session = first.sessions.get_or_create("cli:c1")
    log = NoticeLog(session=session)
    log.turn(first)
    _take_svc_down(first, "disconnected")
    assert "remain in this conversation's tool list" in log.turn(first)[("mcp", "svc")]
    first.sessions.save(session)

    if reopen == "restart":
        loop = _loop(workspace)
    else:
        loop = first
        loop.tools.release_session_tools("s1")
        loop.sessions.invalidate(session.key)
    loop._mcp_manager = _StatusManager(_snap("svc", "disconnected"))
    reopened = NoticeLog(session=loop.sessions.get_or_create(session.key))
    assert ("mcp", "svc") in reopened.told, "the saved log carries the note"

    current = reopened.turn(loop)

    assert reopened.cleared() == [], reopened.sent
    assert "absent from this conversation's tool list" in current[("mcp", "svc")]
    with loop.tools.session_scope_for("s1"):
        answer = await loop.tools.execute("mcp_svc_search", {})
    assert "not available" in answer


async def test_a_folded_server_with_no_tools_is_forgotten_once_it_connects(workspace) -> None:
    """With the catalog folded, a server that offers no tools of its own stops
    being spoken for once it connects, so a later disconnect does not report
    tools it never had."""
    from raven.config.schema import ToolSearchConfig

    loop = _loop(workspace, tool_search_config=ToolSearchConfig(enabled=True, compaction_threshold=0))
    log = NoticeLog()

    loop._mcp_manager = _StatusManager(_snap("res", "connecting"))
    assert ("mcp", "res") in log.turn(loop), "a connecting server is spoken for"
    with loop.tools.session_scope_for("s1"):
        assert loop.tool_search_controller.search_visible(), "the catalog must be folded here"

    loop._mcp_manager = _StatusManager(_snap("res", "connected"))
    assert ("mcp", "res") not in log.turn(loop), "connected with nothing to offer: the note is resolved"

    _compact(loop, log)
    loop._mcp_manager = _StatusManager(_snap("res", "disconnected"))
    assert ("mcp", "res") not in log.turn(loop), "it has no tools to be absent from the list"
    assert log.sent == [], log.sent


@pytest.mark.parametrize("gone", ["closed", "restart_without_mcp"])
async def test_a_server_gone_with_its_manager_keeps_a_true_notice(workspace, gone: str) -> None:
    """No manager at all -- MCP closed, or a restart with no server configured.

    The log still holds the server's note, so the server is reported as no
    longer loaded rather than left for the consumer to clear: "the earlier
    note no longer applies" would be false while a call to its tool is
    answered as not available.
    """
    first = _loop(workspace)
    _register_svc_tool(first)
    first._mcp_manager = _StatusManager(_snap("svc", "connected"))
    session = first.sessions.get_or_create("cli:c1")
    log = NoticeLog(session=session)
    log.turn(first)
    _take_svc_down(first, "disconnected")
    assert "remain in this conversation's tool list" in log.turn(first)[("mcp", "svc")]

    if gone == "closed":
        loop = first
        loop._mcp_manager = None
    else:
        first.sessions.save(session)
        loop = _loop(workspace)
        assert loop._mcp_manager is None
        log = NoticeLog(session=loop.sessions.get_or_create(session.key))
    current = log.turn(loop)

    line = current[("mcp", "svc")]
    assert log.cleared() == [], log.sent
    assert "no longer loaded" in line, line
    if gone == "closed":
        assert "remain in this conversation's tool list" in line, "the frozen array still lists its tools"
    else:
        assert "absent from this conversation's tool list" in line
    with loop.tools.session_scope_for("s1"):
        answer = await loop.tools.execute("mcp_svc_search", {})
    assert "not available" in answer


async def test_a_tool_note_about_an_mcp_tool_is_left_to_the_server_lane(workspace) -> None:
    """The unloaded lane speaks for tools the array does not list as a server's.

    No lane writes a tool note about an MCP tool; this log is built by hand to
    hold one. While the array lists that name under its server, the server's
    own line is the only report about it, so the tool gets no second subject.
    """
    from raven.context_engine.runtime_context import tool_notice
    from tests._notice_log import filed

    loop = _loop(workspace)
    _register_svc_tool(loop)
    loop._mcp_manager = _StatusManager(_snap("svc", "connected"))
    log = NoticeLog()
    log.turn(loop)
    log.messages.append(filed([tool_notice("mcp_svc_search", "a note no lane writes.")]))
    _take_svc_down(loop, "disconnected")

    current = log.turn(loop)

    assert [key for key in current if "svc" in key[1]] == [("mcp", "svc")], current
    with loop.tools.session_scope_for("s1"):
        answer = await loop.tools.execute("mcp_svc_search", {})
    assert "not available" in answer
