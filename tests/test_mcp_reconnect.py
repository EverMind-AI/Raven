"""Dead stdio MCP session recovery: one reconnect, one retry, no loops."""

from __future__ import annotations

import asyncio
import json
import os
import sys
import textwrap
from contextlib import AsyncExitStack, asynccontextmanager, suppress
from types import SimpleNamespace
from unittest.mock import patch

import anyio
import pytest
from mcp import types
from mcp.shared.exceptions import MCPError
from mcp.types import CONNECTION_CLOSED, INVALID_PARAMS, CallToolResult, TextContent, ToolAnnotations

from raven.agent.tools.registry import ToolAdmissionError, ToolRegistry
from raven.config.schema import MCPServerConfig
from raven.mcp.client import (
    Connected,
    MCPToolWrapper,
    _session_transport_dead,
    connect_mcp_server,
    is_transport_closed,
)
from raven.mcp.manager import MCPConnection, MCPConnectionManager, _OwnedStack, _StagedTools
from raven.mcp.naming import tool_name
from raven.mcp.prompts import ListMcpPromptsTool
from raven.mcp.resources import ListMcpResourcesTool, ListMcpResourceTemplatesTool
from raven.sandbox import SandboxInitError

CLOSED = MCPError(CONNECTION_CLOSED, "Connection closed")


def _ok(text: str = "fresh") -> CallToolResult:
    return CallToolResult(content=[TextContent(type="text", text=text)], is_error=False)


class _Session:
    def __init__(self, outcome) -> None:
        self.outcome = outcome
        self.calls = 0

    async def call_tool(self, name, arguments):
        self.calls += 1
        await asyncio.sleep(0)
        if isinstance(self.outcome, Exception):
            raise self.outcome
        return self.outcome


def _tool_def(annotations=None, *, name="t", description="d"):
    return SimpleNamespace(
        name=name,
        description=description,
        input_schema={"type": "object", "properties": {}},
        annotations=annotations,
    )


def _stub_connect(sessions: list, annotations=None, capabilities=None):
    """connect_mcp_server stand-in handing out ``sessions`` in order."""
    spawned: list = []

    async def fake(name, cfg, registry, stack, executor=None, http_auth=None):
        from raven.mcp.client import Connected

        session = sessions[len(spawned)]
        spawned.append(session)
        wrapper = MCPToolWrapper(session, name, _tool_def(annotations), taken=registry)
        registry.register(wrapper, origin=wrapper.ref)
        caps = capabilities or SimpleNamespace(tools=object(), resources=None, prompts=None)
        return Connected(names=[wrapper.name], session=session, capabilities=caps)

    return fake, spawned


@asynccontextmanager
async def _up(sessions, *, annotations=None, config=None, executor_provider=None, capabilities=None):
    reg = ToolRegistry()
    mgr = MCPConnectionManager(reg)
    fake, spawned = _stub_connect(sessions, annotations, capabilities)
    cfg = config or MCPServerConfig(command="x")
    with patch("raven.mcp.manager.connect_mcp_server", new=fake):
        try:
            await mgr.apply_config({"srv": cfg}, executor_provider=executor_provider)
            yield reg, mgr, spawned
        finally:
            await mgr.aclose()


@pytest.mark.parametrize(
    "exc,expected",
    [
        (CLOSED, True),
        (anyio.ClosedResourceError(), True),
        (anyio.BrokenResourceError(), True),
        (BrokenPipeError(), True),
        (ConnectionResetError(), True),
        (EOFError(), True),
        (MCPError(INVALID_PARAMS, "upstream connection closed"), False),
        (MCPError(CONNECTION_CLOSED, "upstream connection closed"), False),
        (ValueError("Connection closed"), False),
    ],
)
def test_is_transport_closed(exc, expected):
    assert is_transport_closed(exc) is expected


async def test_sdk_dispatcher_close_contract_matches_transport_closed_detection():
    from mcp import ClientSession
    from mcp.shared.jsonrpc_dispatcher import JSONRPCDispatcher

    dispatcher = JSONRPCDispatcher(object(), object())
    session = ClientSession(dispatcher=dispatcher)
    assert dispatcher._closed is False
    assert _session_transport_dead(session) is False
    dispatcher._closed = True
    assert _session_transport_dead(session) is True
    with pytest.raises(MCPError) as caught:
        await dispatcher.send_raw_request("tools/list", None)
    assert caught.value.error.code == CONNECTION_CLOSED
    assert caught.value.error.message == "Connection closed"
    assert is_transport_closed(caught.value, session) is True


@pytest.mark.parametrize("annotations", [ToolAnnotations(read_only_hint=True), ToolAnnotations(idempotent_hint=True)])
async def test_midflight_disconnect_reconnects_but_never_replays_even_with_hints(annotations):
    async with _up([_Session(CLOSED), _Session(_ok())], annotations=annotations) as (reg, mgr, spawned):
        out = await reg.get("mcp_srv_t").execute()
        assert not out.ok and "not replayed" in out.model_text
        assert len(spawned) == 2
        assert spawned[0].calls == 1 and spawned[1].calls == 0  # hints never trigger replay
        assert mgr.status()[0]["state"] == "connected"
        assert await reg.get("mcp_srv_t").execute() == "fresh"


async def test_same_turn_precall_reconnect_keeps_wrapper_dispatchable_under_turn_scope():
    dead = _Session(CLOSED)
    dead._dispatcher = SimpleNamespace(_closed=True)
    async with _up([dead, _Session(_ok())]) as (reg, mgr, spawned):
        wrapper = reg.get("mcp_srv_t")
        with reg.turn_scope():
            assert await reg.execute("mcp_srv_t", {}) == "fresh"
            assert await reg.execute("mcp_srv_t", {}) == "fresh"
        assert reg.get("mcp_srv_t") is wrapper
        assert len(spawned) == 2
        assert [session.calls for session in spawned] == [0, 2]


async def test_same_turn_midcall_reconnect_keeps_wrapper_dispatchable_under_turn_scope():
    async with _up([_Session(CLOSED), _Session(_ok())]) as (reg, mgr, spawned):
        wrapper = reg.get("mcp_srv_t")
        with reg.turn_scope():
            failed = await reg.execute("mcp_srv_t", {})
            assert "not replayed" in str(failed)
            assert await reg.execute("mcp_srv_t", {}) == "fresh"
        assert reg.get("mcp_srv_t") is wrapper
        assert len(spawned) == 2
        assert [session.calls for session in spawned] == [1, 1]


async def test_auto_reconnect_ignores_same_name_session_overlay_wrapper():
    async with _up([_Session(CLOSED), _Session(_ok())]) as (reg, mgr, spawned):
        host = reg.get("mcp_srv_t")
        initial_bound = host._reconnect
        overlay_session = _Session(_ok())
        overlay = MCPToolWrapper(overlay_session, "srv", _tool_def())
        with reg.session_scope({"mcp_srv_t": overlay}):
            failed = await host.execute()
            assert "not replayed" in failed.model_text
            assert await host.execute() == "fresh"
            assert reg.get("mcp_srv_t") is overlay
        assert reg.get("mcp_srv_t") is host
        assert host._session is spawned[1]
        assert host._reconnect is not None and host._reconnect is not initial_bound
        assert overlay._session is overlay_session
        assert overlay._reconnect is None
        assert [session.calls for session in spawned] == [1, 1]
        assert len(spawned) == 2


async def test_concurrent_calls_on_dead_session_share_one_reconnect():
    async with _up([_Session(CLOSED), _Session(_ok())], annotations=ToolAnnotations(read_only_hint=True)) as (
        reg,
        _,
        spawned,
    ):
        w = reg.get("mcp_srv_t")
        outs = await asyncio.gather(*[w.execute() for _ in range(5)])
        assert all(not o.ok for o in outs)
        assert len(spawned) == 2 and spawned[1].calls == 0
        assert await w.execute() == "fresh"


