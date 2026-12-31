"""Exercise local gateway lifetimes and private OpenCode launches with synthetic processes."""

import asyncio
import json
import socket
import sys
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest

from raven.acp_client import gateway_runtime
from raven.acp_client.model_gateway import LocalModelGateway
from raven.acp_client.pool import AcpConnectionPool
from raven.acp_client.protocol import AcpConnectionError
from raven.agent.subagent.backends.gateway_host import gateway_menu, local_binding
from raven.agent.subagent.backends.model_reuse import ModelReuseError
from raven.providers.model_gateway.grants import prepare_grant
from raven.providers.model_gateway.transport import UpstreamError
from raven.utils.gateway_opencode import AUTH_VARIABLE
from raven.utils.model_gateway import ContractError, Device, GrantTarget
from tests.test_model_gateway_host import _host

pytestmark = pytest.mark.skipif(sys.platform not in ("linux", "darwin"), reason="POSIX local gateway")


@pytest.mark.parametrize("orderly", [False, True])
def test_gateway_cannot_outlive_its_temporary_loop(tmp_path, monkeypatch, orderly):
    _, row, *_ = _host(tmp_path, monkeypatch)
    pool = AcpConnectionPool()

    async def work():
        runtime = (await local_binding(row, pool)).runtime
        assert (await local_binding(row, pool)).runtime is runtime
        await runtime._gateway.start()
        return runtime, runtime._gateway._listener

    if orderly:
        runtime, listener = asyncio.run(work())
        assert runtime._closed
    else:
        loop = asyncio.new_event_loop()
        try:
            runtime, listener = loop.run_until_complete(work())
            assert listener.getsockopt(socket.SOL_SOCKET, socket.SO_ACCEPTCONN)
        finally:
            loop.close()
        pool._reap_gone_loops()
    assert listener.fileno() == -1
    assert runtime._closed and not pool.model_gateways
    asyncio.run(pool.close_all())


async def test_pool_shutdown_closes_a_gateway_owned_by_another_running_loop(tmp_path, monkeypatch):
    _, row, *_ = _host(tmp_path, monkeypatch)
    pool = AcpConnectionPool()
    caller = asyncio.get_running_loop()
    ready = caller.create_future()

    async def worker():
        runtime = (await local_binding(row, pool)).runtime
        await runtime._gateway.start()
        stop = asyncio.Event()
        loop = asyncio.get_running_loop()
        caller.call_soon_threadsafe(ready.set_result, (runtime, loop, stop))
        await stop.wait()

    task = asyncio.create_task(asyncio.to_thread(asyncio.run, worker()))
    runtime, owner, stop = await asyncio.wait_for(ready, 5)
    try:
        await pool.close_all()
        assert not pool.model_gateways and runtime._closed
    finally:
        owner.call_soon_threadsafe(stop.set)
        await task


async def test_local_provider_status_is_queryable_without_using_node_replay(tmp_path, monkeypatch):
    host, row, keys, plan = _host(tmp_path, monkeypatch)
    pool = AcpConnectionPool()
    try:
        runtime = (await local_binding(row, pool)).runtime
        grant = prepare_grant(
            keys, plan, config=host, subject="owner", device=plan.device, dispatch_id="attempt", task="opencode"
        )
        runtime.store.install(grant)
        monkeypatch.setattr("raven.providers.model_gateway.transport.approve_endpoint", AsyncMock(side_effect=OSError))
        attempt = await runtime._transport(grant.grant, {"model": plan.wire_model})
        with pytest.raises(UpstreamError, match="upstream_unavailable"):
            await anext(attempt.chunks)
        assert runtime.store.usage[0].upstream_unreachable
        assert gateway_menu(row, host)["gateway_status"]["upstream"] == "unreachable"
        for state in ["cancelled", "failed", "completed"]:
            runtime._observe(grant.grant, state, state, None)
            expected = "reachable" if state == "completed" else "unknown"
            assert gateway_menu(row, host)["gateway_status"]["upstream"] == expected
        keys.rotate("test-key")
        assert gateway_menu(row, host)["gateway_status"]["upstream"] == "unknown"
        assert keys.usage_pull(plan.device).after == 0
    finally:
        await pool.close_all()


