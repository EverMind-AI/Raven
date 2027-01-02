"""Check the optional gateway handshake and Node supervisor failure boundaries."""

from __future__ import annotations

import io
import sys
from unittest.mock import AsyncMock

import pytest

from raven.node import bundle, protocol
from raven.node.client import NodeError, NodePool
from raven.node.gateway_process import GatewayProcess, GatewayUnavailableError

CAPABILITY = protocol.MODEL_GATEWAY_CAPABILITY


def _hello():
    return {"protocol": protocol.MODEL_GATEWAY_PROTOCOL, "digest": bundle.digest(), "capabilities": [CAPABILITY]}


@pytest.mark.parametrize("field", ["protocol", "digest", "capabilities", "worker_digest", "worker_packages"])
async def test_host_requires_a_matching_worker_and_code(monkeypatch, field):
    identity = bundle.gateway_identity()
    reply = {**_hello(), "capabilities": {CAPABILITY: identity}}
    if field == "worker_digest":
        identity["digest"] = "wrong"
    elif field == "worker_packages":
        identity["requirements"] = []
    else:
        reply[field] = None
    pool = NodePool()
    monkeypatch.setattr(pool, "call", AsyncMock(return_value=reply))
    with pytest.raises(NodeError, match="Upgrade"):
        await pool.model_gateway_available("box")


@pytest.mark.skipif(sys.platform == "win32", reason="The daemon needs POSIX sockets")
async def test_negotiate_on_demand_without_upgrading_the_base_protocol(tmp_path, monkeypatch):
    from raven.node import server

    daemon = server.Daemon(tmp_path)
    node = server.Node(io.BytesIO(), daemon)
    pool = NodePool()
    probe = AsyncMock(return_value=None)
    monkeypatch.setattr(daemon.gateway, "probe", probe)

    async def request(machine, method, params):
        assert (machine, method) == ("box", protocol.HELLO)
        return await node.hello(params)

    monkeypatch.setattr(pool, "call", request)
    assert "capabilities" not in await pool.hello("box")
    for changes in ({"digest": "wrong"}, {"capabilities": []}, {"protocol": 99}):
        reply = await server.handle({"id": 1, "method": protocol.HELLO, "params": {**_hello(), **changes}}, node)
        assert "error" in reply
    probe.assert_not_called()
    assert not await pool.model_gateway_available("box")
    probe.return_value = bundle.gateway_identity()
    assert await pool.model_gateway_available("box")
    answer = await node.hello(_hello())
    assert not answer["managed_launch"]
    assert "base_url" not in answer
    probe.side_effect = GatewayUnavailableError("internal detail")
    reply = await server.handle({"id": 1, "method": protocol.HELLO, "params": _hello()}, node)
    assert "upgrade" in reply["error"]["message"]
    assert "internal detail" not in str(reply)
    assert (await pool.hello("box"))["protocol"] == 6


async def test_missing_component_is_not_a_base_node_failure(tmp_path):
    gateway = GatewayProcess(tmp_path / "missing")
    assert await gateway.probe() is None
    with pytest.raises(GatewayUnavailableError):
        await gateway.start()
    await gateway.close()


@pytest.mark.parametrize("valid", [True, False])
def test_optional_environment_is_verified_before_publication(tmp_path, monkeypatch, valid):
    import subprocess
    from types import SimpleNamespace

    from raven.node import gateway_install

    monkeypatch.setattr(gateway_install, "sys", SimpleNamespace(prefix=str(tmp_path), executable=sys.executable))
    indexes = []
    identity = bundle.gateway_identity()

    def run(args, **kwargs):
        if args[1] == "venv":
            from pathlib import Path

            Path(args[-1]).mkdir()
            return subprocess.CompletedProcess(args, 0)
        assert args[1:3] == ["pip", "install"]
        assert args[-2:] == identity["requirements"]
        indexes.append(kwargs["env"]["UV_DEFAULT_INDEX"])
        return subprocess.CompletedProcess(args, int(len(indexes) == 1))

    def packages(args, **kwargs):
        assert args[1:3] == ["-I", "-c"]
        return str(args[0].parents[1])

    monkeypatch.setattr(gateway_install, "subprocess", SimpleNamespace(run=run, check_output=packages))
    monkeypatch.setattr(gateway_install, "_verified", lambda python, expected: valid and expected == identity)
    destination = tmp_path / "gateway"
    if valid:
        for _ in range(2):
            gateway_install.provision("uv", identity, ["mirror", "primary"])
        assert (destination / "raven-node.pth").read_text().strip() == str(tmp_path / "lib")
    else:
        with pytest.raises(RuntimeError, match="verification"):
            gateway_install.provision("uv", identity, ["mirror", "primary"])
        assert not destination.exists()
    assert not list(tmp_path.glob(".gateway-*"))
    assert indexes == ["mirror", "primary"]
