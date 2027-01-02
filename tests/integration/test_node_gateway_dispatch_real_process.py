"""Exercise execution-side grant ownership and disconnected OpenCode turns against synthetic loopback."""

from __future__ import annotations

import asyncio
import hashlib
import io
import json
import os
import secrets
import sys
from pathlib import Path

import pytest
from aiohttp import web

from raven.node import bundle, protocol
from raven.node.gateway_process import GatewayProcess
from raven.node.model_gateway import ConfigApply, Device, Grant, RoutePlan, UsagePull
from tests.integration.test_opencode_gateway_real_process import _Provider

pytestmark = [pytest.mark.integration, pytest.mark.skipif(sys.platform != "linux", reason="Linux gateway worker")]


def loopback_worker(path: Path, root: Path, endpoint: str) -> GatewayProcess:
    path.write_text(
        f"""#!{sys.executable} -I
import asyncio, sys
from raven.providers.model_gateway import outbound, transport
from raven.node.gateway_worker import main

approve = outbound.approve_endpoint
async def local(url, **kwargs):
    return await approve(url, local_endpoints=frozenset([{endpoint!r}]))
outbound.approve_endpoint = transport.approve_endpoint = local
sys.argv = sys.argv[3:]
asyncio.run(main())
"""
    )
    path.chmod(0o700)
    return GatewayProcess(path, root=root)


async def _connect(daemon):
    from raven.node import server

    node = server.Node(io.BytesIO(), daemon)
    await node.hello({"protocol": 6})
    reply = await node.hello(
        {
            "protocol": 7,
            "digest": bundle.digest(),
            "component": bundle.gateway_identity(),
            "capabilities": [protocol.MODEL_GATEWAY_CAPABILITY],
        }
    )
    assert reply["managed_launch"]
    return node


async def _install(tmp_path, executable, endpoint, secret):
    from raven.node import server

    root = tmp_path / "node"
    root.mkdir(mode=0o700)
    daemon = server.Daemon(root)
    daemon._env = {"PATH": str(executable.parent), "OPENAI_API_KEY": "native", "NODE_OPTIONS": "invalid"}
    device = Device("host", "installation", "lab")
    plan = RoutePlan(
        device,
        1,
        "opencode",
        "1.18.25",
        "gateway",
        "custom",
        "custom/demo",
        "demo",
        "demo",
        "chat",
        "chat",
        endpoint,
        ("chat", "models"),
        ("tools", "streaming", "parallel_tools"),
        65536,
        4096,
    )
    grant = Grant(plan, "dispatch", "task", "grant", "alias", 3)
    directory = daemon.gateway_config.directory
    directory.mkdir(mode=0o700)
    policy = directory / "policy.json"
    with executable.open("rb") as binary:
        digest = hashlib.file_digest(binary, "sha256").hexdigest()
    policy.write_text(
        json.dumps(
            {
                "device": device.to_wire(),
                "authorized": True,
                "endpoints": [endpoint],
                "opencode_sha256": digest,
                "local_tools": ["read"],
            }
        )
    )
    policy.chmod(0o600)
    daemon.gateway = loopback_worker(tmp_path / "worker", root, endpoint)
    node = await _connect(daemon)
    config = ConfigApply(device, 1, (plan,))
    await node.gateway_request(protocol.MODEL_CONFIG_APPLY, config.to_wire())
    workspace = str(tmp_path / "workspace")
    params = {"grant": grant.to_wire(), "workspace": workspace, "local_tools": ["read"]}
    await node.gateway_request(protocol.MODEL_GRANT_PREFLIGHT, params)
    await node.gateway_request(protocol.MODEL_GRANT_INSTALL, {**grant.to_wire(), "api_key": secret})
    return (
        node,
        grant,
        {"target": grant.target.to_wire(), "task": grant.task, "channel": 1, "cwd": workspace, "local_tools": ["read"]},
    )


def _line(request, method, **params):
    return {"channel": 1, "line": json.dumps({"jsonrpc": "2.0", "id": request, "method": method, "params": params})}


async def _response(task, request):
    while True:
        for line in (task.record / "frames.jsonl").read_text().splitlines():
            frame = json.loads(line)
            if frame.get("id") == request:
                return frame["result"]
        assert task.rc is None, (task.record / "stderr.log").read_text()
        await asyncio.sleep(0.01)


