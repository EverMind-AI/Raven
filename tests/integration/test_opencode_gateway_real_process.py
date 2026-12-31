"""Exercise OpenCode pool isolation and optionally drive the pinned vendor binary against loopback."""

from __future__ import annotations

import asyncio
import json
import os
import secrets
import shlex
import sys
from dataclasses import replace
from pathlib import Path
from unittest.mock import patch

import pytest
from aiohttp import web

from raven.acp_client.acp_agent import AcpAgentBackend
from raven.acp_client.capabilities import CapabilitySnapshot, SnapshotStore, default_snapshot_path
from raven.acp_client.client import AcpClient
from raven.acp_client.model_gateway import LocalModelGateway
from raven.acp_client.pool import AcpConnectionPool
from raven.acp_client.protocol import AcpConnectionError, AcpRemoteError
from raven.agent.subagent.backends.model_routes import RouteCapabilities, RoutePolicy
from raven.agent.subagent.presets import third_party_subagent_preset
from raven.agent.subagent.probe import PROBE_PROMPT
from raven.config.schema import Config, RavenModelRef, ThirdPartyAcpSubagentConfig
from raven.node.model_gateway import ContractError, Device, GrantTarget, TokenUsage
from raven.providers.gateway_keys import GatewayKeys, ProviderKeyPolicy
from raven.providers.gateway_routes import RouteBinding
from raven.providers.model_gateway.credentials import CredentialStore

pytestmark = [
    pytest.mark.integration,
    pytest.mark.skipif(sys.platform not in ("linux", "darwin"), reason="POSIX adapter"),
]

_STUB = r"""
import json, os, pathlib, sys
if sys.argv[1:] == ["--version"]:
    assert "RAVEN_LOCAL_MODEL_TOKEN" not in os.environ
    print("1.18.25")
    sys.exit()
assert sys.argv[1:] == ["acp"]
root = pathlib.Path(os.environ["HOME"])
assert root.stat().st_mode & 0o777 == 0o700
config = json.loads(os.environ["OPENCODE_CONFIG_CONTENT"])
token = os.environ["RAVEN_LOCAL_MODEL_TOKEN"]
assert token not in str(config)
assert config["model"] == config["small_model"]
alias, model = config["model"].split("/",1)
assert config["enabled_providers"] == [alias]
options = config["provider"][alias]["options"]
assert options["apiKey"] == "{env:RAVEN_LOCAL_MODEL_TOKEN}"
assert options["baseURL"].startswith("http://127.0.0.1:")
assert not any(k.upper() in ("OPENAI_API_KEY", "LAB_KEY", "HTTP_PROXY", "NODE_OPTIONS") for k in os.environ)
print(token, file=sys.stderr, flush=True)
for line in sys.stdin:
    frame = json.loads(line)
    if "id" not in frame:
        continue
    result = {"protocolVersion":1,"agentInfo":{"name":"OpenCode","version":"TEST_VERSION"},"agentCapabilities":{}}
    print(json.dumps({"jsonrpc":"2.0","id":frame["id"],"result":result}),flush=True)
"""


class _Provider:
    def __init__(self, workspace):
        self.keys = {"first": os.environ["LAB_KEY"], "second": secrets.token_hex(32), "native": secrets.token_hex(32)}
        self.calls = []
        self.refuse = False
        self.proofs = {name: secrets.token_hex(12) for name in ("proof", "other")}
        self.workspace = workspace
        for name, proof in self.proofs.items():
            (workspace / f"{name}.txt").write_text(proof)
        self.started = asyncio.Event()
        self.release = asyncio.Event()
        self.closed = asyncio.Event()

    async def __call__(self, request):
        body = await request.json()
        auth = request.headers.get("Authorization")
        key = next((name for name, secret in self.keys.items() if auth == f"Bearer {secret}"), None)
        self.calls.append((key, body))
        last = body["messages"][-1]
        prompt = str(last["content"]) if body.get("tools") and last["role"] == "user" else ""
        if self.refuse:
            return web.json_response({"error": {"message": "invalid key"}}, status=401)
        chunk = {"id": "chatcmpl-lab", "object": "chat.completion.chunk", "model": body["model"], "created": 1}
        if "READ" in prompt:
            calls = [
                {
                    "index": index,
                    "type": "function",
                    "id": name,
                    "function": {
                        "name": "read",
                        "arguments": json.dumps({"filePath": str(self.workspace / f"{name}.txt")}),
                    },
                }
                for index, name in enumerate(self.proofs)
            ]
            delta, reason = {"role": "assistant", "tool_calls": calls}, "tool_calls"
        else:
            content = "RAVEN_GATEWAY_OK" if body.get("tools") else "Proof title"
            # End the stalled delta outside the token alphabet so no possible prefix delays cancellation.
            if "HOLD" in prompt:
                content += "."
            delta, reason = {"role": "assistant", "content": content}, "stop"
        values = [
            {**chunk, "choices": [{"index": 0, "delta": delta, "finish_reason": None}]},
            {**chunk, "choices": [{"index": 0, "delta": {}, "finish_reason": reason}]},
            {**chunk, "choices": [], "usage": {"prompt_tokens": 4, "completion_tokens": 2, "total_tokens": 6}},
        ]
        stream = web.StreamResponse(headers={"Content-Type": "text/event-stream"})
        await stream.prepare(request)
        for index, value in enumerate(values):
            await stream.write(f"data: {json.dumps(value)}\n\n".encode())
            if not index and "HOLD" in prompt:
                self.started.set()
                try:
                    await self.release.wait()
                finally:
                    self.closed.set()
        await stream.write(b"data: [DONE]\n\n")
        return stream