@pytest.mark.parametrize("error", [MCPError(INVALID_PARAMS, "upstream connection closed"), CLOSED])
async def test_application_error_does_not_reconnect(error):
    session = _Session(error)
    session._dispatcher = SimpleNamespace(_closed=False)
    async with _up([session]) as (reg, mgr, spawned):
        out = await reg.get("mcp_srv_t").execute()
        assert not out.ok
        assert len(spawned) == 1
        assert mgr.status()[0]["state"] == "connected"


async def test_second_transport_failure_marks_error_without_looping():
    dead = _Session(CLOSED)
    dead._dispatcher = SimpleNamespace(_closed=True)
    async with _up([dead, _Session(CLOSED)]) as (reg, mgr, spawned):
        out = await reg.get("mcp_srv_t").execute()
        assert not out.ok
        assert len(spawned) == 2
        assert spawned[0].calls == 0 and spawned[1].calls == 1
        assert mgr.status()[0]["state"] == "error"


async def test_reconnect_failure_marks_error_without_looping():
    first = _Session(CLOSED)
    async with _up([first]) as (reg, mgr, spawned):
        out = await reg.get("mcp_srv_t").execute()
        assert not out.ok
        assert spawned == [first] and first.calls == 1
        assert mgr.status()[0]["state"] == "error"


@pytest.mark.parametrize("error", [CLOSED, anyio.ClosedResourceError(), BrokenPipeError()])
async def test_mutation_reconnects_without_replaying_mid_call(error):
    async with _up([_Session(error), _Session(_ok())]) as (reg, _, spawned):
        wrapper = reg.get("mcp_srv_t")
        failed = await wrapper.execute()
        assert not failed.ok and "not replayed" in failed.model_text
        assert [session.calls for session in spawned] == [1, 0]
        assert await wrapper.execute() == "fresh"


async def test_preflight_detection_sends_mutation_once():
    dead = _Session(CLOSED)
    dead._dispatcher = SimpleNamespace(_closed=True)

    async def direct_executor():
        return SimpleNamespace(is_sandboxed=False, supports_process_spawning=False)

    async with _up([dead, _Session(_ok())], executor_provider=direct_executor) as (reg, _, spawned):
        assert await reg.get("mcp_srv_t").execute() == "fresh"
        assert [session.calls for session in spawned] == [0, 1]


@pytest.mark.parametrize("transport", ["sse", "streamableHttp"])
async def test_remote_transport_never_binds_reconnect(transport):
    cfg = MCPServerConfig(url="https://example.invalid/mcp", type=transport)
    async with _up([_Session(CLOSED)], config=cfg) as (reg, mgr, spawned):
        assert not (await reg.get("mcp_srv_t").execute()).ok
        assert len(spawned) == 1
        assert mgr.status()[0]["state"] == "connected"


async def test_late_failure_uses_original_session_and_reuses_replacement():
    first = _Session(CLOSED)
    first_entered = asyncio.Event()
    release_first = asyncio.Event()

    async def call_tool(name, arguments):
        first.calls += 1
        if first.calls == 1:
            first_entered.set()
            await release_first.wait()
        raise CLOSED

    first.call_tool = call_tool
    async with _up([first, _Session(_ok())]) as (reg, _, spawned):
        wrapper = reg.get("mcp_srv_t")
        delayed = asyncio.create_task(wrapper.execute())
        await asyncio.wait_for(first_entered.wait(), timeout=2)
        try:
            assert not (await wrapper.execute()).ok
        finally:
            release_first.set()
            await asyncio.wait_for(delayed, timeout=2)
        assert not delayed.result().ok
        assert len(spawned) == 2
        assert await wrapper.execute() == "fresh"


@pytest.mark.parametrize("change", ["remove", "disable", "replace"])
async def test_stale_wrapper_cannot_revive_or_call_reconfigured_server(change):
    configs = {
        "remove": {},
        "disable": {"srv": MCPServerConfig(command="x", enabled=False)},
        "replace": {"srv": MCPServerConfig(command="other")},
    }
    async with _up([_Session(CLOSED), _Session(_ok())], annotations=ToolAnnotations(read_only_hint=True)) as (
        reg,
        mgr,
        spawned,
    ):
        wrapper = reg.get("mcp_srv_t")
        await mgr.apply_config(configs[change])
        assert not (await wrapper.execute()).ok
        assert len(spawned) == (2 if change == "replace" else 1)
        assert all(session.calls == 0 for session in spawned[1:])


@pytest.mark.parametrize("end", ["replace", "disconnect", "aclose", "waiter_cancelled"])
async def test_pending_reconnect_is_reaped_or_replaces_itself_after_waiter_cancels(end):
    reg = ToolRegistry()
    mgr = MCPConnectionManager(reg)
    entered = asyncio.Event()
    release = asyncio.Event()
    cancelled = asyncio.Event()
    starts = 0
    first, second, third = _Session(CLOSED), _Session(CLOSED), _Session(_ok())
    fake, spawned = _stub_connect([first, second, third])

    async def executor_provider():
        nonlocal starts
        starts += 1
        if starts == 2:
            entered.set()
            try:
                await release.wait()
            except asyncio.CancelledError:
                cancelled.set()
                raise
        return None

    with patch("raven.mcp.manager.connect_mcp_server", new=fake):
        await mgr.connect("srv", MCPServerConfig(command="x"), executor_provider=executor_provider)
        waiter = asyncio.create_task(reg.get("mcp_srv_t").execute())
        await asyncio.wait_for(entered.wait(), timeout=2)
        pending = mgr._reconnects["srv"]
        try:
            if end == "waiter_cancelled":
                waiter.cancel()
                with pytest.raises(asyncio.CancelledError):
                    await waiter
                release.set()
                await asyncio.wait_for(pending, timeout=2)
                assert not mgr._reconnects
                assert not (await reg.get("mcp_srv_t").execute()).ok
                assert spawned == [first, second, third]
            else:
                if end == "replace":
                    await mgr.apply_config({"srv": MCPServerConfig(command="other")})
                elif end == "disconnect":
                    await mgr.disconnect("srv")
                else:
                    await mgr.aclose()
                assert pending.done() and cancelled.is_set()
                assert not mgr._reconnects
                assert not (await waiter).ok
                assert spawned == ([first, second] if end == "replace" else [first])
        finally:
            release.set()
            with suppress(asyncio.CancelledError):
                await waiter
            await mgr.aclose()


async def test_cancelled_detach_never_strands_connected_record():
    async with _up([_Session(_ok()), _Session(_ok())]) as (reg, mgr, spawned):
        conn = mgr._conns["srv"]
        stack = conn.stack
        gate = asyncio.Event()
        real = mgr._close_stack

        async def slow(stack):
            gate.set()
            await asyncio.sleep(30)

        mgr._close_stack = slow
        task = asyncio.create_task(mgr.disconnect("srv"))
        await asyncio.wait_for(gate.wait(), timeout=2)
        task.cancel()
        with suppress(asyncio.CancelledError):
            await task
        assert conn.state != "connected" and not reg.names_from("srv")
        mgr._close_stack = real
        await real(stack)
        await mgr.connect("srv", MCPServerConfig(command="x"))
        assert mgr.status()[0]["state"] == "connected"
        assert reg.names_from("srv")


async def _until(pred, timeout=5.0):
    loop = asyncio.get_running_loop()
    end = loop.time() + timeout
    while not pred():
        assert loop.time() < end, "condition never became true"
        await asyncio.sleep(0.01)


def _gated_connect(sessions, gates, entered):
    """connect_mcp_server stand-in that registers, then parks on ``gates[i]``."""

    async def fake(name, cfg, registry, stack, executor=None, http_auth=None):
        from raven.mcp.client import Connected

        i = len(entered)
        entered.append(sessions[i])
        wrapper = MCPToolWrapper(sessions[i], name, _tool_def(), taken=registry)
        registry.register(wrapper, origin=wrapper.ref)
        await gates[i].wait()
        caps = SimpleNamespace(tools=object(), resources=None, prompts=None)
        return Connected(names=[wrapper.name], session=sessions[i], capabilities=caps)

    return fake


