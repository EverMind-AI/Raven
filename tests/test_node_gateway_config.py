"""Exercise Raven node policy, revision ordering and the v7 configuration handshake."""

from __future__ import annotations

import asyncio
import io
import json
import sys
from dataclasses import replace
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from raven.node import bundle, protocol
from raven.node.client import NodeError, NodePool
from raven.node.model_gateway import ConfigApplied, ConfigApply, ContractError, Device, RoutePlan

pytestmark = pytest.mark.skipif(sys.platform != "linux", reason="Persistent Linux Raven node")

DEVICE = Device("authority", "installation", "lab")
PLAN = RoutePlan(
    DEVICE,
    7,
    "opencode",
    "1.18.25",
    "gateway",
    "custom",
    "custom/text",
    "text",
    "text",
    "chat",
    "chat",
    "https://models.example.test/v1",
    ("chat", "models"),
    ("streaming", "tools"),
    32768,
    4096,
)
CONFIG = ConfigApply(DEVICE, 7, (PLAN,))
APPLY = protocol.MODEL_CONFIG_APPLY


def _hello():
    return {
        "protocol": 7,
        "digest": bundle.digest(),
        "capabilities": [protocol.MODEL_GATEWAY_CAPABILITY],
        "component": bundle.gateway_identity(),
    }


def _policy(path, **changes):
    data = {"device": DEVICE.to_wire(), "authorized": True, "opencode_sha256": "0" * 64, "endpoints": [PLAN.endpoint]}
    path.write_text(json.dumps({**data, **changes}))
    path.chmod(0o600)


@pytest.fixture
def daemon(tmp_path, monkeypatch):
    from raven.node import gateway_config, server

    daemon = server.Daemon(tmp_path)
    directory = daemon.gateway_config.directory
    directory.mkdir(mode=0o700)
    _policy(directory / "policy.json")
    monkeypatch.setattr(daemon.gateway, "probe", AsyncMock(return_value=bundle.gateway_identity()))
    monkeypatch.setattr(daemon.gateway, "check_endpoint", AsyncMock(return_value=True))
    monkeypatch.setattr(daemon, "env", AsyncMock(return_value={"PATH": "/usr/bin"}))
    monkeypatch.setattr(gateway_config, "_check_build", lambda path, policy: None)
    return daemon


async def _call(node, method=APPLY, params=None, request_id=1):
    from raven.node import server

    return await server.handle(
        {
            "jsonrpc": "2.0",
            "id": request_id,
            "method": method,
            "params": CONFIG.to_wire() if params is None else params,
        },
        node,
    )


@pytest.fixture
async def node(daemon):
    from raven.node import server

    node = server.Node(io.BytesIO(), daemon)
    await node.hello({"protocol": 6})
    assert (await node.hello(_hello()))["device"] == DEVICE.to_wire()
    return node


async def test_requires_both_handshakes_on_the_same_persistent_link(daemon, node):
    from raven.node import server

    other = server.Node(io.BytesIO(), daemon)
    assert "device" not in await other.hello(_hello())
    assert (await _call(other))["error"]["message"] == "device_unauthorized"
    await other.hello({"protocol": 6})
    assert (await _call(other))["error"]["message"] == "device_unauthorized"
    for component in (None, {**bundle.gateway_identity(), "requirements": []}):
        assert "device" not in await other.hello({**_hello(), "component": component})
        assert (await _call(other))["error"]["message"] == "device_unauthorized"
    assert await _call(node, request_id=None) is None
    daemon.gateway.check_endpoint.assert_not_called()
    daemon.gateway.probe.return_value = None
    assert (await _call(node))["error"]["message"] == "gateway_unavailable"
    assert "device" not in await node.hello(_hello())
    daemon.gateway.probe.return_value = bundle.gateway_identity()
    assert (await _call(node))["error"]["message"] == "device_unauthorized"
    daemon.ephemeral = True
    assert "error" in await _call(other, protocol.HELLO, _hello())
    assert "error" in await _call(other)
    daemon.gateway.check_endpoint.assert_not_called()


async def test_only_config_apply_enabled(node):
    for method in (
        protocol.MODEL_GRANT_INSTALL,
        protocol.MODEL_GRANT_REVOKE,
        protocol.DISPATCH_STATUS,
        protocol.USAGE_PULL,
        protocol.USAGE_ACK,
    ):
        assert (await _call(node, method))["error"]["code"] == -32601