@pytest.fixture
async def launch(tmp_path, monkeypatch):
    _, row, keys, plan = _host(tmp_path, monkeypatch)
    pool = AcpConnectionPool()
    binding = await local_binding(row, pool)
    monkeypatch.setattr(gateway_runtime.leftovers, "sweep_before_first_launch", AsyncMock())
    monkeypatch.setattr(gateway_runtime.leftovers, "bind_to_host", lambda argv, *_: argv)
    monkeypatch.setattr(gateway_runtime.leftovers, "record", Mock())
    monkeypatch.setattr(gateway_runtime.leftovers, "forget", Mock())
    monkeypatch.setattr(gateway_runtime, "approve_endpoint", AsyncMock())
    monkeypatch.setattr("raven.acp_client.client._end", AsyncMock())
    check = SimpleNamespace(
        returncode=0, communicate=AsyncMock(return_value=(plan.build.encode(), b"")), kill=Mock(), wait=AsyncMock()
    )
    agent = SimpleNamespace(pid=1234, returncode=0, stdout=asyncio.StreamReader(), stderr=asyncio.StreamReader())
    exec_agent = AsyncMock(side_effect=[check, agent])
    monkeypatch.setattr(asyncio, "create_subprocess_exec", exec_agent)
    try:
        yield binding, keys, plan, check, agent, exec_agent
    finally:
        await pool.close_all()


@pytest.mark.parametrize("failure", ["none", "mismatch", "eof", "interrupted"])
async def test_private_launch_cleanup_and_redaction(launch, tmp_path, failure):
    binding, keys, plan, _, agent, spawn = launch
    prepared = await binding.prepare({}, str(tmp_path))
    endpoint = await prepared.spawn()
    env = spawn.await_args.kwargs["env"]
    home = Path(env["HOME"])
    try:
        assert home.is_dir() and home != tmp_path
        token = env[AUTH_VARIABLE].encode()
        assert token and token not in env["OPENCODE_CONFIG_CONTENT"].encode()
        assert json.loads(env["OPENCODE_CONFIG_CONTENT"])["model"] == prepared.launch.models[0]
        assert endpoint.gateway_active()
        bad = failure == "mismatch"
        handshake = {"agentCapabilities": {"loadSession": True}, "agentInfo": {"version": "old" if bad else plan.build}}
        if bad:
            with pytest.raises(AcpConnectionError, match="verified"):
                endpoint.verify_gateway_build(handshake)
        else:
            endpoint.verify_gateway_build(handshake)
            assert endpoint.gateway_sessions == {}
            for pipe in (agent.stdout, agent.stderr):
                pipe.feed_data(token + b"\n")
            assert await endpoint.readline() == await endpoint.readerr() == b"<redacted>\n"
            if failure == "eof":
                agent.stdout.feed_eof()
                assert await endpoint.readline() == b""
            elif failure == "interrupted":
                agent.stdout.set_exception(OSError())
                with pytest.raises(OSError):
                    await endpoint.readline()
            else:
                await endpoint.end()
        assert not endpoint.gateway_active()
        assert len(keys.audit()) == 2
    finally:
        endpoint.release()
    assert not home.exists()


@pytest.mark.parametrize("failure", ["workspace", "version", "timeout", "rotate", "spawn"])
async def test_failed_launch_leaves_no_live_credential(launch, tmp_path, failure):
    binding, keys, plan, check, _, spawn = launch
    prepared = await binding.prepare({}, str(tmp_path))
    if failure == "workspace":
        with pytest.raises(ModelReuseError):
            await replace(prepared, cwd=str(tmp_path / "missing")).spawn()
        spawn.assert_not_awaited()
        return
    if failure == "version":
        check.communicate.return_value = (b"unexpected", b"")
    elif failure == "timeout":
        check.returncode = None
        check.communicate.side_effect = TimeoutError
    elif failure == "rotate":
        keys.rotate("test-key")
    else:
        spawn.side_effect = [check, OSError()]
    with pytest.raises(
        {"version": AcpConnectionError, "timeout": TimeoutError, "rotate": ContractError, "spawn": OSError}[failure]
    ):
        await prepared.spawn()
    assert not Path(spawn.await_args.kwargs["env"]["HOME"]).exists()
    if failure == "timeout":
        check.kill.assert_called_once()
        check.wait.assert_awaited_once()
    if failure == "spawn":
        event = keys.audit()[-1]
        target = GrantTarget(plan.device, event.dispatch_id, event.grant_id)
        assert not binding.runtime.store.resolve(target)
    else:
        assert not any(event.action == "issue" for event in keys.audit())