@pytest.fixture
async def lab(tmp_path, monkeypatch):
    monkeypatch.setenv("RAVEN_HOME", str(tmp_path / "host"))
    monkeypatch.setenv("LAB_KEY", secrets.token_hex(32))
    monkeypatch.setenv("OPENAI_API_KEY", secrets.token_hex(32))
    monkeypatch.setenv("Http_Proxy", "http://proxy.invalid")
    monkeypatch.setenv("NODE_OPTIONS", "--require=not-for-this-agent")
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    provider = _Provider(workspace)
    app = web.Application()
    app.router.add_post("/v1/chat/completions", provider.__call__)
    runner = web.AppRunner(app, handler_cancellation=True, shutdown_timeout=1)
    await runner.setup()
    await web.TCPSite(runner, "127.0.0.1", 0).start()
    endpoint = f"http://127.0.0.1:{runner.addresses[0][1]}/v1"
    config = Config.model_validate(
        {
            "providers": {
                "custom": {"apiBase": endpoint, "protocol": "chat", "models": ["demo", "other"], "apiKeyEnv": "LAB_KEY"}
            }
        }
    )
    device = Device("authority", "workstation", "local")
    caps = RouteCapabilities(frozenset({"tools", "parallel_tools", "streaming"}), 131072, 8192, True)
    bindings = {RouteBinding("custom", f"custom/{model}", model, "chat", endpoint): caps for model in ("demo", "other")}
    policy = RoutePolicy(
        device, 1, "opencode", "1.18.25", True, True, {"chat": caps}, bindings, {("chat", "chat"): caps}, caps
    )
    keys = GatewayKeys(tmp_path / "keys.sqlite", authority_id=device.authority_id)
    keys.add(ProviderKeyPolicy("lab", "custom", "alice", (device,), ("custom/demo", "custom/other")))
    ledger = tmp_path / "gateway-ledger"
    ledger.mkdir(mode=0o700)
    gateway = LocalModelGateway(device, keys, local_endpoints=frozenset({endpoint}), directory=ledger)
    row = ThirdPartyAcpSubagentConfig(**third_party_subagent_preset("opencode"))
    binary = tmp_path / "opencode"
    binary.write_text(f"#!{sys.executable}\n" + _STUB.replace("TEST_VERSION", "1.18.25"))
    binary.chmod(0o700)

    def backend(model="demo", *, executable=binary, snapshot=policy):
        return gateway.opencode(
            row, RavenModelRef(provider="custom", model=model), config, snapshot, subject="alice", executable=executable
        )

    try:
        yield gateway, backend, workspace, provider, endpoint, binary, policy
    finally:
        await gateway.close()
        await runner.cleanup()


async def acquire(agent, workspace):
    binding = {}
    _, options = await agent._model_options(None, binding, workspace, str(workspace))
    return await agent.pool.acquire(
        name=agent.name, command=agent.command, cwd=str(workspace), binding=binding, **options
    )


