"""Exercise configured gateway dispatch through a relay, real OpenCode and a loopback Chat service."""

from __future__ import annotations

import asyncio
import hashlib
import json
import os
import secrets
import sys
from functools import partial
from pathlib import Path

import pytest
from aiohttp import web

from raven.acp_client import remote
from raven.acp_client.pool import AcpConnectionPool
from raven.agent.subagent.backends import build_third_party_backend
from raven.agent.subagent.backends.gateway_host import refresh_gateway_menu
from raven.agent.subagent.presets import third_party_subagent_preset
from raven.config.schema import Config
from raven.node import bundle, client
from raven.node.gateway_process import GatewayProcess
from raven.node.model_gateway import ConfigApply, Device, RoutePlan
from raven.ops import remote_path
from raven.providers.gateway_keys import GatewayKeys, ProviderKeyPolicy
from tests.integration.test_opencode_gateway_real_process import _Provider

pytestmark = [pytest.mark.integration, pytest.mark.skipif(sys.platform != "linux", reason="Linux Node gateway")]


def _worker(path, root, endpoint):
    path.write_text(f"""#!{sys.executable} -I
import asyncio, sys
from raven.providers.model_gateway import outbound, transport
from raven.node.gateway_worker import main

async def fixture_endpoint(url, **kwargs):
    if url != "https://models.invalid/v1":
        raise ValueError
    return {endpoint!r}
outbound.approve_endpoint = transport.approve_endpoint = fixture_endpoint
sys.argv = sys.argv[3:]
asyncio.run(main())
""")
    path.chmod(0o700)
    return GatewayProcess(path, root=root)


@pytest.mark.production_timing
async def test_configured_opencode_detach_and_reconcile(tmp_path, monkeypatch):
    from raven.node import server

    executable = Path(os.environ.get("RAVEN_TEST_OPENCODE_BIN", ""))
    if not executable.is_file():
        pytest.skip("Set RAVEN_TEST_OPENCODE_BIN to OpenCode 1.18.25")
    home = tmp_path / "host"
    monkeypatch.setenv("RAVEN_HOME", str(home))
    monkeypatch.setenv("LAB_KEY", secrets.token_hex(32))
    root = tmp_path / "node"
    root.mkdir(mode=0o700)
    work = tmp_path / "work"
    workspace = work / "instance"
    workspace.mkdir(parents=True)
    provider = _Provider(workspace)
    app = web.Application()
    app.router.add_post("/v1/chat/completions", provider.__call__)
    runner = web.AppRunner(app, handler_cancellation=True, shutdown_timeout=1)
    await runner.setup()
    await web.TCPSite(runner, "127.0.0.1", 0).start()
    local = f"http://127.0.0.1:{runner.addresses[0][1]}/v1"
    daemon = server.Daemon(root)
    daemon._env = {"PATH": str(executable.parent)}
    daemon.gateway = _worker(tmp_path / "worker", root, local)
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
        "https://models.invalid/v1",
        ("chat", "models"),
        ("tools", "streaming", "parallel_tools"),
        65536,
        4096,
    )
    directory = daemon.gateway_config.directory
    directory.mkdir(mode=0o700)
    with executable.open("rb") as binary:
        digest = hashlib.file_digest(binary, "sha256").hexdigest()
    policy = directory / "policy.json"
    policy.write_text(
        json.dumps(
            {
                "device": device.to_wire(),
                "authorized": True,
                "local_tools": ["read"],
                "endpoints": [plan.endpoint],
                "opencode_sha256": digest,
            }
        )
    )
    policy.chmod(0o600)
    keys = GatewayKeys(home / "model-gateway" / "keys.sqlite3", authority_id=device.authority_id)
    keys.add(ProviderKeyPolicy("key", "custom", "alice", (device,), ("custom/demo",)))
    (home / "model-gateway" / "host.json").write_text(
        json.dumps(
            {
                "subject": "alice",
                "devices": [{"local_tools": ["read"], "catalogue": ConfigApply(device, 1, (plan,)).to_wire()}],
            }
        )
    )
    cfg = Config.model_validate(
        {
            "providers": {
                "custom": {"apiKeyEnv": "LAB_KEY", "apiBase": plan.endpoint, "protocol": "chat", "models": ["demo"]}
            },
            "subagents": {
                "agents": [
                    {
                        **third_party_subagent_preset("opencode"),
                        "machine": "lab",
                        "remoteCwd": str(work),
                        "ravenModel": {"provider": "custom", "model": "custom/demo"},
                        "ravenModelTransport": "gateway",
                    }
                ]
            },
        }
    )
    row = cfg.subagents.agents[0]
    target = remote.Machine("lab", "lab", {})
    link = client.NodePool(strict_host_key=True, heartbeat_s=0.1, backoff_s=(0.1,))
    monkeypatch.setattr(client, "_GATEWAY_POOL", link)
    monkeypatch.setattr(remote_path, "nodes", lambda: link)
    monkeypatch.setattr(remote, "machine", lambda _: target)
    monkeypatch.setattr("raven.config.loader.load_config", lambda *a, **k: cfg)

    def prepare(machine):
        argv = [sys.executable, "-I", "-m", "raven.node", "--attach", "--dir", str(root)]
        return target, root / "relay.log", argv, {"PATH": os.defpath, "HOME": str(root)}, bundle.install_name()

    monkeypatch.setattr(link, "_prepare", prepare)
    pool = AcpConnectionPool()
    socket = server.socket_path(root)
    server.own_dir(socket.parent)
    async with await asyncio.start_unix_server(partial(server._connection, daemon), path=socket):
        try:
            menu = await refresh_gateway_menu(row, cfg)
            assert len(menu["gateway_choices"]) == 1, menu
            assert len(keys.audit()) == 1
            backend = build_third_party_backend(row, pool=pool)
            async with asyncio.timeout(45), asyncio.TaskGroup() as group:
                turn = group.create_task(
                    backend.run(
                        "HOLD READ both files.",
                        task_id="dispatch",
                        workspace=home,
                        instance="instance",
                        session_key="session",
                        executor=None,
                    )
                )
                await provider.started.wait()
                node = link._nodes["lab"]
                await link._lost("lab", node, "synthetic detach")
                provider.release.set()
            assert "RAVEN_GATEWAY_OK" in turn.result()
            assert len(provider.calls) == 3
            assert all(key == "first" for key, _ in provider.calls)
            assert all(proof in json.dumps(provider.calls) for proof in provider.proofs.values())
            for _ in range(2):
                await link.sync_model_gateway("lab", device=device, keys=keys)
            assert len(keys.usage(device)) == 3
            assert len(keys.audit()) == 2
        finally:
            provider.release.set()
            await pool.close_all()
            await link.close_all()
            await daemon.end_all()
            await runner.cleanup()
            socket.unlink(missing_ok=True)