async def test_superseded_then_cancelled_attempt_leaves_no_stale_wrappers():
    reg = ToolRegistry()
    mgr = MCPConnectionManager(reg)
    sessions = [_Session(_ok()) for _ in range(2)]
    gates = [asyncio.Event() for _ in range(2)]
    entered: list = []
    with patch("raven.mcp.manager.connect_mcp_server", new=_gated_connect(sessions, gates, entered)):
        a = asyncio.create_task(mgr.connect("srv", MCPServerConfig(command="x")))
        await _until(lambda: len(entered) == 1)
        assert not reg.names_from("srv")  # staged, not live
        b = asyncio.create_task(mgr.apply_config({"srv": MCPServerConfig(command="y")}))
        await _until(lambda: len(entered) == 2)
        a.cancel()  # the superseded attempt A itself
        with suppress(asyncio.CancelledError):
            await a
        assert not reg.names_from("srv")
        gates[1].set()
        await asyncio.wait({b}, timeout=5)
        assert reg.names_from("srv") == ["mcp_srv_t"]  # no stale wrapper, no suffix
        assert reg.get("mcp_srv_t")._session is sessions[1]
        await mgr.aclose()
    assert not reg.names_from("srv")


async def test_concurrent_connects_never_overwrite_each_others_tools():
    reg = ToolRegistry()
    mgr = MCPConnectionManager(reg)
    gate = asyncio.Event()
    entered: list = []

    async def fake(name, cfg, registry, stack, executor=None, http_auth=None):
        from raven.mcp.client import Connected

        entered.append(name)
        td = _tool_def()
        td.name = "c" if name == "a_b" else "b_c"
        session = _Session(_ok())
        w = MCPToolWrapper(session, name, td, taken=registry)
        registry.register(w, origin=w.ref)
        await gate.wait()
        caps = SimpleNamespace(tools=object(), resources=None, prompts=None)
        return Connected(names=[w.name], session=session, capabilities=caps)

    with patch("raven.mcp.manager.connect_mcp_server", new=fake):
        t = asyncio.create_task(
            mgr.apply_config({"a_b": MCPServerConfig(command="x"), "a": MCPServerConfig(command="x")})
        )
        await _until(lambda: len(entered) == 2)
        gate.set()
        await asyncio.wait_for(t, timeout=5)
        one, two = reg.names_from("a_b"), reg.names_from("a")
        assert len(one) == 1 and len(two) == 1 and one != two
        assert reg.get(one[0])._server_name == "a_b" and reg.get(two[0])._server_name == "a"
        await mgr.aclose()


async def test_reap_attempts_abort_survives_repeated_cancellation_while_awaiting_lock():
    reg = ToolRegistry()
    mgr = MCPConnectionManager(reg)
    gates, entered = [asyncio.Event()], []
    with patch("raven.mcp.manager.connect_mcp_server", new=_gated_connect([_Session(_ok())], gates, entered)):
        real = mgr._close_stack

        async def leaking_cancel(stack):
            raise asyncio.CancelledError

        mgr._close_stack = leaking_cancel
        attempt = asyncio.create_task(mgr.connect("srv", MCPServerConfig(command="x")))
        await _until(lambda: len(entered) == 1)
        await mgr._lock.acquire()  # contend the lock so cleanup must wait for it
        attempt.cancel()
        for _ in range(5):
            await asyncio.sleep(0)
            attempt.cancel()  # repeated cancellations during cleanup
        mgr._lock.release()
        with suppress(asyncio.CancelledError):
            await asyncio.wait_for(attempt, timeout=5)
        assert mgr.status()[0]["state"] == "disconnected"  # _abort_attempt_locked ran
        mgr._close_stack = real
        gates[0].set()
        await mgr.aclose()


async def test_cancel_mid_executor_lost_clears_every_sibling_stdio_record():
    reg = ToolRegistry()
    mgr = MCPConnectionManager(reg)
    spawned: list = []

    async def fake(name, cfg, registry, stack, executor=None, http_auth=None):
        from raven.mcp.client import Connected

        session = _Session(_ok())
        spawned.append(name)
        w = MCPToolWrapper(session, name, _tool_def(), taken=registry)
        registry.register(w, origin=w.ref)
        caps = SimpleNamespace(tools=object(), resources=None, prompts=None)
        return Connected(names=[w.name], session=session, capabilities=caps)

    with patch("raven.mcp.manager.connect_mcp_server", new=fake):
        await mgr.apply_config({"s1": MCPServerConfig(command="x"), "s2": MCPServerConfig(command="x")})
        gate = asyncio.Event()
        calls: list[str] = []
        for cname, conn in mgr._conns.items():
            real_signal = conn.stack.signal_close
            conn.stack.signal_close = lambda n=cname, f=real_signal: (calls.append(f"signal:{n}"), f())[1]

        async def slow(stack):
            calls.append("teardown")
            gate.set()
            await asyncio.sleep(30)

        real = mgr._close_stack
        mgr._close_stack = slow
        task = asyncio.create_task(mgr.executor_lost("sandbox gone"))
        await asyncio.wait_for(gate.wait(), timeout=2)
        task.cancel()
        with suppress(asyncio.CancelledError):
            await task
        assert sorted(calls[:2]) == ["signal:s1", "signal:s2"] and calls[2] == "teardown"
        assert not mgr._lock.locked()
        assert {s["state"] for s in mgr.status()} == {"error"}
        assert not reg.names_from("s1") and not reg.names_from("s2")
        mgr._close_stack = real
        await mgr.connect("s1", MCPServerConfig(command="x"))
        await mgr.connect("s2", MCPServerConfig(command="x"))
        assert {s["state"] for s in mgr.status()} == {"connected"}
        await mgr.aclose()


async def test_aclose_shares_one_deadline_across_wedged_owners():
    from loguru import logger

    reg = ToolRegistry()
    mgr = MCPConnectionManager(reg)
    release = asyncio.Event()

    async def stubborn():
        while not release.is_set():
            try:
                await release.wait()
            except asyncio.CancelledError:
                pass

    async def fake(name, cfg, registry, stack, executor=None, http_auth=None):
        from raven.mcp.client import Connected

        stack.push_async_callback(stubborn)
        return Connected(
            names=[], session=_Session(_ok()), capabilities=SimpleNamespace(tools=None, resources=None, prompts=None)
        )

    timeout = 0.5
    logs: list[str] = []
    sink = logger.add(lambda m: logs.append(str(m)), level="WARNING")
    try:
        with (
            patch("raven.mcp.manager.connect_mcp_server", new=fake),
            patch("raven.mcp.manager._OWNER_TEARDOWN_TIMEOUT", timeout),
        ):
            for n in ("a", "b", "c"):
                await mgr.connect(n, MCPServerConfig(command="x"))
            assert len(mgr._owners) == 3
            loop = asyncio.get_running_loop()
            start = loop.time()
            await asyncio.wait_for(mgr.aclose(), timeout=10)
            elapsed = loop.time() - start
            release.set()
    finally:
        logger.remove(sink)
    assert elapsed < timeout + 0.1, elapsed  # one window, no post-expiry grace
    assert any("survived shutdown" in m for m in logs)