async def test_standalone_gateway_rejects_wrong_device_and_launcher(launch, tmp_path):
    binding, keys, plan, *_ = launch
    with pytest.raises(ContractError, match="device_mismatch"):
        LocalModelGateway(Device("authority", "remote", "lab"), keys)
    gateway = LocalModelGateway(plan.device, keys)
    create = gateway.opencode
    args = (binding.row, binding.ref, binding.config, binding.policy)
    try:
        with pytest.raises(ContractError, match="unsupported_build"):
            create(*args, subject="owner", executable=Path("opencode"))
        with pytest.raises(ContractError, match="device_mismatch"):
            create(
                binding.row.model_copy(update={"machine": "lab"}),
                *args[1:],
                subject="owner",
                executable=binding.executable,
            )
        backend = create(*args, subject="owner", executable=binding.executable)
        launch, options = await backend._model_options(None, {}, tmp_path, str(tmp_path))
        assert callable(options["launcher"]) and launch.models[0].endswith("/demo")
    finally:
        await gateway.close()
    with pytest.raises(ContractError, match="gateway_unavailable"):
        await backend._model_options(None, {}, tmp_path, str(tmp_path))


def test_shutdown_on_other_loop_releases_stopped_listener_before_reuse(tmp_path, monkeypatch):
    _, row, *_ = _host(tmp_path, monkeypatch)
    pool = AcpConnectionPool()
    owner = asyncio.new_event_loop()

    async def open_listener():
        runtime = (await local_binding(row, pool)).runtime
        await runtime._gateway.start()
        return runtime, runtime._gateway._listener

    try:
        runtime, listener = owner.run_until_complete(open_listener())
        assert not owner.is_running() and not owner.is_closed()
        asyncio.run(pool.close_all())
        assert listener.fileno() == -1 and runtime._closed
        assert not pool.model_gateways
        replacement, new_listener = owner.run_until_complete(open_listener())
        assert replacement is not runtime and new_listener.fileno() >= 0
        owner.run_until_complete(pool.close_all())
        assert new_listener.fileno() == -1
    finally:
        owner.run_until_complete(owner.shutdown_asyncgens())
        owner.close()


async def test_explicit_local_permissions_change_profile_and_pool_slot(launch, tmp_path):
    from raven.config.loader import load_config

    _, _, _, check, agent, spawn = launch
    config = load_config()
    row = config.subagents.agents[0]
    path = tmp_path / "model-gateway" / "host.json"
    policy = json.loads(path.read_text())
    pool = AcpConnectionPool()
    identities, choices = set(), set()
    try:
        for tools, expected in [(None, None), ([], {"*": "deny"}), (["read"], {"*": "deny", "read": "ask"})]:
            if tools is not None:
                policy["devices"][0]["local_tools"] = tools
                path.write_text(json.dumps(policy))
            (choice,) = gateway_menu(row, config)["gateway_choices"]
            choices.add(choice["binding_id"])
            binding = await local_binding(row, pool)
            identity = {}
            prepared = await binding.prepare(identity, str(tmp_path))
            identities.add(identity["RAVEN_CONNECTOR_MODEL_BINDING"])
            spawn.side_effect = [check, agent]
            endpoint = await prepared.spawn()
            try:
                profile = json.loads(spawn.await_args.kwargs["env"]["OPENCODE_CONFIG_CONTENT"])
                assert profile.get("permission") == expected
            finally:
                await endpoint.end()
                endpoint.release()
        assert len(identities) == len(choices) == 3
        assert len(pool.model_gateways) == 1
    finally:
        await pool.close_all()


