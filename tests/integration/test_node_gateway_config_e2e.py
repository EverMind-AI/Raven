"""Drive public configuration sync through the real relay, daemon socket and optional worker."""

from __future__ import annotations

import asyncio
import hashlib
import json
import os
import sys
from dataclasses import replace
from functools import partial
from pathlib import Path

import pytest

from raven.acp_client import remote
from raven.node import bundle, protocol
from raven.node.client import NodeError, NodePool
from raven.node.gateway_process import GatewayProcess
from raven.node.model_gateway import ConfigApplied, ConfigApply, Device, RoutePlan

pytestmark = [pytest.mark.integration, pytest.mark.skipif(sys.platform != "linux", reason="Linux Raven node")]


async def test_config_through_relay_survives_disconnect_and_rejects_local_endpoints(tmp_path, monkeypatch):
    from raven.node import server
    from raven.node.gateway_config import GatewayConfig

    device = Device("authority", "installation", "lab")
    plan = RoutePlan(
        device,
        1,
        "opencode",
        "1.18.25",
        "gateway",
        "custom",
        "custom/text",
        "text",
        "text",
        "chat",
        "chat",
        "https://8.8.8.8/v1",
        ("chat", "models"),
        ("streaming", "tools"),
        32768,
        4096,
    )
    blocked = ("https://localhost/v1", "http://127.0.0.1:6000", "https://[::ffff:127.0.0.1]", "https://169.254.169.254")
    agent = tmp_path / "opencode"
    agent.write_text('#!/bin/sh\n[ "$1" = --version ] && [ -z "$SYNTHETIC_PROVIDER_KEY" ] || exit 1\necho 1.18.25\n')
    agent.chmod(0o700)
    daemon = server.Daemon(tmp_path)
    daemon.gateway = GatewayProcess(Path(sys.executable))
    daemon._env = {"PATH": str(tmp_path), "SYNTHETIC_PROVIDER_KEY": "not-for-discovery"}
    directory = daemon.gateway_config.directory
    directory.mkdir(mode=0o700)
    policy = directory / "policy.json"

    def provision():
        policy.write_text(
            json.dumps(
                {
                    "device": device.to_wire(),
                    "authorized": True,
                    "opencode_sha256": hashlib.sha256(agent.read_bytes()).hexdigest(),
                    "endpoints": [plan.endpoint, *blocked],
                }
            )
        )
        policy.chmod(0o600)

    def prepare(machine):
        argv = [sys.executable, "-I", "-m", "raven.node", "--attach", "--dir", str(tmp_path)]
        return (
            remote.Machine(machine, machine, {}),
            tmp_path / "relay.log",
            argv,
            dict(os.environ),
            bundle.install_name(),
        )

    pool = NodePool()
    monkeypatch.setattr(pool, "_prepare", prepare)
    config = ConfigApply(device, 1, (plan,))
    socket = server.socket_path(tmp_path)
    server.own_dir(socket.parent)
    async with await asyncio.start_unix_server(partial(server._connection, daemon), path=socket):
        try:
            assert (await pool.hello("lab"))["protocol"] == 6
            assert await pool.model_gateway_available("lab")
            with pytest.raises(NodeError, match="device_unauthorized"):
                await pool.apply_model_config("lab", config, device=device)
            provision()
            expected = ConfigApplied(device, 1)
            assert await pool.apply_model_config("lab", config, device=device) == expected
            await pool.close_all()
            assert await pool.apply_model_config("lab", config, device=device) == expected
            for endpoint in blocked:
                proposal = replace(plan, endpoint=endpoint, revision=2)
                with pytest.raises(NodeError, match="endpoint_denied"):
                    await pool.apply_model_config("lab", ConfigApply(device, 2, (proposal,)), device=device)
            newer = ConfigApply(device, 2, (replace(plan, revision=2),))
            agent.write_text("#!/bin/sh\necho 1.18.24\n")
            for update_digest in (False, True):
                if update_digest:
                    provision()
                with pytest.raises(NodeError, match="unsupported_build"):
                    await pool.apply_model_config("lab", newer, device=device)
            GatewayConfig(tmp_path).verify(plan)
            assert all(b"not-for-discovery" not in path.read_bytes() for path in directory.iterdir())
            assert await pool.call("lab", protocol.PING, {"t": 3}) == {"t": 3}
        finally:
            await pool.close_all()
            await daemon.end_all()
            socket.unlink(missing_ok=True)