async def test_aclose_one_deadline_with_active_handshake_and_contended_lock():
    from loguru import logger

    reg = ToolRegistry()
    mgr = MCPConnectionManager(reg)
    release = asyncio.Event()

    async def stubborn():
        while not release.is_set():
            try:
                await release.wait()
            except asyncio.CancelledError:
                pass

    async def fake(name, cfg, registry, stack, executor=None, http_auth=None):
        from raven.mcp.client import Connected

        stack.push_async_callback(stubborn)
        if name == "hs":
            await release.wait()  # handshake that never finishes
        w = MCPToolWrapper(_Session(_ok()), name, _tool_def(), taken=registry)
        registry.register(w, origin=w.ref)
        return Connected(
            names=[w.name],
            session=_Session(_ok()),
            capabilities=SimpleNamespace(tools=None, resources=None, prompts=None),
        )

    timeout = 0.5
    logs: list[str] = []
    sink = logger.add(lambda m: logs.append(str(m)), level="WARNING")
    try:
        with (
            patch("raven.mcp.manager.connect_mcp_server", new=fake),
            patch("raven.mcp.manager._OWNER_TEARDOWN_TIMEOUT", timeout),
        ):
            for n in ("a", "b"):
                await mgr.connect(n, MCPServerConfig(command="x"))
            hs = asyncio.create_task(mgr.connect("hs", MCPServerConfig(command="x")))
            await asyncio.sleep(0.05)
            await mgr._lock.acquire()  # contended: held through the whole shutdown
            loop = asyncio.get_running_loop()
            real_wait, timeouts = asyncio.wait, []

            async def spy(fs, *, timeout=None, **kw):
                timeouts.append(timeout)
                return await real_wait(fs, timeout=timeout, **kw)

            start = loop.time()
            with patch("raven.mcp.manager.asyncio.wait", new=spy):
                await asyncio.wait_for(mgr.aclose(), timeout=10)
            elapsed = loop.time() - start
            mgr._lock.release()
            release.set()
            hs.cancel()
            with suppress(BaseException):
                await hs
    finally:
        logger.remove(sink)
    assert elapsed < timeout + 0.1, elapsed
    assert not reg.names_from("a") and not reg.names_from("b")  # tools withdrawn despite expiry
    assert all(t is None or t > 0 for t in timeouts), timeouts  # no wait() started after expiry
    assert any("survived shutdown" in m for m in logs)


async def test_commit_never_overwrites_when_renamed_wrapper_claims_a_later_staged_name():
    from raven.mcp.client import Connected

    reg = ToolRegistry()
    mgr = MCPConnectionManager(reg)
    live = MCPToolWrapper(_Session(_ok()), "other", _tool_def())
    live._name = "mcp_s_t1"  # another server already owns w1's staged name
    reg.register(live, origin=type(live.ref)(name="mcp_s_t1", server="other", tool="t"))
    renamed = mgr._free_name("s", "t1", set())  # what w1 becomes at commit
    assert renamed != "mcp_s_t1"

    async def fake(name, cfg, registry, stack, executor=None, http_auth=None):
        names = []
        for tool, forced in (("t1", "mcp_s_t1"), ("t2", renamed)):  # w2 staged as w1's new name
            td = _tool_def()
            td.name = tool
            w = MCPToolWrapper(_Session(_ok()), name, td)
            w._name = forced
            registry.register(w, origin=w.ref)
            names.append(forced)
        return Connected(
            names=names,
            session=_Session(_ok()),
            capabilities=SimpleNamespace(tools=object(), resources=None, prompts=None),
        )

    with patch("raven.mcp.manager.connect_mcp_server", new=fake):
        await mgr.connect("s", MCPServerConfig(command="x"))
        mine = reg.names_from("s")
        assert len(mine) == 2 and len(set(mine)) == 2
        assert {reg.get(n)._original_name for n in mine} == {"t1", "t2"}
        assert reg.get("mcp_s_t1") is live
        await mgr.aclose()


async def test_handshake_error_then_cancel_during_cleanup_still_resets_record():
    reg = ToolRegistry()
    mgr = MCPConnectionManager(reg)
    boom = asyncio.Event()

    async def fake(name, cfg, registry, stack, executor=None, http_auth=None):
        await boom.wait()
        raise RuntimeError("handshake failed")

    with patch("raven.mcp.manager.connect_mcp_server", new=fake):
        closing = asyncio.Event()

        async def slow_close(stack):
            closing.set()
            await asyncio.sleep(30)

        mgr._close_stack = slow_close
        attempt = asyncio.create_task(mgr.connect("srv", MCPServerConfig(command="x")))
        await asyncio.sleep(0.05)
        boom.set()
        await asyncio.wait_for(closing.wait(), timeout=5)  # ordinary error arrived first
        await mgr._lock.acquire()  # then lock contention + repeated cancels
        for _ in range(4):
            attempt.cancel()
            await asyncio.sleep(0)
        mgr._lock.release()
        with suppress(asyncio.CancelledError):
            await asyncio.wait_for(attempt, timeout=5)
        assert mgr.status()[0]["state"] != "connecting"


async def test_cancel_while_waiting_for_abort_lock_resets_record_and_propagates():
    reg = ToolRegistry()
    mgr = MCPConnectionManager(reg)
    boom = asyncio.Event()

    async def fake(name, cfg, registry, stack, executor=None, http_auth=None):
        await boom.wait()
        raise RuntimeError("handshake failed")

    with patch("raven.mcp.manager.connect_mcp_server", new=fake):
        attempt = asyncio.create_task(mgr.connect("srv", MCPServerConfig(command="x")))
        await asyncio.sleep(0.05)
        await mgr._lock.acquire()
        entered = asyncio.Event()
        real_abort = mgr._abort_attempt_resilient

        async def spy(*a):
            entered.set()  # failure handled, stack closed; next await is the lock wait
            return await real_abort(*a)

        mgr._abort_attempt_resilient = spy
        boom.set()
        await asyncio.wait_for(entered.wait(), timeout=5)
        await asyncio.sleep(0)  # let it park on the held lock
        attempt.cancel()
        await asyncio.sleep(0)
        mgr._lock.release()
        with pytest.raises(asyncio.CancelledError):
            await asyncio.wait_for(attempt, timeout=5)
        assert mgr.status()[0]["state"] == "error"  # reset ran


async def test_apply_config_survives_aclose_deadline_detach_mid_reload():
    reg = ToolRegistry()
    mgr = MCPConnectionManager(reg)
    fake, _ = _stub_connect([_Session(_ok()), _Session(_ok())])
    with (
        patch("raven.mcp.manager.connect_mcp_server", new=fake),
        patch("raven.mcp.manager._OWNER_TEARDOWN_TIMEOUT", 0.1),
    ):
        await mgr.apply_config({"a": MCPServerConfig(command="x"), "b": MCPServerConfig(command="x")})
        real = mgr._close_stack
        gate = asyncio.Event()

        async def slow(stack):
            gate.set()
            await asyncio.sleep(0.4)  # outlasts the shutdown deadline
            await real(stack)

        mgr._close_stack = slow
        reload = asyncio.create_task(mgr.apply_config({}))
        await asyncio.wait_for(gate.wait(), timeout=2)
        await mgr.aclose()  # lock held by reload -> deadline expires -> lockless detach
        await asyncio.wait_for(reload, timeout=5)  # must not KeyError
        assert not mgr._conns