@pytest.mark.parametrize("stall", [False, True])
async def test_disconnected_turn_completes_and_replays_without_repeating_permissions(tmp_path, monkeypatch, stall):
    from raven.node import server

    executable = Path(os.environ.get("RAVEN_TEST_OPENCODE_BIN", ""))
    if not executable.is_file():
        pytest.skip("Set RAVEN_TEST_OPENCODE_BIN to OpenCode 1.18.25")
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    secret = secrets.token_urlsafe(32)
    monkeypatch.setenv("LAB_KEY", secret)
    provider = _Provider(workspace)
    app = web.Application()
    app.router.add_post("/v1/chat/completions", provider.__call__)
    runner = web.AppRunner(app, handler_cancellation=True, shutdown_timeout=1)
    await runner.setup()
    await web.TCPSite(runner, "127.0.0.1", 0).start()
    endpoint = f"http://127.0.0.1:{runner.addresses[0][1]}/v1"
    try:
        async with asyncio.timeout(40):
            node, grant, params = await _install(tmp_path, executable, endpoint, secret)
            daemon = node.daemon
            worker = daemon.gateway
            try:
                with pytest.raises(server._RefusedError):
                    await node.launch({**params, "env": {"PATH": "other"}})
                await node.launch(params)
                task = node.channels[1]
                home = task.dispatch.home
                token = task.dispatch.token.agent_token()
                env = (Path("/proc") / str(task.proc.pid) / "environ").read_bytes()
                assert secret.encode() not in env and token.encode() in env
                assert b"OPENAI_API_KEY" not in env and b"NODE_OPTIONS" not in env
                assert (await worker.status(grant.target)).status == "pending"
                await node.frame(_line(1, "initialize", protocolVersion=1))
                await _response(task, 1)
                await node.frame(_line(2, "session/new", cwd=str(workspace), mcpServers=[]))
                session = (await _response(task, 2))["sessionId"]
                assert (await worker.status(grant.target)).status == "pending"
                line = _line(
                    3, "session/prompt", sessionId=session, prompt=[{"type": "text", "text": "HOLD READ both files."}]
                )
                receipt = await node.frame(line)
                assert receipt == (await worker.status(grant.target)).to_wire()
                assert receipt["status"] == "accepted"
                with pytest.raises(server._RefusedError, match="dispatch_conflict"):
                    await node.frame(line)
                await provider.started.wait()
                blocked = asyncio.Event()

                async def slow_reader(*args):
                    blocked.set()
                    await asyncio.Future()

                if stall:
                    monkeypatch.setattr(node, "notify", slow_reader)
                else:
                    await node.detach_all()
                provider.release.set()
                await task._exit_task
                if stall:
                    assert blocked.is_set()
                    await node.detach_all()
                assert not home.exists() and not worker.has_grants
                status = await worker.status(grant.target)
                assert (status.status, status.grant_status) == ("completed", "released")
                assert len(provider.calls) == 3
                assert all(key == "first" for key, _ in provider.calls)
                followup = [body for _, body in provider.calls if body.get("tools")][-1]
                assert all(proof in str(followup["messages"]) for proof in provider.proofs.values())
                events = (await worker.pull(UsagePull(grant.plan.device, 0))).events
                assert len(events) == 3 and all(e.status == "completed" for e in events)
                info = json.loads((task.record / "task.json").read_text())
                assert info["accepted"]
                assert info["session_id"] == session and info["prompt_id"] == 3 and len(info["prompt_sha256"]) == 64
                assert info["key_version"] == 3 and info["revision"] == 1 and len(info["local_callbacks"]) == 2
                next_node = await _connect(daemon)
                with pytest.raises(server._RefusedError):
                    await next_node.attach({"channel": 2, "task": "task"})
                answer = await next_node.attach(
                    {"channel": 2, "task": "task", "target": grant.target.to_wire(), "stderr_after": 0}
                )
                assert answer["frames"] == answer["replayed"] == task.frames
                lines = next_node._out._out.getvalue()
                assert b"RAVEN_GATEWAY_OK" in lines and b"request_permission" not in lines
                assert token.encode() not in lines and secret.encode() not in lines
                for path in daemon.root.rglob("*"):
                    if path.is_file():
                        assert secret.encode() not in path.read_bytes() and token.encode() not in path.read_bytes()
                with pytest.raises(server._RefusedError):
                    await next_node.launch(params)
            finally:
                provider.release.set()
                await daemon.end_all()
    finally:
        await runner.cleanup()


@pytest.mark.parametrize("when", ["launch", "initialize", "cancel", "revoke", "worker"])
async def test_agent_and_grant_share_the_same_lifetime(tmp_path, when):
    from raven.node import server

    (tmp_path / "workspace").mkdir()
    executable = tmp_path / "opencode"
    executable.write_text(f"""#!{sys.executable}
import json, os, sys
if sys.argv[1:] == ["--version"]:
    print("1.18.25")
    sys.exit()
print(os.environ["RAVEN_LOCAL_MODEL_TOKEN"], file=sys.stderr, flush=True)
for line in sys.stdin:
    print(json.dumps({{"jsonrpc":"2.0","id":json.loads(line)["id"],"error":{{"code":-32602}}}}), flush=True)
""")
    executable.chmod(0o700)
    node, grant, params = await _install(tmp_path, executable, "http://127.0.0.1:4321/v1", secrets.token_hex(32))
    worker = node.daemon.gateway
    try:
        async with asyncio.timeout(10):
            for altered in [{"cwd": str(tmp_path)}, {"local_tools": []}, {"task": "another"}, {"command": "true"}]:
                with pytest.raises(server._RefusedError):
                    await node.launch({**params, **altered})
            if when == "launch":
                executable.write_text("#!/bin/sh\nexit 1\n")
                with pytest.raises(server._RefusedError, match="unsupported_build"):
                    await node.launch(params)
            else:
                await node.launch(params)
                task = node.channels[1]
                token = task.dispatch.token.agent_token()
                with pytest.raises(server._RefusedError):
                    await node.stdin({"channel": 1, "data": "bypass"})
                with pytest.raises(server._RefusedError):
                    await node.launch({**params, "channel": 2})
                if when == "cancel":
                    await node.cancel({"channel": 1})
                elif when == "revoke":
                    await node.gateway_request(protocol.MODEL_GRANT_REVOKE, grant.target.to_wire())
                elif when == "worker":
                    worker._process.kill()
                else:
                    await node.frame(_line(1, "initialize", protocolVersion=1))
                await task._exit_task
                assert token not in (task.record / "stderr.log").read_text()
                assert not list(node.daemon.gateway_config.directory.glob("opencode-*"))
            assert not worker.has_grants
            if when == "worker":
                worker = node.daemon.gateway = loopback_worker(
                    tmp_path / "recovered", node.daemon.root, grant.plan.endpoint
                )
            status = await worker.status(grant.target)
            expected = {"launch": "failed", "initialize": "failed", "worker": "interrupted"}.get(when, "cancelled")
            assert (status.status, status.grant_status) == (expected, "released")
    finally:
        await node.daemon.end_all()