@pytest.mark.parametrize("load", [True, False])
async def test_local_chat_uses_verified_handshake_and_forgets_other_bindings(launch, tmp_path, monkeypatch, load):
    from collections import OrderedDict

    from raven.acp_client.capabilities import SnapshotStore
    from raven.agent.subagent import probe
    from raven.agent.subagent.backends import gateway_host
    from raven.agent.subagent.registry import AgentRegistry
    from raven.config.loader import load_config

    binding, keys, plan, *_ = launch
    row = load_config().subagents.agents[0]
    monkeypatch.setattr("raven.config.loader.get_config_path", lambda: tmp_path / "config.json")
    assert not (await probe.record_capabilities(row)).can_load
    assert probe.capabilities_wanted(row)

    async def answer(cfg):
        prepared = await binding.prepare({}, str(tmp_path))
        endpoint = await prepared.spawn()
        try:
            endpoint.verify_gateway_build(
                {"agentCapabilities": {"loadSession": load}, "agentInfo": {"version": plan.build}}
            )
        finally:
            await endpoint.end()
            endpoint.release()
        return probe.PingResult(True, "answered")

    monkeypatch.setattr(probe, "ping_agent", answer)
    assert (await probe.run_test(row, source="config")).ok
    registry = AgentRegistry()
    registry.apply([row])
    assert registry.get(row.name).caps.stateful is load
    monkeypatch.setattr(gateway_host, "_local_load", OrderedDict())
    assert (await probe.record_capabilities(row)).can_load is load
    remote = row.model_copy(update={"machine": "lab"})
    assert not SnapshotStore().load([remote], allow_stale=True)[row.name].can_load
    keys.rotate("test-key")
    assert not (await probe.record_capabilities(row)).can_load


async def test_forget_invalidates_all_private_slots_and_late_bindings(tmp_path, monkeypatch):
    from raven.agent.subagent.backends import build_third_party_backend
    from raven.agent.subagent.instances import InstanceRegistry
    from raven.rpc.methods import instances

    _, row, *_ = _host(tmp_path, monkeypatch)
    registry = InstanceRegistry(tmp_path / "instances.json")
    monkeypatch.setattr(instances, "get_registry", lambda: registry)
    backend = build_third_party_backend(row, registry=registry)
    identity = "chat", row.name, "selected"

    class Client:
        def __init__(self):
            self.endpoint = SimpleNamespace(gateway_sessions={})
            self.request = AsyncMock(return_value={"sessionId": "fresh"})

    clients = [Client(), Client()]
    await registry.upsert_spawn(*identity, "running")
    for client in clients:
        await backend._bind_session(client, "chat", "selected", "private-old")
    await registry.upsert_spawn(*identity, "completed")
    params = dict(cwd=str(tmp_path), skey="chat", handle="selected", budget=5, mcp_servers=[])
    assert await backend._open_session(clients[0], **params) == ("private-old", True)
    removed = await instances.instances_forget({"session_key": "chat", "agent": row.name, "handle": "selected"})
    assert removed == {"removed": True}
    await registry.upsert_spawn(*identity, "idle")
    for client in clients:
        client.request.reset_mock()
        await backend._bind_session(client, "chat", "selected", "private-old")
        assert await backend._open_session(client, **params) == ("fresh", False)
        assert client.request.await_args.args[0] == "session/new"
    assert "private-old" not in (tmp_path / "instances.json").read_text()


async def test_direct_profiles_survive_native_switch_and_forget_together(tmp_path, monkeypatch):
    from raven.acp_client.acp_agent import AcpAgentBackend
    from raven.acp_client.capabilities import CapabilitySnapshot
    from raven.agent.subagent.backends.model_reuse import ModelLaunch
    from raven.agent.subagent.instances import InstanceRegistry
    from raven.config.schema import RavenModelRef
    from raven.rpc.methods import instances

    path = tmp_path / "instances.json"
    registry = InstanceRegistry(path)
    monkeypatch.setattr(instances, "get_registry", lambda: registry)
    remove = AsyncMock()
    monkeypatch.setattr(instances, "_delete_acp_session", remove)
    backend = AcpAgentBackend(
        name="OpenCode",
        command="opencode acp",
        preset="opencode",
        snapshot=CapabilitySnapshot(
            agent="OpenCode", fingerprint="fp", status="ready", detail="ok", measured_at_ms=1, can_load=True
        ),
        registry=registry,
        raven_model=RavenModelRef(provider="custom", model="custom/demo"),
    )
    identity = ("chat", backend.name, "selected")
    await registry.upsert_spawn(*identity, "running")

    class Client:
        def __init__(self, key):
            self.raven_model_launch = ModelLaunch("launch", {"KEY": key}, ("model",), "model", "1")
            self.request = AsyncMock(return_value={})

    first, second = Client("test-key-first"), Client("test-key-second")
    await backend._bind_session(first, "chat", "selected", "private-a")
    assert not await registry.lookup(*identity, kind="acp")
    await registry.commit(*identity, "native", kind="acp")
    await backend._bind_session(second, "chat", "selected", "private-b")
    await registry.upsert_spawn(*identity, "completed")
    assert await registry.lookup(*identity, kind="acp") == "native"
    assert "test-key" not in path.read_text()
    rows = await instances.instances_list({"session_key": "chat"})
    assert "directSessions" not in str(rows) and "private-a" not in str(rows)
    backend._registry = InstanceRegistry(path)
    params = dict(cwd=str(tmp_path), skey="chat", handle="selected", budget=5, mcp_servers=[])
    for client, expected in [(first, "private-a"), (second, "private-b")]:
        assert await backend._open_session(client, **params) == (expected, True)
        assert client.request.await_args.args[0] == "session/load"
    await backend._bind_session(second, "chat", "selected", None, retiring="obsolete")
    assert await backend._open_session(second, **params) == ("private-b", True)
    await backend._bind_session(second, "chat", "selected", None, retiring="private-b")
    assert await backend._open_session(first, **params) == ("private-a", True)
    assert await registry.lookup(*identity, kind="acp") == "native"
    await instances.instances_forget({"session_key": "chat", "agent": backend.name, "handle": "selected"})
    assert {call.args[1] for call in remove.await_args_list} == {"native", "private-a"}
    await registry.upsert_spawn(*identity, "idle")
    await backend._bind_session(first, "chat", "selected", "private-a")
    assert "private-a" not in path.read_text()