async def _direct_wait(target: str, case: str):
    """aclose() with a scripted clock; returns timeouts of asyncio.wait calls whose set holds ``target``.

    target: "reconnect" or "owner". case: "positive", "expired" (budget gone
    before the site's left() read) or "between" (first left() read at the site
    is positive, every later read is expired).
    """
    mgr = MCPConnectionManager(ToolRegistry())
    fake, _ = _stub_connect([_Session(_ok())])
    release = asyncio.Event()

    async def stubborn():
        while not release.is_set():
            try:
                await release.wait()
            except asyncio.CancelledError:
                pass

    async def fake_owner(name, cfg, registry, stack, executor=None, http_auth=None):
        stack.push_async_callback(stubborn)  # keeps the owner alive through aclose()
        return await fake(name, cfg, registry, stack, executor, http_auth)

    seen: list = []
    with (
        patch("raven.mcp.manager.connect_mcp_server", new=fake_owner),
        patch("raven.mcp.manager._OWNER_TEARDOWN_TIMEOUT", 1.0),
    ):
        await mgr.connect("a", MCPServerConfig(command="x"))
        owner_task = next(iter(mgr._owners))
        sleeper = asyncio.create_task(asyncio.sleep(30))
        if target == "reconnect":
            mgr._reconnects["r"] = sleeper
        real_wait, base = asyncio.wait, 1000.0
        st = {"locks": 0, "mode": "live", "armed": 1 if target == "reconnect" else 2}

        def clock():  # scripts ONLY aclose()'s budget reads; the loop clock is untouched
            if st["mode"] == "armed":
                st["armed"] -= 1
                if st["armed"] == 0:
                    st["mode"] = "expired"
                return base
            return base + (5.0 if st["mode"] == "expired" else 0.0)

        async def spy(fs, *, timeout=None, **kw):
            fs = set(fs)
            if st["locks"] >= 2 and (sleeper if target == "reconnect" else owner_task) in fs:  # direct sites only
                seen.append(timeout)
            return await real_wait(fs, timeout=0.01, **kw)

        real_lock = mgr._lock_within

        async def lock_within(tm):
            ok = await real_lock(tm)
            st["locks"] += 1
            if st["locks"] == 2:  # the final lock wait precedes both direct wait sites
                st["mode"] = {"positive": "live", "expired": "expired", "between": "armed"}[case]
            return ok

        mgr._lock_within = lock_within
        try:
            with patch("raven.mcp.manager._budget_clock", new=clock), patch("raven.mcp.manager.asyncio.wait", new=spy):
                await mgr.aclose()
        finally:
            release.set()  # never leave the stubborn owner wedged, even on failure
        sleeper.cancel()
        mgr._reconnects.pop("r", None)
    return seen


@pytest.mark.parametrize("target", ["reconnect", "owner"])
async def test_aclose_direct_wait_positive_budget(target):
    seen = await _direct_wait(target, "positive")
    assert len(seen) == 1 and seen[0] > 0, seen


@pytest.mark.parametrize("target", ["reconnect", "owner"])
async def test_aclose_direct_wait_skipped_when_expired(target):
    assert await _direct_wait(target, "expired") == []


@pytest.mark.parametrize("target", ["reconnect", "owner"])
async def test_aclose_direct_wait_reads_budget_once(target):
    seen = await _direct_wait(target, "between")
    assert len(seen) == 1 and seen[0] > 0, seen  # a second read would be expired -> no wait / 0


async def test_explicit_connect_racing_aclose_publishes_nothing():
    mgr = MCPConnectionManager(ToolRegistry())
    fake, spawned = _stub_connect([_Session(_ok()), _Session(_ok())])
    events: list = []
    provided: list = []

    async def provider():
        provided.append(1)

    with (
        patch("raven.mcp.manager.connect_mcp_server", new=fake),
        patch("raven.mcp.manager._OWNER_TEARDOWN_TIMEOUT", 0.2),
    ):
        await mgr.connect("a", MCPServerConfig(command="x"))
        mgr.on_state_change = lambda s: events.append((mgr._closing, s["state"]))
        real, gate = mgr._close_stack, asyncio.Event()

        async def slow(stack):
            gate.set()
            await asyncio.sleep(0.5)  # teardown yields while aclose() starts
            await real(stack)

        mgr._close_stack = slow
        again = asyncio.create_task(mgr.connect("a", MCPServerConfig(command="y"), executor_provider=provider))
        await asyncio.wait_for(gate.wait(), timeout=2)
        await mgr.aclose()
        await asyncio.wait_for(again, timeout=5)
    assert not mgr._conns and not provided and len(spawned) == 1
    assert not [e for e in events if e[0] and e[1] == "connecting"], events


async def test_auto_reconnect_racing_aclose_publishes_nothing():
    mgr = MCPConnectionManager(ToolRegistry())
    fake, spawned = _stub_connect([_Session(CLOSED), _Session(_ok())])
    events: list = []
    provided: list = []

    async def provider():
        provided.append(1)

    with (
        patch("raven.mcp.manager.connect_mcp_server", new=fake),
        patch("raven.mcp.manager._OWNER_TEARDOWN_TIMEOUT", 0.2),
    ):
        await mgr.connect("srv", MCPServerConfig(command="x"), executor_provider=provider)
        assert provided == [1]  # setup used the provider
        provided.clear()
        mgr.on_state_change = lambda s: events.append((mgr._closing, s["state"]))
        real, gate = mgr._close_stack, asyncio.Event()

        async def slow(stack):
            gate.set()
            await asyncio.sleep(0.5)  # auto-reconnect parked in _begin_connect_locked teardown
            await real(stack)

        mgr._close_stack = slow
        call = asyncio.create_task(mgr._conns["srv"].stack and _call_tool(mgr))
        await asyncio.wait_for(gate.wait(), timeout=2)
        await mgr.aclose()
        result = await asyncio.wait_for(call, timeout=5)
        assert not result.ok, result  # dead/closing server -> failed tool result
    assert not mgr._conns and not provided and len(spawned) == 1
    assert not [e for e in events if e[0] and e[1] == "connecting"], events


async def _call_tool(mgr):
    reg = mgr._registry
    return await reg.get("mcp_srv_t").execute()


async def test_queued_attempt_does_not_start_executor_after_closing():
    mgr = MCPConnectionManager(ToolRegistry())
    calls: list = []
    first_in = asyncio.Event()
    fail = asyncio.Event()

    async def real():
        calls.append(1)
        first_in.set()
        await fail.wait()
        raise RuntimeError("boom")

    shared = mgr._shared_executor_provider(real)
    t1 = asyncio.create_task(shared())
    await first_in.wait()
    t2 = asyncio.create_task(shared())  # queued on the provider lock
    await asyncio.sleep(0)
    mgr._closing = True
    fail.set()
    with pytest.raises(RuntimeError):
        await t1
    assert await t2 is None
    assert calls == [1]


async def test_reload_with_new_servers_during_aclose_leaves_nothing_behind():
    reg = ToolRegistry()
    mgr = MCPConnectionManager(reg)
    fake, spawned = _stub_connect([_Session(_ok()), _Session(_ok())])
    provided: list = []
    events: list = []
    mgr.on_state_change = lambda snap: events.append((mgr._closing, snap["state"]))

    async def provider():
        provided.append(1)

    with (
        patch("raven.mcp.manager.connect_mcp_server", new=fake),
        patch("raven.mcp.manager._OWNER_TEARDOWN_TIMEOUT", 0.1),
    ):
        await mgr.apply_config({"a": MCPServerConfig(command="x")})
        real = mgr._close_stack
        gate = asyncio.Event()

        async def slow(stack):
            gate.set()
            await asyncio.sleep(0.4)
            await real(stack)

        mgr._close_stack = slow
        reload = asyncio.create_task(mgr.apply_config({"b": MCPServerConfig(command="x")}, executor_provider=provider))
        await asyncio.wait_for(gate.wait(), timeout=2)
        await mgr.aclose()
        await asyncio.wait_for(reload, timeout=5)  # no KeyError
        late = await mgr.apply_config({"c": MCPServerConfig(command="x")}, executor_provider=provider)
        assert late.reloaded == 0
        assert not mgr._conns and not provided and len(spawned) == 1
        assert not [e for e in events if e[0] and e[1] == "connecting"], events


async def test_commit_connect_racing_aclose_publishes_nothing():
    reg = ToolRegistry()
    mgr = MCPConnectionManager(reg)
    fake, spawned = _stub_connect([_Session(_ok())])
    events: list = []
    mgr.on_state_change = lambda snap: events.append((mgr._closing, snap["state"]))

    real_commit = mgr._commit_connect
    at_commit = asyncio.Event()
    proceed = asyncio.Event()

    async def gated_commit(*args, **kwargs):
        at_commit.set()
        await proceed.wait()
        return await real_commit(*args, **kwargs)

    mgr._commit_connect = gated_commit

    with patch("raven.mcp.manager.connect_mcp_server", new=fake):
        connect_task = asyncio.create_task(mgr.connect("srv", MCPServerConfig(command="x")))
        await asyncio.wait_for(at_commit.wait(), timeout=2)
        mgr._closing = True
        proceed.set()
        await asyncio.wait_for(connect_task, timeout=2)
        await mgr.aclose()

    assert len(spawned) == 1
    assert reg.names_from("srv") == []
    assert not mgr._conns
    assert not [e for e in events if e[0] and e[1] == "connected"], events