@pytest.mark.parametrize("issue", ["missing", "mode", "dir_mode", "link", "dir_link", "not_true", "no_id", "unknown"])
async def test_policy_is_provisioned_locally_and_rechecked_for_retries(daemon, node, issue):
    assert "result" in await _call(node)
    directory = daemon.gateway_config.directory
    path = directory / "policy.json"
    if issue == "missing":
        path.unlink()
    elif issue == "mode":
        path.chmod(0o644)
    elif issue == "dir_mode":
        directory.chmod(0o755)
    elif issue == "link":
        path.symlink_to(path.rename(directory / "alias"))
    elif issue == "dir_link":
        directory.symlink_to(directory.rename(directory.with_name("alias")))
    else:
        _policy(path, **{"not_true": {"authorized": 1}, "no_id": {"device": {}}, "unknown": {"key": "secret"}}[issue])
    assert (await _call(node))["error"]["message"] == "device_unauthorized"
    assert "device" not in await node.hello({**_hello(), "device": DEVICE.to_wire(), "authorized": True})


@pytest.mark.parametrize("method", [protocol.WRITE, protocol.EDIT])
async def test_file_tools_cannot_provision_or_change_gateway_state(daemon, node, method):
    directory = daemon.gateway_config.directory
    alias = daemon.root / "alias"
    alias.symlink_to(directory)
    for path in (alias / "policy.json", directory / "new.json"):
        params = {
            "path": str(path),
            "roots": [str(daemon.root)],
            "content": "{}",
            "old_text": "true",
            "new_text": "false",
        }
        assert (await _call(node, method, params))["error"]["message"] == "operation_denied"
    assert daemon.gateway_config.device() == DEVICE


@pytest.mark.parametrize("location", ["device", "outer", "plan"])
async def test_unknown_and_credential_fields_never_reach_disk_or_errors(node, daemon, location):
    params = CONFIG.to_wire()
    target = {"device": params["device"], "outer": params, "plan": params["plans"][0]}[location]
    target["api_key"] = "forbidden"
    reply = await _call(node, params=params)
    assert reply["error"]["message"] == "invalid_message"
    assert "forbidden" not in str(reply)
    daemon.gateway.check_endpoint.assert_not_called()
    assert [p.name for p in daemon.gateway_config.directory.iterdir()] == ["policy.json"]


@pytest.mark.parametrize("field", ["authority_id", "installation_id", "machine"])
async def test_device_bound_to_verified_identity(node, field):
    other = replace(DEVICE, **{field: "another"})
    assert (await _call(node, params=ConfigApply(other, 8, ()).to_wire()))["error"]["message"] == "device_mismatch"


@pytest.mark.parametrize(
    ("change", "reason"),
    [
        ({"preset": "codex"}, "unsupported_build"),
        ({"build": "unknown"}, "unsupported_build"),
        ({"endpoint": "https://wrong.example.test"}, "endpoint_denied"),
        ({"capabilities": ()}, "unsupported_capability"),
        ({"max_output_tokens": None}, "unsupported_capability"),
        ({"client_model": "different"}, "model_unavailable"),
        ({"upstream_protocol": "responses"}, "unsupported_protocol"),
    ],
)
async def test_reject_unverified_plan_before_network(node, daemon, change, reason):
    request = replace(CONFIG, plans=(replace(PLAN, **change),))
    assert (await _call(node, params=request.to_wire()))["error"]["message"] == reason
    daemon.gateway.check_endpoint.assert_not_called()


async def test_atomic_replace_clear_and_recovery(node, daemon, monkeypatch):
    from raven.node import gateway_config

    expected = ConfigApplied(DEVICE, 7).to_wire()
    assert (await _call(node))["result"] == expected
    recovered = gateway_config.GatewayConfig(daemon.root)
    recovered.verify(PLAN)
    snapshot = recovered._path(DEVICE)
    inode = snapshot.stat().st_ino
    assert snapshot.stat().st_mode & 0o777 == 0o600
    assert json.loads(snapshot.read_bytes()) == CONFIG.to_wire()
    assert (await _call(node))["result"] == expected
    assert snapshot.stat().st_ino == inode
    daemon.gateway.check_endpoint.assert_awaited_once_with(PLAN.endpoint)
    for revision in (7, 6):
        reply = await _call(node, params=ConfigApply(DEVICE, revision, ()).to_wire())
        assert reply["error"]["message"] == "stale_revision"
    clear = ConfigApply(DEVICE, 8, ()).to_wire()

    def fail(*args):
        raise OSError("private detail")

    with monkeypatch.context() as patch:
        patch.setattr(gateway_config.os, "replace", fail)
        assert (await _call(node, params=clear))["error"]["message"] == "gateway_unavailable"
    recovered.verify(PLAN)
    assert len(list(recovered.directory.iterdir())) == 2
    assert (await _call(node, params=clear))["result"]["revision"] == 8
    with pytest.raises(ContractError, match="stale_revision"):
        recovered.verify(PLAN)
    assert (await _call(node))["error"]["message"] == "stale_revision"
    snapshot.write_text("{")
    assert (await _call(node))["error"]["message"] == "gateway_unavailable"