async def test_pool_reuses_a_grant_and_keeps_old_turns_alive(lab, monkeypatch):
    gateway, backend, workspace, _, _, _, _ = lab
    first = await acquire(backend(), workspace)
    assert first is await acquire(backend(), workspace)
    endpoint = first.client.endpoint
    assert endpoint._token.decode() not in first.client.stderr_tail() + repr(first.client.session_identity)
    assert len(gateway.keys.audit()) == 2
    second = await acquire(backend("other"), workspace)
    monkeypatch.setenv("LAB_KEY", secrets.token_hex(32))
    gateway.keys.rotate("lab")
    third = await acquire(backend(), workspace)
    assert len({c.client.endpoint.pid for c in (first, second, third)}) == 3
    assert first.alive and second.alive and third.alive
    roots = {c.client.endpoint._root for c in (first, second, third)}
    assert len(roots) == 3
    gateway.store.release(third.client.endpoint._target)
    assert not third.alive
    assert await acquire(backend(), workspace) is not third
    gateway.keys.disable("lab")
    with pytest.raises(ContractError):
        await acquire(backend(), workspace)
    await gateway.pool.close_all()
    assert gateway.store.resolve(endpoint._target) is None
    assert not any(root.exists() for root in roots)


async def test_unapproved_route_and_verification_failure_do_not_leave_a_live_grant(lab):
    gateway, backend, workspace, _, _, binary, policy = lab
    with pytest.raises(ContractError):
        await acquire(backend(snapshot=replace(policy, authorized=False)), workspace)
    assert len(gateway.keys.audit()) == 1
    binary.write_text(f"#!{sys.executable}\n" + _STUB.replace("1.18.25", "0.0.1"))
    with pytest.raises(AcpConnectionError, match="build mismatch"):
        await acquire(backend(), workspace)
    assert len(gateway.keys.audit()) == 1
    binary.write_text(f"#!{sys.executable}\n" + _STUB.replace("TEST_VERSION", "incorrect"))
    with pytest.raises(AcpConnectionError, match="build"):
        await acquire(backend(), workspace)
    assert not gateway.pool.connections("OpenCode")
    event = gateway.keys.audit()[-1]

    assert gateway.store.resolve(GrantTarget(policy.device, event.dispatch_id, event.grant_id)) is None


@pytest.fixture
def installed(lab, monkeypatch, tmp_path):
    binary = os.getenv("RAVEN_TEST_OPENCODE_BIN")
    if not binary or not Path(binary).is_file():
        pytest.skip("Unverified without RAVEN_TEST_OPENCODE_BIN set to OpenCode 1.18.25")
    gateway, backend, workspace, provider, endpoint, _, _ = lab
    home = tmp_path / "native"
    native = home / ".config/opencode/opencode.json"
    native.parent.mkdir(parents=True)
    native.write_text(
        json.dumps(
            {
                "$schema": "https://opencode.ai/config.json",
                "model": "native/demo",
                "small_model": "native/demo",
                "enabled_providers": ["native"],
                "provider": {
                    "native": {
                        "npm": "@ai-sdk/openai-compatible",
                        "options": {"baseURL": endpoint, "apiKey": "{env:NATIVE_KEY}"},
                        "models": {"demo": {"name": "Demo", "limit": {"context": 131072, "output": 8192}}},
                    }
                },
            }
        )
    )
    environment = {
        "PATH": os.defpath,
        "HOME": str(home),
        "NATIVE_KEY": provider.keys["native"],
        "OPENCODE_DISABLE_AUTOUPDATE": "true",
        "OPENCODE_DISABLE_MODELS_FETCH": "true",
        "OPENCODE_DISABLE_DEFAULT_PLUGINS": "true",
    }
    for name, value in environment.items():
        monkeypatch.setenv(name, value)
    monkeypatch.setattr("raven.agent.subagent.backends.env.login_shell_env", lambda: dict(environment))
    project = workspace / "opencode.json"
    project.write_text('{"$schema":"https://opencode.ai/config.json","model":"native/demo"}')
    originals = {path: path.read_bytes() for path in (native, project)}
    agent = backend(executable=Path(binary))
    yield gateway, agent, provider
    assert all(path.read_bytes() == content for path, content in originals.items())


async def _turn(agent, provider, task, *, instance="selected", on_delta=None):
    async with asyncio.timeout(35):
        return await agent.run(
            task,
            task_id=secrets.token_hex(8),
            session_key="demo",
            instance=instance,
            workspace=provider.workspace,
            executor=None,
            on_delta=on_delta,
        )


