"""Exercise OpenCode pool isolation and optionally drive the pinned vendor binary against loopback."""

from __future__ import annotations

import asyncio
import json
import os
import secrets
import sys
from dataclasses import replace
from pathlib import Path

import pytest
from aiohttp import web

from raven.acp_client.model_gateway import LocalModelGateway
from raven.acp_client.protocol import AcpConnectionError
from raven.agent.subagent.backends.model_routes import RouteCapabilities, RoutePolicy
from raven.agent.subagent.presets import third_party_subagent_preset
from raven.config.schema import Config, RavenModelRef, ThirdPartyAcpSubagentConfig
from raven.node.model_gateway import ContractError, Device, GrantTarget
from raven.providers.gateway_keys import GatewayKeys, ProviderKeyPolicy
from raven.providers.gateway_routes import RouteBinding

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


@pytest.fixture
async def lab(tmp_path, monkeypatch):
    monkeypatch.setenv("RAVEN_HOME", str(tmp_path / "host"))
    monkeypatch.setenv("LAB_KEY", secrets.token_hex(32))
    monkeypatch.setenv("OPENAI_API_KEY", secrets.token_hex(32))
    monkeypatch.setenv("Http_Proxy", "http://proxy.invalid")
    monkeypatch.setenv("NODE_OPTIONS", "--require=not-for-this-agent")
    requests = []
    proof = secrets.token_hex(12)
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    fixture = workspace / "proof.txt"
    fixture.write_text(proof)

    async def provider(request):
        body = await request.json()
        assert request.headers["Authorization"] == "Bearer " + os.environ["LAB_KEY"]
        assert body["model"] in ("demo", "other")
        requests.append(body)
        chunk = {"id": "chatcmpl-lab", "object": "chat.completion.chunk", "model": body["model"], "created": 1}
        if body.get("tools") and sum(bool(r.get("tools")) for r in requests) == 1:
            call = {
                "index": 0,
                "type": "function",
                "id": "proof",
                "function": {"name": "read", "arguments": json.dumps({"filePath": str(fixture)})},
            }
            delta, reason = {"role": "assistant", "tool_calls": [call]}, "tool_calls"
        else:
            delta, reason = {"role": "assistant", "content": "RAVEN_GATEWAY_OK"}, "stop"
        values = [
            {**chunk, "choices": [{"index": 0, "delta": delta, "finish_reason": None}]},
            {
                **chunk,
                "choices": [{"index": 0, "delta": {}, "finish_reason": reason}],
                "usage": {"prompt_tokens": 4, "completion_tokens": 2, "total_tokens": 6},
            },
        ]
        text = "".join(f"data: {json.dumps(value)}\n\n" for value in values) + "data: [DONE]\n\n"
        return web.Response(text=text, content_type="text/event-stream")

    app = web.Application()
    app.router.add_post("/v1/chat/completions", provider)
    runner = web.AppRunner(app)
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
    gateway = LocalModelGateway(device, keys, local_endpoints=frozenset({endpoint}))
    row = ThirdPartyAcpSubagentConfig(**third_party_subagent_preset("opencode"))
    binary = tmp_path / "opencode"
    binary.write_text(f"#!{sys.executable}\n" + _STUB.replace("TEST_VERSION", "1.18.25"))
    binary.chmod(0o700)

    def backend(model="demo", *, executable=binary, snapshot=policy):
        return gateway.opencode(
            row, RavenModelRef(provider="custom", model=model), config, snapshot, subject="alice", executable=executable
        )

    try:
        yield gateway, backend, workspace, requests, proof, binary, policy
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


@pytest.mark.skipif(not os.getenv("RAVEN_TEST_OPENCODE_BIN"), reason="Set RAVEN_TEST_OPENCODE_BIN to OpenCode 1.18.25")
async def test_installed_opencode_reads_a_file_and_returns_over_the_same_connection(lab):
    gateway, backend, workspace, requests, proof, _, _ = lab
    agent = backend(executable=Path(os.environ["RAVEN_TEST_OPENCODE_BIN"]))
    for turn in range(2):
        async with asyncio.timeout(35):
            result = await agent.run(
                "Read proof.txt and reply with RAVEN_GATEWAY_OK.",
                task_id=f"turn-{turn}",
                session_key="demo",
                instance="selected",
                workspace=workspace,
                executor=None,
            )
        assert "RAVEN_GATEWAY_OK" in result
    assert any(proof in json.dumps(r) for r in requests)
    assert any(not r.get("tools") for r in requests)
    assert len(gateway.keys.audit()) == 2
    assert len(gateway.pool.connections("OpenCode")) == 1
    assert len(gateway.store.usage) >= 3
    endpoint = gateway.pool.connections("OpenCode")[0].client.endpoint
    for path in endpoint._root.rglob("*"):
        if path.is_file() and not path.is_symlink():
            data = path.read_bytes()
            assert os.environ["LAB_KEY"].encode() not in data
            assert endpoint._token not in data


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