async def test_wrapper_without_reconnect_keeps_old_behaviour():
    w = MCPToolWrapper(_Session(CLOSED), "s", _tool_def())
    out = await w.execute()
    assert not out.ok and "failed" in out.model_text


class _MetaSession:
    """Minimal resources/prompts session with optional EOF or failing calls."""

    def __init__(self, *, dead=False, fail=None, resources=(), templates=(), prompts=()) -> None:
        if dead:
            self._dispatcher = SimpleNamespace(_closed=True)
        self._fail = fail
        self._resources = list(resources)
        self._templates = list(templates)
        self._prompts = list(prompts)
        self.calls: list[str] = []

    async def list_resources(self, params=None):
        self.calls.append("list_resources")
        if self._fail is not None:
            raise self._fail
        return types.ListResourcesResult(resources=self._resources)

    async def list_resource_templates(self, params=None):
        self.calls.append("list_resource_templates")
        if self._fail is not None:
            raise self._fail
        return types.ListResourceTemplatesResult(resource_templates=self._templates)

    async def list_prompts(self, params=None):
        self.calls.append("list_prompts")
        if self._fail is not None:
            raise self._fail
        return types.ListPromptsResult(prompts=self._prompts)


async def test_resource_meta_tool_reconnects_dead_local_stdio_session():
    dead = _MetaSession(dead=True)
    fresh = _MetaSession(resources=[types.Resource(uri="file:///x", name="x", mime_type="text/plain")])
    caps = SimpleNamespace(tools=object(), resources=object(), prompts=None)
    async with _up([dead, fresh], capabilities=caps) as (reg, mgr, spawned):
        rows = json.loads(await ListMcpResourcesTool(mgr).execute(server="srv"))
        assert rows[0]["server"] == "srv" and rows[0]["uri"] == "file:///x"
        assert dead.calls == [] and fresh.calls == ["list_resources"]
        assert len(spawned) == 2
        assert mgr.status()[0]["state"] == "connected"


async def test_resource_meta_tool_midcall_error_reconnects_without_replay():
    first = _MetaSession(fail=CLOSED)
    fresh = _MetaSession(resources=[types.Resource(uri="file:///x", name="x", mime_type="text/plain")])
    caps = SimpleNamespace(tools=object(), resources=object(), prompts=None)
    async with _up([first, fresh], capabilities=caps) as (reg, mgr, spawned):
        out = await ListMcpResourcesTool(mgr).execute(server="srv")
        assert "failed" in out
        assert first.calls == ["list_resources"] and fresh.calls == []
        assert len(spawned) == 2
        rows = json.loads(await ListMcpResourcesTool(mgr).execute(server="srv"))
        assert rows[0]["uri"] == "file:///x"
        assert fresh.calls == ["list_resources"]


async def test_prompt_meta_tool_reconnects_dead_local_stdio_session():
    dead = _MetaSession(dead=True)
    fresh = _MetaSession(prompts=[types.Prompt(name="p")])
    caps = SimpleNamespace(tools=object(), resources=None, prompts=object())
    async with _up([dead, fresh], capabilities=caps) as (reg, mgr, spawned):
        rows = json.loads(await ListMcpPromptsTool(mgr).execute(server="srv"))
        assert rows[0]["server"] == "srv" and rows[0]["name"] == "p"
        assert dead.calls == [] and fresh.calls == ["list_prompts"]
        assert len(spawned) == 2
        assert mgr.status()[0]["state"] == "connected"


_SERVER = textwrap.dedent(
    """
    import os
    from mcp.server.mcpserver import MCPServer
    s = MCPServer("dummy")

    @s.tool()
    def pid() -> str:
        return str(os.getpid())

    s.run("stdio")
    """
)