def _check_usage(gateway, provider, *, cancelled=0, failed=0):
    events = gateway.store.usage
    assert len(events) == len(provider.calls)
    assert len({e.request_id for e in events}) == len(events)
    assert [e.seq for e in events] == list(range(1, len(events) + 1))
    assert all(e.attempt == 1 and e.provider == "custom" and e.wire_model == "demo" for e in events)
    assert sum(e.status == "cancelled" for e in events) == cancelled
    assert sum(e.status == "failed" for e in events) == failed
    assert sum(e.status == "completed" for e in events) == len(events) - cancelled - failed
    assert all(e.usage == (TokenUsage(4, 2) if e.status == "completed" else None) for e in events)
    assert all(body["model"] == "demo" and body["stream"] for _, body in provider.calls)
    grants = {e.dispatch_id: e for e in gateway.keys.audit() if e.action == "issue"}
    for event in events:
        grant = grants[event.dispatch_id]
        assert event.grant_id == grant.grant_id
        assert event.key_id == grant.key_id and event.key_version == grant.key_version


async def test_installed_opencode_returns_tool_results_and_loads_the_session(installed, monkeypatch):
    gateway, agent, provider = installed
    methods = []
    original = AcpClient.request

    async def trace(self, method, params, **kwargs):
        result = await original(self, method, params, **kwargs)
        if method in {"session/load", "session/new"}:
            methods.append((method, params.get("sessionId") or result.get("sessionId")))
        return result

    monkeypatch.setattr(AcpClient, "request", trace)
    assert "RAVEN_GATEWAY_OK" in await _turn(agent, provider, "READ both files.")
    assert "RAVEN_GATEWAY_OK" in await _turn(agent, provider, "Continue.")
    created, loaded = methods
    assert created[0] == "session/new" and created[1]
    assert loaded == ("session/load", created[1])
    assert len(provider.calls) == 4
    assert all(key == "first" for key, _ in provider.calls)
    (title,) = [body for _, body in provider.calls if not body.get("tools")]
    assert "title generator" in title["messages"][0]["content"]
    initial, followup, resumed = [body for _, body in provider.calls if body.get("tools")]
    assert any(t["function"]["name"] == "read" for t in initial["tools"])
    for body in (followup, resumed):
        outputs = {m["tool_call_id"]: m["content"] for m in body["messages"] if m["role"] == "tool"}
        assert outputs.keys() == provider.proofs.keys()
        for name, proof in provider.proofs.items():
            assert proof in outputs[name]
    assert resumed["messages"][-1]["content"] == "Continue."
    assert resumed["messages"][-2]["content"] == "RAVEN_GATEWAY_OK"
    assert len(gateway.keys.audit()) == 2
    (connection,) = gateway.pool.connections("OpenCode")
    endpoint = connection.client.endpoint
    _check_usage(gateway, provider)
    assert {e.dispatch_id for e in gateway.store.usage} == {endpoint._target.dispatch_id}
    for key in provider.keys.values():
        assert key not in connection.client.stderr_tail(100000) + repr(connection.client.session_identity)
    for path in endpoint._root.rglob("*"):
        if path.is_file() and not path.is_symlink():
            data = path.read_bytes()
            assert all(key.encode() not in data for key in provider.keys.values())
            assert endpoint._token not in data


async def test_installed_opencode_queues_a_followup_and_reuses_completed_tool_ids(installed, monkeypatch):
    gateway, agent, provider = installed
    assert "RAVEN_GATEWAY_OK" in await _turn(agent, provider, "READ both files.")
    (connection,) = gateway.pool.connections("OpenCode")
    contended = asyncio.Event()
    original = connection.session_lock

    def session_lock(session_id):
        lock = original(session_id)
        if lock.locked():
            contended.set()
        return lock

    monkeypatch.setattr(connection, "session_lock", session_lock)
    async with asyncio.timeout(45), asyncio.TaskGroup() as tasks:
        first = tasks.create_task(_turn(agent, provider, "HOLD this reply."))
        await provider.started.wait()
        second = tasks.create_task(_turn(agent, provider, "READ both files again."))
        await contended.wait()
        provider.release.set()
    assert all("RAVEN_GATEWAY_OK" in task.result() for task in (first, second))
    assert "RAVEN_GATEWAY_OK" in await _turn(agent, provider, "Continue.")
    history = provider.calls[-1][1]["messages"]
    results = [m["tool_call_id"] for m in history if m["role"] == "tool"]
    assert sorted(results) == sorted(list(provider.proofs) * 2)
    _check_usage(gateway, provider)