async def test_late_network_validation_cannot_roll_back_newer_revision(node, daemon):
    waiting, resume = asyncio.Event(), asyncio.Event()

    async def slow(endpoint):
        waiting.set()
        await resume.wait()
        return True

    daemon.gateway.check_endpoint.side_effect = slow
    pending = asyncio.create_task(_call(node))
    await asyncio.wait_for(waiting.wait(), 5)
    try:
        assert (await _call(node, params=ConfigApply(DEVICE, 8, ()).to_wire()))["result"]["revision"] == 8
    finally:
        resume.set()
    assert (await pending)["error"]["message"] == "stale_revision"


@pytest.mark.parametrize(
    "invalid", ["machine", "device", "peer", "unauthorized", "missing", "revision", "receipt", "extra"]
)
async def test_host_checks_before_sending_and_before_accepting_receipt(monkeypatch, invalid):
    pool = NodePool()
    other = replace(DEVICE, installation_id="other")
    hello = {
        **_hello(),
        "capabilities": {protocol.MODEL_GATEWAY_CAPABILITY: bundle.gateway_identity()},
        "device": DEVICE.to_wire(),
    }
    receipt = ConfigApplied(DEVICE, 7).to_wire()
    if invalid == "peer":
        hello["device"] = other.to_wire()
    elif invalid == "unauthorized":
        del hello["device"]
    elif invalid == "missing":
        hello["capabilities"] = {}
    elif invalid == "revision":
        receipt["revision"] = 9
    elif invalid == "receipt":
        receipt["device"] = other.to_wire()
    elif invalid == "extra":
        receipt["api_key"] = "secret"
    client = SimpleNamespace(request=AsyncMock(side_effect=[hello, receipt]))
    link = SimpleNamespace(client=client, target=SimpleNamespace(label="lab"), calls=0)
    monkeypatch.setattr(pool, "_acquire", AsyncMock(return_value=link))
    with pytest.raises(NodeError) as error:
        await pool.apply_model_config(
            "other" if invalid == "machine" else "lab", CONFIG, device=other if invalid == "device" else DEVICE
        )
    assert "secret" not in str(error.value)
    if invalid in ("machine", "device"):
        client.request.assert_not_called()
    elif invalid in ("peer", "unauthorized", "missing"):
        assert client.request.await_count == 1
    else:
        assert client.request.await_count == 2


def test_known_build_matches_the_host_planner():
    from raven.agent.subagent.backends.model_reuse import _MODEL_BUILDS
    from raven.node.gateway_config import OPENCODE_BUILD

    assert OPENCODE_BUILD == _MODEL_BUILDS["opencode"][1]


async def test_removed_policy_during_network_check_prevents_activation(node, daemon):
    directory = daemon.gateway_config.directory

    async def revoke(endpoint):
        _policy(directory / "policy.json", authorized=False)
        return True

    daemon.gateway.check_endpoint.side_effect = revoke
    assert (await _call(node))["error"]["message"] == "device_unauthorized"
    assert [p.name for p in directory.iterdir()] == ["policy.json"]


async def test_accept_new_sequence_for_a_reinstalled_machine_only_after_renegotiating(node, daemon):
    assert "result" in await _call(node)
    device = replace(DEVICE, installation_id="new")
    _policy(daemon.gateway_config.directory / "policy.json", device=device.to_wire())
    new = ConfigApply(device, 1, ()).to_wire()
    assert (await _call(node, params=new))["error"]["message"] == "device_mismatch"
    await node.hello(_hello())
    assert (await _call(node, params=new))["result"]["revision"] == 1
    assert len(list(daemon.gateway_config.directory.iterdir())) == 3


async def test_cancelled_endpoint_check_drains_the_worker_reply(monkeypatch):
    from raven.node.gateway_process import GatewayProcess

    gateway = GatewayProcess()
    waiting, resume, drained = asyncio.Event(), asyncio.Event(), asyncio.Event()

    async def request(command):
        waiting.set()
        await resume.wait()
        drained.set()
        return {"approved": True}

    monkeypatch.setattr(gateway, "_request", request)
    task = asyncio.create_task(gateway.check_endpoint(PLAN.endpoint))
    await asyncio.wait_for(waiting.wait(), 5)
    task.cancel()
    resume.set()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert drained.is_set()