def _pid_alive(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    return True


async def test_real_stdio_child_killed_is_respawned(tmp_path):
    script = tmp_path / "srv.py"
    script.write_text(_SERVER)
    reg = ToolRegistry()
    mgr = MCPConnectionManager(reg)
    try:
        await mgr.apply_config({"dummy": MCPServerConfig(command=sys.executable, args=[str(script)])})
        assert mgr.status()[0]["state"] == "connected", mgr.status()
        wrapper = reg.get("mcp_dummy_pid")
        first = int(await wrapper.execute())
        original = mgr.session_of("dummy")
        os.kill(first, 9)
        with anyio.fail_after(5):
            while not _session_transport_dead(original):
                await asyncio.sleep(0.01)
        second = int(await wrapper.execute())
        assert second != first
        assert mgr.status()[0]["state"] == "connected"
        if sys.platform == "win32":
            import _winapi

            handle = _winapi.OpenProcess(0x00100000, False, second)
            try:
                assert _winapi.WaitForSingleObject(handle, 0) == _winapi.WAIT_TIMEOUT
                await mgr.aclose()
                assert _winapi.WaitForSingleObject(handle, 0) == _winapi.WAIT_OBJECT_0
            finally:
                _winapi.CloseHandle(handle)
        else:
            assert _pid_alive(second)
            await mgr.aclose()
            with anyio.fail_after(5):
                while _pid_alive(second):
                    await asyncio.sleep(0.01)
    finally:
        await mgr.aclose()


class _CancelSession:
    def __init__(self) -> None:
        self.calls = 0

    async def call_tool(self, name, arguments):
        self.calls += 1
        raise asyncio.CancelledError


async def test_definition_change_replaces_wrapper_and_turn_scope_defers_it():
    sessions = [_Session(CLOSED), _Session(_ok())]
    defs = [_tool_def(description="v1"), _tool_def(description="v2")]
    spawned: list = []

    async def fake(name, cfg, registry, stack, executor=None, http_auth=None):
        idx = len(spawned)
        session = sessions[idx]
        spawned.append(session)
        wrapper = MCPToolWrapper(session, name, defs[idx], taken=registry)
        registry.register(wrapper, origin=wrapper.ref)
        caps = SimpleNamespace(tools=object(), resources=None, prompts=None)
        return Connected(names=[wrapper.name], session=session, capabilities=caps)

    reg = ToolRegistry()
    mgr = MCPConnectionManager(reg)
    with patch("raven.mcp.manager.connect_mcp_server", new=fake):
        try:
            await mgr.apply_config({"srv": MCPServerConfig(command="x")})
            original = reg.get("mcp_srv_t")
            assert original is not None and original.description == "v1"
            with reg.turn_scope():
                failed = await reg.execute("mcp_srv_t", {})
                assert "not replayed" in str(failed)
                replacement = reg.get("mcp_srv_t")
                assert replacement is not None and replacement is not original
                assert replacement.description == "v2"
                assert "not available" in await reg.execute("mcp_srv_t", {})
            assert reg.get("mcp_srv_t") is replacement
            assert replacement is not None
            assert await replacement.execute() == "fresh"
            assert len(spawned) == 2
        finally:
            await mgr.aclose()


async def test_precall_reconnect_failure_returns_connection_lost_and_marks_error():
    dead = _Session(CLOSED)
    dead._dispatcher = SimpleNamespace(_closed=True)
    fake, spawned = _stub_connect([dead])
    attempts = 0

    async def flaky(name, cfg, registry, stack, executor=None, http_auth=None):
        nonlocal attempts
        attempts += 1
        if attempts == 1:
            return await fake(name, cfg, registry, stack, executor, http_auth)
        raise SandboxInitError("reconnect refused")

    reg = ToolRegistry()
    mgr = MCPConnectionManager(reg)
    with patch("raven.mcp.manager.connect_mcp_server", new=flaky):
        try:
            await mgr.apply_config({"srv": MCPServerConfig(command="x")})
            out = await reg.get("mcp_srv_t").execute()
            assert not out.ok
            assert "connection lost" in out.model_text and "reconnect failed" in out.model_text
            assert dead.calls == 0
            assert len(spawned) == 1
            assert mgr.status()[0]["state"] == "error"
            await asyncio.sleep(0)
            assert not mgr._reconnects
        finally:
            await mgr.aclose()


async def test_sdk_cancelled_call_returns_cancelled_result():
    session = _CancelSession()
    out = await MCPToolWrapper(session, "s", _tool_def()).execute()
    assert not out.ok
    assert "cancelled" in out.model_text
    assert session.calls == 1


async def test_external_cancellation_propagates_from_tool_call():
    entered = asyncio.Event()

    class _HangSession:
        async def call_tool(self, name, arguments):
            entered.set()
            await asyncio.Event().wait()

    wrapper = MCPToolWrapper(_HangSession(), "s", _tool_def())
    task = asyncio.create_task(wrapper.execute())
    await asyncio.wait_for(entered.wait(), timeout=2)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task


async def test_resource_template_meta_tool_midcall_error_reconnects_without_replay():
    first = _MetaSession(fail=CLOSED)
    tpl = types.ResourceTemplate(uri_template="file:///x/{id}", name="x")
    fresh = _MetaSession(templates=[tpl])
    caps = SimpleNamespace(tools=object(), resources=object(), prompts=None)
    async with _up([first, fresh], capabilities=caps) as (_reg, mgr, spawned):
        out = await ListMcpResourceTemplatesTool(mgr).execute(server="srv")
        assert "failed" in out and "srv" in out
        assert first.calls == ["list_resource_templates"] and fresh.calls == []
        assert len(spawned) == 2
        rows = json.loads(await ListMcpResourceTemplatesTool(mgr).execute(server="srv"))
        assert rows[0]["uriTemplate"] == "file:///x/{id}"
        assert fresh.calls == ["list_resource_templates"]


async def test_owned_stack_aclose_timeout_cancels_wedged_owner():
    release = asyncio.Event()

    async def stubborn():
        while not release.is_set():
            try:
                await release.wait()
            except asyncio.CancelledError:
                pass

    ready = asyncio.get_running_loop().create_future()
    ready.set_result(None)
    task = asyncio.create_task(stubborn())
    stack = _OwnedStack(asyncio.Event(), task, ready)
    try:
        with patch("raven.mcp.manager._OWNER_TEARDOWN_TIMEOUT", 0.01):
            await asyncio.wait_for(stack.aclose(), timeout=1)
        assert not task.done()
    finally:
        release.set()
        await asyncio.wait_for(task, timeout=1)


async def test_staged_registry_disambiguates_colliding_tool_names():
    @asynccontextmanager
    async def fake_connection(cfg, transport_type, executor, http_auth=None):
        handshake = SimpleNamespace(capabilities=SimpleNamespace(tools=object(), resources=None, prompts=None))
        yield object(), handshake, [_tool_def(name="a.b"), _tool_def(name="a/b")]

    staged = _StagedTools(ToolRegistry(), "srv")
    async with AsyncExitStack() as stack:
        with patch("raven.mcp.client._mcp_server_connection", new=fake_connection):
            connected = await connect_mcp_server("srv", MCPServerConfig(command="x"), staged, stack)
    assert len(connected.names) == 2
    assert len(set(connected.names)) == 2
    assert set(staged.tools) == set(connected.names)


async def test_staged_registry_unregisters_earlier_tools_when_later_registration_fails():
    @asynccontextmanager
    async def fake_connection(cfg, transport_type, executor, http_auth=None):
        handshake = SimpleNamespace(capabilities=SimpleNamespace(tools=object(), resources=None, prompts=None))
        yield object(), handshake, [_tool_def(name="ok"), _tool_def(name="bad", description=123)]

    staged = _StagedTools(ToolRegistry(), "srv")
    async with AsyncExitStack() as stack:
        with patch("raven.mcp.client._mcp_server_connection", new=fake_connection):
            with pytest.raises(ToolAdmissionError):
                await connect_mcp_server("srv", MCPServerConfig(command="x"), staged, stack)
    assert staged.tools == {}


async def test_session_for_call_returns_none_for_missing_or_detached_server():
    async with _up([_Session(_ok())]) as (_reg, mgr, _spawned):
        assert await mgr.session_for_call("missing") is None
        await mgr.disconnect("srv")
        assert await mgr.session_for_call("srv") is None


async def test_note_transport_error_ignores_non_transport_errors_and_stale_sessions():
    async with _up([_Session(_ok()), _Session(_ok())]) as (reg, mgr, spawned):
        session = mgr.session_of("srv")
        await mgr.note_transport_error("srv", session, ValueError("application error"))
        await mgr.note_transport_error("srv", _Session(_ok()), CLOSED)
        await mgr.note_transport_error("missing", None, CLOSED)
        assert len(spawned) == 1
        assert mgr.status()[0]["state"] == "connected"
        await mgr.disconnect("srv")
        await mgr.note_transport_error("srv", session, CLOSED)
        assert len(spawned) == 1
        assert not reg.names_from("srv")


async def test_reconnect_after_transport_error_returns_none_when_no_reconnect_is_active():
    first = _Session(CLOSED)
    async with _up([first]) as (reg, mgr, spawned):
        out = await reg.get("mcp_srv_t").execute()
        assert not out.ok
        assert mgr.status()[0]["state"] == "error"
        conn = mgr._conns["srv"]
        result = await mgr.reconnect_after_transport_error(
            "srv", first, "already failed", expected=(conn, conn.recovery_epoch, conn.fingerprint)
        )
        assert result is None
        assert len(spawned) == 1


async def test_reconnect_after_transport_error_returns_none_when_reconnect_task_raises():
    first = _Session(CLOSED)
    async with _up([first, _Session(_ok())]) as (reg, mgr, spawned):

        async def failing_reconnect(*args, **kwargs):
            raise RuntimeError("reconnect task exploded")

        mgr._reconnect = failing_reconnect
        out = await reg.get("mcp_srv_t").execute()
        assert not out.ok and "connection lost" in out.model_text
        assert len(spawned) == 1
        await asyncio.sleep(0)
        assert not mgr._reconnects


async def test_session_dead_ignores_missing_or_stale_session():
    async with _up([_Session(_ok())]) as (reg, mgr, _spawned):
        session = mgr.session_of("srv")
        await mgr.session_dead("missing", session, "gone")
        await mgr.session_dead("srv", object(), "gone")
        assert mgr.status()[0]["state"] == "connected"
        assert reg.names_from("srv") == ["mcp_srv_t"]
        await mgr.disconnect("srv")
        await mgr.session_dead("srv", session, "gone")
        assert mgr.status()[0]["state"] == "disconnected"


async def test_apply_config_removal_waits_for_pending_reconnect():
    reg = ToolRegistry()
    mgr = MCPConnectionManager(reg)
    entered = asyncio.Event()
    cancelled = asyncio.Event()
    release = asyncio.Event()
    starts = 0
    first, second = _Session(CLOSED), _Session(CLOSED)
    fake, spawned = _stub_connect([first, second])

    async def executor_provider():
        nonlocal starts
        starts += 1
        if starts == 2:
            entered.set()
            try:
                await release.wait()
            except asyncio.CancelledError:
                cancelled.set()
                raise
        return None

    with patch("raven.mcp.manager.connect_mcp_server", new=fake):
        try:
            await mgr.connect("srv", MCPServerConfig(command="x"), executor_provider=executor_provider)
            call = asyncio.create_task(reg.get("mcp_srv_t").execute())
            await asyncio.wait_for(entered.wait(), timeout=2)
            report = await mgr.apply_config({})
            result = await asyncio.wait_for(call, timeout=2)
            assert report.reloaded == 1
            assert not result.ok
            assert cancelled.is_set()
            assert mgr.status() == []
            assert not reg.names_from("srv")
            assert spawned == [first]
            await asyncio.sleep(0)
            assert not mgr._reconnects
        finally:
            release.set()
            await mgr.aclose()


async def test_connect_waits_for_existing_reconnect_task():
    reg = ToolRegistry()
    mgr = MCPConnectionManager(reg)
    fake, spawned = _stub_connect([_Session(_ok()), _Session(_ok())])
    with patch("raven.mcp.manager.connect_mcp_server", new=fake):
        lingering = None
        try:
            await mgr.connect("srv", MCPServerConfig(command="x"))
            lingering = asyncio.create_task(asyncio.Event().wait())
            mgr._reconnects["srv"] = lingering
            snap = await mgr.connect("srv", MCPServerConfig(command="y"))
            assert snap["state"] == "connected"
            assert len(spawned) == 2
        finally:
            if lingering is not None:
                lingering.cancel()
                with suppress(asyncio.CancelledError):
                    await lingering
            mgr._reconnects.pop("srv", None)
            await mgr.aclose()


async def test_run_connect_discards_transient_record_when_closing_before_handshake():
    mgr = MCPConnectionManager(ToolRegistry())
    cfg = MCPServerConfig(command="x")
    async with mgr._lock:
        begun = await mgr._begin_connect_locked("srv", cfg)
    assert begun is not None
    conn, epoch = begun
    mgr._closing = True
    try:
        snap = await mgr._run_connect(conn, epoch, None)
        assert "srv" not in mgr._conns
        assert snap["name"] == "srv"
        assert snap["state"] == "connecting"
    finally:
        await mgr.aclose()


async def test_connect_discards_record_when_closing_during_executor_provider():
    mgr = MCPConnectionManager(ToolRegistry())

    async def provider():
        mgr._closing = True
        return None

    try:
        snap = await mgr.connect("srv", MCPServerConfig(command="x"), executor_provider=provider)
        assert snap["name"] == "srv"
        assert snap["state"] == "connecting"
        assert "srv" not in mgr._conns
        assert mgr.status() == []
    finally:
        await mgr.aclose()


async def test_auto_reconnect_rejects_non_local_stdio_executor():
    reg = ToolRegistry()
    mgr = MCPConnectionManager(reg)
    dead = _Session(CLOSED)
    dead._dispatcher = SimpleNamespace(_closed=True)
    calls = 0

    async def provider():
        nonlocal calls
        calls += 1
        if calls == 2:
            return SimpleNamespace(is_sandboxed=True, supports_process_spawning=False)
        return None

    fake, spawned = _stub_connect([dead])
    with patch("raven.mcp.manager.connect_mcp_server", new=fake):
        try:
            await mgr.connect("srv", MCPServerConfig(command="x"), executor_provider=provider)
            out = await reg.get("mcp_srv_t").execute()
            assert not out.ok
            assert "connection lost" in out.model_text
            assert len(spawned) == 1
            assert mgr.status()[0]["state"] == "error"
        finally:
            await mgr.aclose()


async def test_connect_aborts_when_superseded_while_resolving_auth():
    reg = ToolRegistry()
    mgr = MCPConnectionManager(reg)

    async def supersede(conn, *, interactive=False):
        conn.epoch = object()
        return None

    mgr._auth_for = supersede
    try:
        snap = await mgr.connect("srv", MCPServerConfig(command="x"))
        assert snap["name"] == "srv"
        assert snap["state"] == "connecting"
        assert not reg.names_from("srv")
        assert "srv" in mgr._conns
    finally:
        await mgr.aclose()


async def test_auto_reconnect_aborts_if_server_disabled_during_attempt():
    reg = ToolRegistry()
    mgr = MCPConnectionManager(reg)
    dead = _Session(CLOSED)
    dead._dispatcher = SimpleNamespace(_closed=True)
    calls = 0

    async def provider():
        nonlocal calls
        calls += 1
        if calls == 2:
            mgr._conns["srv"].set_config(MCPServerConfig(command="x", enabled=False))
        return None

    fake, spawned = _stub_connect([dead])
    with patch("raven.mcp.manager.connect_mcp_server", new=fake):
        try:
            await mgr.connect("srv", MCPServerConfig(command="x"), executor_provider=provider)
            out = await reg.get("mcp_srv_t").execute()
            assert not out.ok
            assert "connection lost" in out.model_text
            assert len(spawned) == 1
        finally:
            await mgr.aclose()


async def test_commit_keeps_connection_when_post_connect_raises():
    reg = ToolRegistry()

    def fail_post_connect():
        raise RuntimeError("post_connect failed")

    mgr = MCPConnectionManager(reg, post_connect=fail_post_connect)
    fake, _ = _stub_connect([_Session(_ok())])
    with patch("raven.mcp.manager.connect_mcp_server", new=fake):
        try:
            with pytest.raises(RuntimeError, match="post_connect failed"):
                await mgr.connect("srv", MCPServerConfig(command="x"))
            assert mgr.status()[0]["state"] == "connected"
            assert reg.names_from("srv") == ["mcp_srv_t"]
        finally:
            await mgr.aclose()


async def test_commit_withdraws_stale_server_tools_and_skips_unstaged_names():
    reg = ToolRegistry()
    mgr = MCPConnectionManager(reg)
    old = MCPToolWrapper(_Session(_ok()), "srv", _tool_def(name="old"))
    reg.register(old, origin=old.ref)
    cfg = MCPServerConfig(command="x")
    conn = MCPConnection(name="srv", config=cfg)
    epoch = object()
    conn.epoch = epoch
    conn.recovery_epoch = epoch
    conn.state = "connecting"
    mgr._conns["srv"] = conn
    staged = _StagedTools(reg, "srv")
    new = MCPToolWrapper(_Session(_ok()), "srv", _tool_def(name="new"), taken=staged)
    staged.register(new, origin=new.ref)
    ready = asyncio.get_running_loop().create_future()
    result = Connected(
        names=[new.name, "mcp_srv_phantom"],
        session=new._session,
        capabilities=SimpleNamespace(tools=object(), resources=None, prompts=None),
    )
    ready.set_result(result)
    task = asyncio.create_task(asyncio.sleep(0))
    await task
    stack = _OwnedStack(asyncio.Event(), task, ready, staged)
    try:
        snap = await mgr._commit_connect(conn, epoch, stack, result, False, None)
        assert snap["state"] == "connected"
        assert reg.get(old.name) is None
        assert reg.names_from("srv") == [new.name]
        assert reg.get("mcp_srv_phantom") is None
    finally:
        await mgr.aclose()


def test_free_name_skips_disambiguated_name_already_claimed():
    mgr = MCPConnectionManager(ToolRegistry())
    suffixed = tool_name("srv", "t", taken={"mcp_srv_t"})
    free = mgr._free_name("srv", "t", {"mcp_srv_t", suffixed})
    assert free == f"{suffixed}_2"


async def test_disconnect_unknown_server_is_noop():
    mgr = MCPConnectionManager(ToolRegistry())
    try:
        await mgr.disconnect("missing")
        assert mgr.status() == []
    finally:
        await mgr.aclose()


async def test_close_stack_logs_teardown_failure():
    from loguru import logger

    class _BadStack:
        async def aclose(self):
            raise RuntimeError("teardown failed")

    logs: list[str] = []
    sink = logger.add(lambda m: logs.append(str(m)), level="WARNING")
    try:
        await MCPConnectionManager._close_stack(_BadStack())
    finally:
        logger.remove(sink)
    assert any("teardown failed" in line for line in logs)


async def test_connect_after_closing_returns_disconnected_snapshot():
    mgr = MCPConnectionManager(ToolRegistry())
    await mgr._lock.acquire()
    task = asyncio.create_task(mgr.connect("srv", MCPServerConfig(command="x")))
    try:
        await asyncio.sleep(0)
        mgr._closing = True
        mgr._lock.release()
        snap = await asyncio.wait_for(task, timeout=2)
        assert snap == {"name": "srv", "state": "disconnected"}
        assert mgr.status() == []
    finally:
        if mgr._lock.locked():
            mgr._lock.release()
        if not task.done():
            task.cancel()
            with suppress(asyncio.CancelledError):
                await task
        await mgr.aclose()