@pytest.mark.production_timing
async def test_installed_opencode_cancels_a_stream(installed):
    gateway, agent, provider = installed
    seen = asyncio.Event()

    async def delta(text):
        if "RAVEN_GATEWAY_OK" in text:
            seen.set()

    async with asyncio.timeout(35), asyncio.TaskGroup() as tasks:
        task = tasks.create_task(_turn(agent, provider, "HOLD", on_delta=delta))
        await seen.wait()
        task.cancel()
        await provider.closed.wait()
    assert task.cancelled()
    assert [key for key, _ in provider.calls] == ["first", "first"]
    _check_usage(gateway, provider, cancelled=1)


async def test_installed_opencode_rotates_during_a_tool_call(installed, monkeypatch):
    gateway, agent, provider = installed
    async with asyncio.timeout(45), asyncio.TaskGroup() as tasks:
        old = tasks.create_task(_turn(agent, provider, "HOLD READ both files."))
        await provider.started.wait()
        monkeypatch.setenv("LAB_KEY", provider.keys["second"])
        gateway.keys.rotate("lab")
        assert "RAVEN_GATEWAY_OK" in await _turn(agent, provider, "New turn.")
        provider.release.set()
    assert "RAVEN_GATEWAY_OK" in old.result()
    assert len(gateway.pool.connections("OpenCode")) == 2
    assert [key for key, body in provider.calls if body.get("tools")] == ["first", "second", "first"]
    assert len(provider.calls) == 5
    grants = [e for e in gateway.keys.audit() if e.action == "issue"]
    assert [g.key_version for g in grants] == [1, 2]
    assert [sum(e.dispatch_id == g.dispatch_id for e in gateway.store.usage) for g in grants] == [3, 2]
    assert sorted(key for key, _ in provider.calls) == ["first"] * 3 + ["second"] * 2
    _check_usage(gateway, provider)


async def test_installed_opencode_refuses_a_rejected_credential(installed):
    gateway, agent, provider = installed
    SnapshotStore().record(CapabilitySnapshot("OpenCode", "native", "ready", "existing", 1))
    snapshot = default_snapshot_path().read_bytes()
    provider.refuse = True
    with (
        patch("raven.providers.model_gateway.transport.secrets") as entropy,
        patch.object(AcpClient, "launch", side_effect=AssertionError("unexpected native launch")),
        pytest.raises(AcpRemoteError, match="upstream_auth_failed"),
    ):
        entropy.token_hex.side_effect = lambda size: "429500502503" + secrets.token_hex(size - 6)
        await _turn(agent, provider, PROBE_PROMPT)
    assert snapshot == default_snapshot_path().read_bytes()
    assert all(key == "first" for key, _ in provider.calls)
    assert len(provider.calls) == 2
    assert sum(bool(body.get("tools")) for _, body in provider.calls) == 1
    _check_usage(gateway, provider, failed=2)


async def test_installed_opencode_rolls_back_only_by_explicit_selection(installed, tmp_path):
    gateway, agent, provider = installed
    assert "RAVEN_GATEWAY_OK" in await _turn(agent, provider, "Managed.")
    (connection,) = gateway.pool.connections("OpenCode")
    endpoint = connection.client.endpoint
    _check_usage(gateway, provider)
    before = gateway.store.usage
    await gateway.close()
    assert gateway.store.resolve(endpoint._target) is None
    assert not endpoint._root.exists()
    assert not gateway.pool.connections("OpenCode")
    with pytest.raises(ContractError, match="gateway_unavailable"):
        await _turn(agent, provider, "Managed again.")
    assert len(provider.calls) == 2
    native = AcpAgentBackend(
        name="OpenCode",
        preset="opencode",
        command=shlex.join([os.environ["RAVEN_TEST_OPENCODE_BIN"], "acp"]),
        pool=AcpConnectionPool(),
    )
    try:
        assert "RAVEN_GATEWAY_OK" in await _turn(native, provider, "Native.")
    finally:
        await native.pool.close_all()
    assert [key for key, _ in provider.calls] == ["first", "first", "native", "native"]
    store = CredentialStore(gateway.device, directory=tmp_path / "gateway-ledger")
    try:
        assert store.usage == before
        assert store.resolve(endpoint._target) is None
    finally:
        store.close()