async def test_local_gateway_without_load_never_touches_native_sessions(launch, tmp_path):
    from raven.acp_client.acp_agent import AcpAgentBackend
    from raven.acp_client.capabilities import CapabilitySnapshot
    from raven.agent.subagent.instances import InstanceRegistry

    binding, _, plan, *_ = launch
    registry = InstanceRegistry(tmp_path / "instances.json")
    backend = AcpAgentBackend(
        name="OpenCode",
        command="opencode acp",
        preset="opencode",
        gateway_binding=binding,
        registry=registry,
        snapshot=CapabilitySnapshot("OpenCode", "fp", "ready", "previous process", 1, can_load=True),
    )
    identity = "chat", "OpenCode", "work"
    await registry.commit(*identity, "native", kind="acp")
    prepared = await binding.prepare({}, str(tmp_path))
    endpoint = await prepared.spawn()
    try:
        endpoint.verify_gateway_build(
            {"agentCapabilities": {"loadSession": False}, "agentInfo": {"version": plan.build}}
        )

        class Client:
            def __init__(self, transport):
                self.endpoint = transport
                self.request = AsyncMock(return_value={"sessionId": "private"})

        client = Client(endpoint)
        params = dict(cwd=str(tmp_path), skey="chat", handle="work", budget=5, mcp_servers=[])
        assert not backend._stateful_on(client)
        assert await backend._open_session(client, **params) == ("private", False)
        assert client.request.await_args.args[0] == "session/new"
        await backend._bind_session(client, "chat", "work", "private")
        assert await registry.lookup(*identity, kind="acp") == "native"
        native = Client(SimpleNamespace())
        assert await backend._open_session(native, **params) == ("native", True)
    finally:
        await endpoint.end()
        endpoint.release()


async def test_gateway_masks_interleaved_token_fragments_before_session_and_stream_end(launch, tmp_path):
    binding, _, _, _, agent, spawn = launch
    endpoint = await (await binding.prepare({}, str(tmp_path))).spawn()
    token = spawn.await_args.kwargs["env"][AUTH_VARIABLE]
    agent.stdin = SimpleNamespace(is_closing=lambda: False, write=Mock(), drain=AsyncMock())

    def emit(session, text):
        update = {"sessionUpdate": "agent_message_chunk", "content": {"type": "text", "text": text}}
        params = {"sessionId": session, "update": update}
        frame = {"jsonrpc": "2.0", "method": "session/update", "params": params}
        agent.stdout.feed_data(json.dumps(frame).encode() + b"\n")

    try:
        for n, session in enumerate(("a", "b")):
            request = {"jsonrpc": "2.0", "method": "session/load", "id": n, "params": {"sessionId": session}}
            await endpoint.write(json.dumps(request).encode() + b"\n")
        emit("a", "hidden " + token[:9])
        emit("b", "safe " + token[:3])
        agent.stdout.feed_data(b'{"jsonrpc":"2.0","id":1,"result":{}}\n')
        emit("a", token[9:21])
        emit("a", token[21:])
        agent.stdout.feed_data(b'{"jsonrpc":"2.0","id":0,"result":{}}\n')
        emit("a", "trailing " + token[:2])
        agent.stdout.feed_eof()
        text = {"a": "", "b": ""}
        responses = []
        while raw := await endpoint.readline():
            frame = json.loads(raw)
            if "id" in frame:
                responses.append((frame["id"], dict(text)))
            else:
                params = frame["params"]
                text[params["sessionId"]] += params["update"]["content"]["text"]
        assert responses == [
            (1, {"a": "hidden ", "b": "safe " + token[:3]}),
            (0, {"a": "hidden <redacted>", "b": "safe " + token[:3]}),
        ]
        assert text["a"] == "hidden <redacted>trailing " + token[:2]
        assert not endpoint.gateway_active()
    finally:
        endpoint.release()