async def test_abandoned_handshake_releases_private_profile_and_token(lab):
    gateway, backend, workspace, _, _, binary, policy = lab
    waiting = workspace / "waiting"
    binary.write_text(
        f"#!{sys.executable}\n"
        + _STUB.split("for line in sys.stdin:")[0]
        + 'pathlib.Path("waiting").write_text(str(root))\n'
        + "sys.stdin.read()\n"
    )
    opening = asyncio.create_task(acquire(backend(), workspace))
    try:
        async with asyncio.timeout(10):
            while not waiting.exists():
                if opening.done():
                    await opening
                await asyncio.sleep(0.01)
    finally:
        opening.cancel()
        with pytest.raises(asyncio.CancelledError):
            await opening
    assert not Path(waiting.read_text()).exists()
    event = gateway.keys.audit()[-1]
    target = GrantTarget(policy.device, event.dispatch_id, event.grant_id)
    assert gateway.store.resolve(target) is None
    assert not gateway.pool.connections("OpenCode")


async def test_configured_local_gateway_reregisters_chat_and_applies_tool_changes(lab, tmp_path, monkeypatch):
    from raven.agent.subagent.backends import build_third_party_backend
    from raven.agent.subagent.probe import record_capabilities
    from raven.agent.subagent.registry import AgentRegistry
    from raven.node.model_gateway import ConfigApply
    from tests.test_model_gateway_host import _host

    executable = os.environ.get("RAVEN_TEST_OPENCODE_BIN")
    if not executable or not Path(executable).is_file():
        pytest.skip("Set RAVEN_TEST_OPENCODE_BIN to OpenCode 1.18.25")
    _, _, _, provider, endpoint, *_ = lab
    host, row, _, plan = _host(tmp_path, monkeypatch)
    monkeypatch.setenv("SYNTHETIC_LAB", provider.keys["first"])
    monkeypatch.setattr("raven.config.loader.get_config_path", lambda: tmp_path / "config.json")
    host.providers.custom.api_base = endpoint
    plan = replace(plan, endpoint=endpoint)
    path = tmp_path / "model-gateway" / "host.json"
    policy = json.loads(path.read_text())
    entry = policy["devices"][0]
    entry.update(catalogue=ConfigApply(plan.device, plan.revision, (plan,)).to_wire(), executable=executable)
    pool = AcpConnectionPool()
    try:
        agent = build_third_party_backend(row, pool=pool)
        for tools in (None, [], ["read"]):
            if tools is not None:
                entry["local_tools"] = tools
            path.write_text(json.dumps(policy))
            provider.calls.clear()
            assert await _turn(agent, provider, "Hello")
            offered = {tool["function"]["name"] for _, body in provider.calls for tool in body.get("tools", [])}
            if tools is None:
                assert {"read", "write"} <= offered
            else:
                assert offered == set(tools)
            assert (await record_capabilities(row)).can_load
            registry = AgentRegistry()
            registry.apply([row])
            assert registry.get(row.name).caps.stateful
    finally:
        await pool.close_all()


async def test_recreating_a_forgotten_instance_does_not_resend_private_history(installed, tmp_path, monkeypatch):
    from raven.agent.subagent.instances import InstanceRegistry
    from raven.rpc.methods import instances

    gateway, agent, provider = installed
    registry = InstanceRegistry(tmp_path / "instances.json")
    monkeypatch.setattr(agent, "_registry", registry)
    monkeypatch.setattr(instances, "get_registry", lambda: registry)
    identity = ("demo", agent.name, "selected")
    await registry.upsert_spawn(*identity, "running")
    assert "RAVEN_GATEWAY_OK" in await _turn(agent, provider, "first-private-message")
    await registry.upsert_spawn(*identity, "completed")
    assert await instances.instances_forget(
        {"session_key": identity[0], "agent": identity[1], "handle": identity[2]}
    ) == {"removed": True}
    await registry.upsert_spawn(*identity, "idle")
    provider.calls.clear()
    assert "RAVEN_GATEWAY_OK" in await _turn(agent, provider, "new-conversation")
    sent = json.dumps([body["messages"] for _, body in provider.calls])
    assert "new-conversation" in sent and "first-private-message" not in sent
    assert len([event for event in gateway.keys.audit() if event.action == "issue"]) == 1


async def test_same_instance_recovers_each_opencode_profile_after_native_override(
    installed, lab, tmp_path, monkeypatch
):
    from raven.agent.subagent.backends import build_third_party_backend, env, model_reuse
    from raven.agent.subagent.instances import InstanceRegistry
    from tests.test_subagent_model_reuse import configured

    _, _, provider = installed
    folder = tmp_path / "launch"
    folder.mkdir()
    (folder / "opencode").symlink_to(os.environ["RAVEN_TEST_OPENCODE_BIN"])
    shell = {**env.login_shell_env(), "PATH": str(folder) + os.pathsep + os.defpath}
    monkeypatch.setattr(env, "login_shell_env", lambda: dict(shell))
    monkeypatch.setattr(model_reuse, "model_agent_version", lambda cfg: "1.18.25")
    row, host, ref = configured()
    host.providers.custom.api_base = lab[4]
    host.providers.custom.api_key = provider.keys["first"]
    row.raven_model = ref
    row.raven_model_transport = "direct"
    host.subagents.agents = [row]
    monkeypatch.setattr("raven.config.loader.load_config", lambda *args, **kwargs: host)
    pool = AcpConnectionPool()
    registry = InstanceRegistry(tmp_path / "registry.json")
    await registry.upsert_spawn("demo", row.name, "same", "running")
    agent = build_third_party_backend(row, registry=registry, pool=pool)
    agent._snapshot = CapabilitySnapshot(
        agent=row.name, fingerprint="fp", status="ready", detail="ok", measured_at_ms=1, can_load=True
    )
    try:
        for index, model in enumerate((None, "native/demo", None, "native/demo")):
            provider.calls.clear()
            async with asyncio.timeout(35):
                await agent.run(
                    f"message-{index}",
                    task_id=str(index),
                    workspace=provider.workspace,
                    session_key="demo",
                    instance="same",
                    executor=None,
                    session_model=model,
                )
            sent = json.dumps([body["messages"] for _, body in provider.calls if body.get("tools")])
            assert f"message-{index}" in sent
            assert f"message-{1 - index % 2}" not in sent
            if index >= 2:
                assert f"message-{index - 2}" in sent
    finally:
        await pool.close_all()


async def test_routed_gateway_queues_first_turns_and_forgets_private_history(installed, tmp_path, monkeypatch):
    from unittest.mock import AsyncMock

    from raven.agent.subagent.backends.routing import RoutingBackend
    from raven.agent.subagent.instances import InstanceRegistry
    from raven.rpc.methods import instances

    gateway, agent, provider = installed
    registry = InstanceRegistry(tmp_path / "registry.json")
    monkeypatch.setattr(agent, "_registry", registry)
    monkeypatch.setattr(instances, "get_registry", lambda: registry)
    route = RoutingBackend("Dispatch", object(), [(agent.name, "code", agent)], instances=registry)
    classifier = AsyncMock(return_value=agent.name)
    route.set_router(classifier)
    identity = ("demo", route.name, "selected")
    await registry.upsert_spawn(*identity, "running")
    waiting = asyncio.Event()
    async with asyncio.timeout(45), asyncio.TaskGroup() as tasks:
        first = tasks.create_task(_turn(route, provider, "HOLD first"))
        await provider.started.wait()
        (conn,) = gateway.pool.connections(agent.name)
        lock_for = conn.session_lock

        def traced(key):
            lock = lock_for(key)
            if lock.locked():
                waiting.set()
            return lock

        monkeypatch.setattr(conn, "session_lock", traced)
        second = tasks.create_task(_turn(route, provider, "second"))
        await waiting.wait()
        provider.release.set()
    assert all("RAVEN_GATEWAY_OK" in task.result() for task in (first, second))
    await registry.upsert_spawn(*identity, "completed")
    classifier.reset_mock()
    await _turn(route, provider, "third")
    classifier.assert_not_awaited()
    history = provider.calls[-1][1]["messages"]
    assert [item["content"] for item in history if item["role"] == "user"] == ["HOLD first", "second", "third"]
    assert await instances.instances_forget(dict(session_key="demo", agent=route.name, handle="selected")) == {
        "removed": True
    }
    await registry.upsert_spawn(*identity, "running")
    provider.calls.clear()
    await _turn(route, provider, "fresh")
    classifier.assert_awaited_once()
    assert "HOLD first" not in json.dumps(provider.calls)