async def test_cancelled_binding_is_rechecked_after_waiting_for_its_lock(tmp_path, monkeypatch):
    from raven.acp_client.acp_agent import AcpAgentBackend
    from raven.acp_client.pool import _Connection
    from raven.agent.subagent.instances import InstanceRegistry

    registry = InstanceRegistry(tmp_path / "instances.json")
    await registry.upsert_spawn("s", "agent", "h", "running")
    backend = AcpAgentBackend(name="agent", command="unused", registry=registry, gateway_config=object())
    client = SimpleNamespace(
        name="agent",
        endpoint=SimpleNamespace(gateway_sessions={}),
        session_identity=("cancel-test",),
        request=AsyncMock(return_value={"sessionId": "new"}),
        take_unsettled_cancel=lambda _: True,
    )
    connection = _Connection(client, None, None)
    await backend._bind_session(client, "s", "h", "old")
    waiting = asyncio.Event()
    original = connection.session_lock

    def observed(session):
        if session == "old":
            waiting.set()
        return original(session)

    monkeypatch.setattr(connection, "session_lock", observed)

    async def queued():
        async with backend._locked_session(
            connection, cwd=str(tmp_path), skey="s", handle="h", budget=1, mcp_servers=[]
        ) as opened:
            return opened

    async with asyncio.timeout(5), asyncio.TaskGroup() as tasks:
        async with original("old"):
            task = tasks.create_task(queued())
            await waiting.wait()
            await backend._release_failed_session(client, "s", "h", "old", resumed=True)
    assert task.result() == ("new", False)
    assert [call.args[0] for call in client.request.await_args_list] == ["session/new"]
    backend._forget_session_and_spend(client, "new")


async def test_idle_gateway_releases_private_session_and_owner(tmp_path, monkeypatch):
    from raven.acp_client.acp_agent import _SESSION_STATE, AcpAgentBackend
    from raven.acp_client.pool import AcpClient
    from raven.agent.subagent.instances import InstanceRegistry

    registry = InstanceRegistry(tmp_path / "instances.json")
    pool = AcpConnectionPool()
    backend = AcpAgentBackend(name="agent", command="unused", registry=registry, gateway_config=object(), pool=pool)
    client = SimpleNamespace(
        name="agent",
        endpoint=SimpleNamespace(gateway_sessions={}),
        alive=True,
        busy=False,
        idle_seconds=20,
        close=AsyncMock(),
        request=AsyncMock(return_value={"agentCapabilities": {"loadSession": True}}),
    )
    monkeypatch.setattr(AcpClient, "over", lambda *args, **kwargs: client)
    monkeypatch.setattr(pool, "_watch_idle", lambda: None)
    monkeypatch.setattr("raven.acp_client.pool.open_journal", lambda name: None)
    conn = await pool.acquire(
        name="agent", command="unused", cwd=str(tmp_path), launcher=AsyncMock(return_value=client.endpoint)
    )
    conn.router.reserve("sid", "s")
    await backend._bind_session(client, "s", "h", "sid")
    backend._session_spend[client.session_identity, "sid"] = 1
    assert _SESSION_STATE[client.session_identity] and pool._session_owners
    conn.leased_at = 0
    assert await pool.close_idle(budget=1) == ["agent"]
    assert client.session_identity not in _SESSION_STATE
    assert not pool._session_owners and not backend._session_spend
