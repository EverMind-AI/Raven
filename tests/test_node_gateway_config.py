"""Exercise Raven node policy, revision ordering and the v7 configuration handshake."""

from __future__ import annotations

import asyncio
import io
import json
import secrets
import sys
from dataclasses import replace
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest

from raven.acp_client import remote
from raven.acp_client.client import AcpClient
from raven.acp_client.protocol import AcpConnectionError, AcpProtocolError, AcpRemoteError, AcpTimeoutError
from raven.config.schema import Config
from raven.node import bundle, protocol
from raven.node.client import ChannelEndpoint, NodeError, NodePool, _GatewayClient
from raven.node.model_gateway import (
    ConfigApplied,
    ConfigApply,
    ContractError,
    Device,
    DispatchStatus,
    Grant,
    GrantInstall,
    RoutePlan,
    TokenUsage,
    UsageAck,
    UsageBatch,
    UsageEvent,
    UsagePull,
)
from raven.providers.gateway_keys import GatewayKeys, ProviderKeyPolicy
from raven.providers.model_gateway.credentials import CredentialStore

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


async def test_usage_transport_requires_a_verified_device_and_typed_request(node):
    for method in (
        protocol.USAGE_PULL,
        protocol.USAGE_ACK,
    ):
        assert (await _call(node, method))["error"]["message"] == "invalid_message"
        peer = replace(DEVICE, installation_id="new")
        request = UsagePull(peer, 0) if method == protocol.USAGE_PULL else UsageAck(peer, 1)
        assert (await _call(node, method, request.to_wire()))["error"]["message"] == "device_mismatch"
        assert await _call(node, method, request.to_wire(), request_id=None) is None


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


@pytest.fixture
async def grants(node, daemon, tmp_path_factory, monkeypatch):
    from raven.node import server

    workspace = tmp_path_factory.mktemp("workspace")
    pool = NodePool(strict_host_key=True)
    store = CredentialStore(DEVICE, verify=daemon.gateway_config.verify)
    monkeypatch.setattr(
        daemon.gateway, "install", AsyncMock(side_effect=lambda delivery, **kwargs: store.install(delivery))
    )
    monkeypatch.setattr(daemon.gateway, "status", AsyncMock(side_effect=store.status))
    monkeypatch.setattr(daemon.gateway, "revoke", AsyncMock(side_effect=store.release))
    assert "result" in await _call(node)
    secret = secrets.token_urlsafe(32)
    keys = GatewayKeys(workspace / "host.db", authority_id=DEVICE.authority_id)
    keys.add(ProviderKeyPolicy("key", PLAN.provider, "alice", (DEVICE,), (PLAN.stored_model,)))
    section = {"apiBase": PLAN.endpoint, "protocol": "chat", "models": [PLAN.wire_model], "apiKey": secret}
    params = dict(
        keys=keys,
        subject="alice",
        device=DEVICE,
        workspace=str(workspace),
        task="task",
        dispatch_id="dispatch",
        config=Config.model_validate({"providers": {PLAN.provider: section}}),
    )
    methods = []

    async def write(line):
        frame = json.loads(line)
        method = frame["method"]
        methods.append(method)
        assert (secret.encode() in line) == (method == protocol.MODEL_GRANT_INSTALL)
        reply = await server.handle(frame, node)
        assert secret not in str(reply)
        client._resolve(reply)

    client = _GatewayClient(name="lab", endpoint=SimpleNamespace(returncode=None, write=write))
    link = SimpleNamespace(client=client, target=SimpleNamespace(label="lab"), calls=0, channels={})
    monkeypatch.setattr(pool, "_acquire", AsyncMock(return_value=link))
    return SimpleNamespace(
        params=params, pool=pool, secret=secret, methods=methods, client=client, keys=keys, workspace=workspace
    )


def test_strict_ssh_does_not_accept_a_first_contact_or_reuse_a_master(monkeypatch, tmp_path):
    target = remote.Machine("lab", "lab", {"host": "example.test", "port": 22, "key": "key", "user": "user"})
    monkeypatch.setattr(remote, "machine", lambda machine: target)
    monkeypatch.setattr(remote, "ssh_log_path", lambda machine: tmp_path / "ssh.log")
    argv = NodePool(strict_host_key=True)._prepare("lab")[2]
    assert "ControlPath=none" in argv
    assert "StrictHostKeyChecking=yes" in argv
    assert "StrictHostKeyChecking=accept-new" not in argv
    assert "StrictHostKeyChecking=accept-new" in NodePool()._prepare("lab")[2]


@pytest.mark.parametrize(
    "reason",
    [
        "trust",
        "subject",
        "peer",
        "build",
        "network",
        "workspace",
        "task",
        "stale",
        "capability",
        "journal",
        "echo",
    ],
)
async def test_failed_preflight_never_issues_or_transmits_a_key(grants, daemon, node, monkeypatch, reason):
    from raven.node import gateway_config

    plan, pool, params = PLAN, grants.pool, grants.params
    if reason == "trust":
        pool = NodePool()
    elif reason == "subject":
        params["subject"] = "other"
    elif reason == "peer":
        _policy(
            daemon.gateway_config.directory / "policy.json", device=replace(DEVICE, installation_id="other").to_wire()
        )
    elif reason == "build":
        monkeypatch.setattr(gateway_config, "_check_build", Mock(side_effect=ContractError()))
    elif reason == "network":
        daemon.gateway.check_endpoint.return_value = False
    elif reason == "workspace":
        params["workspace"] = str(daemon.root)
    elif reason == "task":
        daemon.record_dir("task").mkdir()
    elif reason == "stale":
        plan = replace(plan, revision=6)
    elif reason == "capability":
        monkeypatch.setattr(
            node,
            "hello",
            AsyncMock(
                return_value={
                    **_hello(),
                    "device": DEVICE.to_wire(),
                    "capabilities": {protocol.MODEL_GATEWAY_CAPABILITY: bundle.gateway_identity()},
                }
            ),
        )
    elif reason == "journal":
        grants.client._journal = Mock()
    elif reason == "echo":
        monkeypatch.setattr(
            node, "gateway_request", AsyncMock(return_value=Grant(plan, "x", "task", "g", "key", 1).to_wire())
        )
    with pytest.raises(NodeError):
        await pool.install_model_grant("lab", plan, **params)
    assert not grants.keys.issued(DEVICE, "dispatch")
    assert len(grants.keys.audit()) == 1
    assert protocol.MODEL_GRANT_INSTALL not in grants.methods
    daemon.gateway.install.assert_not_called()


async def test_gateway_dispatch_separates_sessions_and_dag_attempts(grants, monkeypatch):
    from raven.acp_client import gateway_dispatch
    from raven.agent.subagent import activity
    from raven.agent.subagent.backends import build_third_party_backend
    from raven.agent.subagent.backends.gateway_host import HostPolicy
    from raven.agent.subagent.presets import third_party_subagent_preset
    from raven.ops import remote_path

    cfg = grants.params["config"]
    row = {
        **third_party_subagent_preset("opencode"),
        "machine": "lab",
        "ravenModelTransport": "gateway",
        "ravenModel": {"provider": PLAN.provider, "model": PLAN.stored_model},
    }
    agent = build_third_party_backend(Config.model_validate({"subagents": {"agents": [row]}}).subagents.agents[0])
    policy = HostPolicy(grants.workspace, "alice", CONFIG, None, ())
    monkeypatch.setattr(gateway_dispatch, "execution", lambda _: (policy, PLAN, cfg, grants.keys))
    monkeypatch.setattr(gateway_dispatch, "synchronize", AsyncMock())
    monkeypatch.setattr(remote, "machine", lambda _: remote.Machine("lab", "lab", {}))
    monkeypatch.setattr(remote_path, "nodes", lambda: grants.pool)
    monkeypatch.setattr(grants.pool, "session_dir", AsyncMock(return_value=(str(grants.workspace), 0)))

    async def dispatch(session):
        result = await agent._dispatch_machine("worker", "review", session, None, None)
        return result.managed.dispatch_id

    first = await dispatch("one")
    assert first == await dispatch("one")
    assert first != await dispatch("two")
    with activity.collecting(live_key="dag:run:review"):
        attempt = await dispatch("one")
        assert attempt == await dispatch("one")
    with activity.collecting(live_key="dag:run:review"):
        assert attempt != await dispatch("one")


async def test_gateway_rotation_during_sync_uses_current_source(grants, daemon, monkeypatch):
    from raven.acp_client import gateway_dispatch
    from raven.agent.subagent.backends.gateway_host import HostPolicy
    from raven.config import loader

    cfg = grants.params["config"]
    updated = cfg.model_copy(deep=True)
    rotated = secrets.token_urlsafe(32)
    updated.providers.custom.api_key = rotated
    policy = HostPolicy(grants.workspace, "alice", CONFIG, None, ())
    monkeypatch.setattr(gateway_dispatch, "execution", lambda _: (policy, PLAN, cfg, grants.keys))

    async def synchronize(_):
        monkeypatch.setattr(loader, "load_config", lambda: updated)
        grants.keys.rotate("key")

    monkeypatch.setattr(gateway_dispatch, "synchronize", synchronize)
    dispatch = await gateway_dispatch.GatewayDispatch.prepare(
        SimpleNamespace(name="OpenCode", machine="lab"), grants.pool, str(grants.workspace), "dispatch"
    )
    receipt = Mock()

    async def install(delivery, **kwargs):
        receipt(delivery.grant.key_version, delivery.upstream_key() == rotated)
        return await daemon.gateway.install(delivery)

    monkeypatch.setattr(grants.client, "install_grant", install)
    async with dispatch.lifecycle():
        await dispatch._install()
        receipt.assert_called_once_with(2, True)
        grants.keys.note_session(dispatch.grant, "session", "task")
    assert not grants.keys.abandoned_installs(DEVICE)


@pytest.mark.parametrize("installed", [False, True])
async def test_abandoned_install_reconciles_after_restart_without_resend(grants, daemon, monkeypatch, installed):
    pool, keys = grants.pool, grants.keys
    install = grants.client.install_grant

    async def lose_receipt(delivery, **kwargs):
        if installed:
            await install(delivery, **kwargs)
        raise AcpConnectionError("lost")

    monkeypatch.setattr(grants.client, "install_grant", lose_receipt)
    monkeypatch.setattr(pool, "_confirm_install", AsyncMock(side_effect=NodeError("offline")))
    other = GatewayKeys(grants.workspace / "host.db", authority_id=DEVICE.authority_id)
    with keys.install_owner(DEVICE, "dispatch"):
        with pytest.raises(NodeError, match="offline"):
            await pool.install_model_grant("lab", PLAN, new_dispatch=True, **grants.params)
        assert other.abandoned_installs(DEVICE) == ()
        with pytest.raises(ContractError, match="dispatch_conflict"), other.install_owner(DEVICE, "dispatch"):
            pytest.fail("a second owner must not claim the install")
    (grant,) = other.abandoned_installs(DEVICE)
    daemon.gateway.pull = AsyncMock(return_value=UsageBatch(()))
    await pool.sync_model_gateway("lab", keys=other, device=DEVICE)
    assert not other.abandoned_installs(DEVICE)
    assert grants.methods.count(protocol.MODEL_GRANT_INSTALL) == int(installed)
    assert daemon.gateway.revoke.await_count == int(installed)
    assert (await daemon.gateway.status(grant.target)).grant_status == ("released" if installed else "unknown")


async def test_repeated_dispatch_only_confirms_matching_binding(grants, daemon):
    pool, params = grants.pool, grants.params
    first, second = await asyncio.gather(*(pool.install_model_grant("lab", PLAN, **params) for _ in range(2)))
    assert first == second
    assert grants.methods.count(protocol.MODEL_GRANT_INSTALL) == grants.methods.count(protocol.DISPATCH_STATUS) == 1
    assert set(first.to_wire()) == {"task", "grant_id", "key_version", "status"}
    grant = grants.keys.issued(DEVICE, "dispatch")
    assert grant.task == first.task
    for plan, change in [
        (PLAN, {"task": "another"}),
        (PLAN, {"subject": "another"}),
        (PLAN, {"workspace": "/another"}),
        (replace(PLAN, revision=8), {}),
    ]:
        with pytest.raises(NodeError):
            await pool.install_model_grant("lab", plan, **(params | change))
    grants.keys.rotate("key")
    with pytest.raises(NodeError, match="dispatch_conflict"):
        await pool.install_model_grant("lab", PLAN, **params)
    assert daemon.gateway.install.await_count == 1
    assert not daemon.tasks


async def test_unknown_receipt_does_not_reissue_after_host_restart(grants, monkeypatch):
    params = grants.params
    pool = grants.pool
    monkeypatch.setattr(grants.client, "install_grant", AsyncMock(side_effect=AcpConnectionError("lost")))
    for _ in range(2):
        with pytest.raises(NodeError, match="gateway_unavailable"):
            await pool.install_model_grant("lab", PLAN, **params)
        params["keys"] = GatewayKeys(grants.workspace / "host.db", authority_id=DEVICE.authority_id)
    grants.client.install_grant.assert_awaited_once()
    assert grants.methods.count(protocol.DISPATCH_STATUS) == 2
    assert len(grants.keys.audit()) == 2


async def test_control_install_is_never_an_ordinary_request_notification_or_journal_entry(grants):
    delivery = GrantInstall(Grant(PLAN, "dispatch", "task", "grant", "key", 1), grants.secret)
    params = {**delivery.grant.to_wire(), "api_key": grants.secret}
    journal = Mock()
    grants.client._journal = journal
    with pytest.raises(NodeError):
        await grants.pool.call("lab", protocol.MODEL_GRANT_INSTALL, params)
    with pytest.raises(ContractError):
        await grants.client.install_grant(delivery, timeout=1)
    client = AcpClient(name="agent", endpoint=grants.client.endpoint, journal=journal)
    assert not hasattr(client, "install_grant")
    for send in (client.request, client.notify):
        with pytest.raises(AcpProtocolError):
            await send(protocol.MODEL_GRANT_INSTALL, params)
    journal.note.assert_not_called()
    assert not grants.methods


@pytest.mark.parametrize("failure", ["write", "receipt", "refusal"])
async def test_install_exceptions_carry_only_public_codes(grants, failure):
    client = grants.client
    delivery = GrantInstall(Grant(PLAN, "dispatch", "task", "grant", "key", 1), grants.secret)

    async def write(line):
        if failure == "write":
            raise RuntimeError(line)
        reply = (
            {"error": {"code": -1, "message": grants.secret}}
            if failure == "refusal"
            else {"result": {"echo": grants.secret}}
        )
        client._resolve({"id": json.loads(line)["id"], **reply})

    client.endpoint.write = write
    with pytest.raises((ContractError, AcpConnectionError)) as exc:
        await client.install_grant(delivery, timeout=1)
    assert grants.secret not in repr(exc.value)
    assert exc.value.__context__ is None and exc.value.__cause__ is None
    assert not client._pending


async def test_install_bound_to_preflight_and_rechecks_catalogue(grants, daemon, node):
    grant = Grant(PLAN, "dispatch", "task", "grant", "key", 1)
    params = {**grant.to_wire(), "api_key": grants.secret}
    install = protocol.MODEL_GRANT_INSTALL
    assert (await _call(node, install, params))["error"]["message"] == "operation_denied"
    preflight = {"grant": grant.to_wire(), "workspace": str(grants.workspace)}
    assert (await _call(node, protocol.MODEL_GRANT_PREFLIGHT, preflight))["result"] == grant.to_wire()
    assert await _call(node, install, params, request_id=None) is None
    assert (await _call(node, install, {**params, "key_version": 2}))["error"]["message"] == "operation_denied"
    assert (await _call(node, install, params, request_id=grants.secret))["id"] is None
    await _call(node, params=ConfigApply(DEVICE, 8, ()).to_wire())
    assert (await _call(node, install, params))["error"]["message"] == "stale_revision"
    daemon.gateway.install.assert_not_called()
    assert not daemon.tasks


async def test_ordinary_launch_cannot_claim_a_reserved_task(node, daemon, monkeypatch):
    monkeypatch.setattr(daemon.gateway, "reserves", lambda task: task == "reserved")
    result = await _call(node, protocol.AGENT_LAUNCH, {"channel": 1, "task": "reserved"})
    assert result["error"]["message"] == "dispatch_conflict"
    assert not daemon.tasks and not daemon.record_dir("reserved").exists()


def _usage(grant, seq, request_id):
    return UsageEvent(
        DEVICE,
        seq,
        grant.dispatch_id,
        request_id,
        1,
        PLAN.revision,
        PLAN.provider,
        PLAN.wire_model,
        "completed",
        TokenUsage(100, 20) if seq == 1 else None,
        grant.grant_id,
        grant.key_id,
        grant.key_version,
    )


async def test_offline_revoke_precedes_usage_and_ack_loss_never_rebooks(grants, daemon, monkeypatch):
    pool, keys = grants.pool, grants.keys
    await pool.install_model_grant("lab", PLAN, **grants.params)
    grant = keys.issued(DEVICE, "dispatch")
    keys.note_session(grant, "session", "task")
    keys.disable(grant.key_id)
    pool._acquire.side_effect = NodeError("offline")
    with pytest.raises(NodeError):
        await pool.revoke_model_grant("lab", grant.target, device=DEVICE, keys=keys)
    assert keys.gateway_status(DEVICE)["revocation"] == "pending"
    assert keys.gateway_status(DEVICE)["issuance_stopped"]
    assert (await daemon.gateway.status(grant.target)).grant_status == "installed"
    pool._acquire.side_effect = None
    batch = UsageBatch((_usage(grant, 1, "first"), _usage(grant, 2, "second")))
    daemon.gateway.pull = AsyncMock(side_effect=lambda request: UsageBatch(batch.events[request.after :]))
    daemon.gateway.ack = AsyncMock(side_effect=[RuntimeError("lost"), UsageAck(DEVICE, 2), UsageAck(DEVICE, 2)])
    ledger = AsyncMock()
    monkeypatch.setattr("raven.token_wise.usage_tracker.record_delegated_usage", ledger)
    reopened = GatewayKeys(grants.workspace / "host.db", authority_id=DEVICE.authority_id)
    with pytest.raises(NodeError):
        await pool.sync_model_gateway("lab", keys=reopened, device=DEVICE)
    assert grants.methods.index(protocol.MODEL_GRANT_REVOKE) < grants.methods.index(protocol.USAGE_PULL)
    assert reopened.gateway_status(DEVICE)["revocation"] == "revoked"
    assert reopened.usage(DEVICE) == batch.events
    assert (await daemon.gateway.status(grant.target)).grant_status == "released"
    for _ in range(2):
        assert await pool.sync_model_gateway("lab", keys=reopened, device=DEVICE) == UsageAck(DEVICE, 2)
    assert [c.args[0] for c in daemon.gateway.ack.await_args_list] == [UsageAck(DEVICE, 2)] * 3
    assert ledger.await_count == 2
    assert [c.kwargs["counts_known"] for c in ledger.await_args_list] == [True, False]
    assert all(c.kwargs["root"] == "session" for c in ledger.await_args_list)
    assert grants.methods.count(protocol.MODEL_GRANT_INSTALL) == 1
    assert grants.secret.encode() not in (grants.workspace / "host.db").read_bytes()


async def test_reject_gaps_conflicts_and_failed_transactions_before_ack(grants, daemon):
    pool, keys = grants.pool, grants.keys
    await pool.install_model_grant("lab", PLAN, **grants.params)
    grant = keys.issued(DEVICE, "dispatch")
    first, second = _usage(grant, 1, "first"), _usage(grant, 2, "second")
    daemon.gateway.ack = AsyncMock()
    for events in (
        (second,),
        (first, replace(second, seq=3)),
        (first, replace(second, key_version=99)),
        (first, replace(second, request_id=first.request_id)),
    ):
        daemon.gateway.pull = AsyncMock(return_value=UsageBatch(events))
        with pytest.raises(NodeError):
            await pool.sync_model_gateway("lab", keys=keys, device=DEVICE)
        assert not keys.usage(DEVICE)
    daemon.gateway.ack.assert_not_called()
    pull = UsagePull(DEVICE, 0)
    for _ in range(2):
        assert keys.ingest(pull, UsageBatch((first, second))) == UsageAck(DEVICE, 2)
    with pytest.raises(ContractError):
        keys.ingest(pull, UsageBatch((replace(first, status="failed"), second)))
    assert keys.usage(DEVICE) == (first, second)


async def test_terminal_counts_and_delivery_both_required_for_result_ack(grants, daemon):
    pool, keys = grants.pool, grants.keys
    await pool.install_model_grant("lab", PLAN, **grants.params)
    grant = keys.issued(DEVICE, "dispatch")
    daemon.gateway.pull = AsyncMock(return_value=UsageBatch(()))
    daemon.ack_result = Mock(side_effect=[ContractError(), None])
    keys.note_result(grant, counts=(5, 8))
    await pool.sync_model_gateway("lab", keys=keys, device=DEVICE)
    daemon.ack_result.assert_not_called()
    keys.note_result(grant, delivered=True)
    for _ in range(3):
        await pool.sync_model_gateway("lab", keys=keys, device=DEVICE)
    assert daemon.ack_result.call_count == 2
    daemon.ack_result.assert_called_with(grant, after=5, stderr_after=8)
    assert not keys.pending_results(DEVICE)


@pytest.mark.parametrize("action", ["revoke", "reconcile"])
async def test_control_retries_without_a_pending_result(grants, daemon, monkeypatch, action):
    pool, keys = grants.pool, grants.keys
    daemon.gateway.pull = AsyncMock(return_value=UsageBatch(()))
    monkeypatch.setattr(pool, "_backoff_s", (0.01,))
    if action == "revoke":
        await pool.install_model_grant("lab", PLAN, **grants.params)
        grant = keys.issued(DEVICE, "dispatch")
    else:
        grant = keys.issue(
            PLAN, **{k: v for k, v in grants.params.items() if k != "keys"}, grant_id="abandoned", track_install=True
        ).grant
    assert not keys.pending_results(DEVICE)
    original = pool._gateway_node
    online = asyncio.Event()

    async def offline_once(*args, **kwargs):
        if not online.is_set():
            online.set()
            raise NodeError("offline")
        return await original(*args, **kwargs)

    monkeypatch.setattr(pool, "_gateway_node", offline_once)
    try:
        if action == "revoke":
            with pytest.raises(NodeError, match="offline"):
                await pool.revoke_model_grant("lab", grant.target, device=DEVICE, keys=keys)
        else:
            pool.schedule_gateway_sync(DEVICE, keys)
        async with asyncio.timeout(5):
            while keys.has_pending_sync(DEVICE):
                await asyncio.sleep(0.01)
        await asyncio.gather(*pool._sync_tasks)
        assert not pool._control_retries
        method = protocol.MODEL_GRANT_REVOKE if action == "revoke" else protocol.DISPATCH_RECONCILE
        assert grants.methods.count(method) == 1
        assert protocol.AGENT_ATTACH not in grants.methods
    finally:
        await pool.close_all()


async def test_result_ack_retries_without_a_new_dispatch(grants, daemon, monkeypatch):
    pool, keys = grants.pool, grants.keys
    await pool.install_model_grant("lab", PLAN, **grants.params)
    grant = keys.issued(DEVICE, "dispatch")
    keys.note_result(grant, counts=(5, 8), delivered=True)
    daemon.gateway.pull = AsyncMock(return_value=UsageBatch(()))
    attempted = asyncio.Event()

    def acknowledge(*args, **kwargs):
        if daemon.ack_result.call_count == 1:
            raise ContractError()
        attempted.set()

    daemon.ack_result = Mock(side_effect=acknowledge)
    monkeypatch.setattr(pool, "_backoff_s", (0.01,))
    try:
        pool.schedule_gateway_sync(DEVICE, keys)
        await asyncio.wait_for(attempted.wait(), 5)
        await asyncio.gather(*pool._sync_tasks)
        assert not keys.pending_results(DEVICE)
        assert not pool._control_retries
        assert grants.methods.count(protocol.RESULT_ACK) == 2
        assert protocol.AGENT_ATTACH not in grants.methods
    finally:
        await pool.close_all()


async def test_delivered_result_recovers_lost_exit_before_ack_on_reconnect(grants, daemon):
    pool, keys = grants.pool, grants.keys
    await pool.install_model_grant("lab", PLAN, **grants.params)
    grant = keys.issued(DEVICE, "dispatch")
    daemon.gateway.pull = AsyncMock(return_value=UsageBatch(()))
    record = daemon.record_dir(grant.task)
    record.mkdir()
    path = record / "task.json"
    info = dict(task=grant.task, target=grant.target.to_wire(), state="running", frames=0, stderr_lines=0)
    path.write_text(json.dumps(info))
    keys.note_result(grant, delivered=True)
    reopened = GatewayKeys(grants.workspace / "host.db", authority_id=DEVICE.authority_id)
    pool._acquire.return_value.channels[1] = SimpleNamespace(grant=grant)
    await pool.sync_model_gateway("lab", keys=reopened, device=DEVICE)
    assert protocol.RESULT_STATUS not in grants.methods
    pool._acquire.return_value.channels.clear()
    await pool.sync_model_gateway("lab", keys=reopened, device=DEVICE)
    assert reopened.pending_results(DEVICE) == ((grant, None, None),)
    assert protocol.RESULT_ACK not in grants.methods
    path.write_text(json.dumps({**info, "state": "exited", "frames": 4, "stderr_lines": 2}))
    await pool.sync_model_gateway("lab", keys=reopened, device=DEVICE)
    assert json.loads(path.read_text())["result_ack"] is True
    assert not reopened.pending_results(DEVICE)
    assert grants.methods.count(protocol.RESULT_STATUS) == 2
    assert grants.methods.count(protocol.RESULT_ACK) == 1
    assert protocol.AGENT_ATTACH not in grants.methods


@pytest.mark.parametrize("accepted", [False, True])
async def test_reconcile_serializes_with_prompt_acceptance(grants, daemon, accepted):
    pool, keys = grants.pool, grants.keys
    await pool.install_model_grant("lab", PLAN, **grants.params)
    grant = keys.issued(DEVICE, "dispatch")
    dispatch = SimpleNamespace(prompt=None, terminal=None)
    lock = asyncio.Lock()
    task = SimpleNamespace(target=grant.target, dispatch=dispatch, end=Mock(), _dispatch_lock=lock)
    daemon.tasks[grant.task] = task
    entered = asyncio.Event()
    pending = DispatchStatus(grant.target, grant.task, "pending", "installed")
    settled = (
        replace(pending, status="accepted")
        if accepted
        else replace(pending, status="cancelled", grant_status="released")
    )

    async def status(target):
        assert target == grant.target
        if not entered.is_set():
            entered.set()
            return pending
        return settled

    daemon.gateway.status.side_effect = status
    async with lock:
        outcome = asyncio.create_task(
            pool._call_node("lab", pool._acquire.return_value, protocol.DISPATCH_RECONCILE, grant.target.to_wire())
        )
        await asyncio.wait_for(entered.wait(), 3)
        assert not outcome.done()
        if accepted:
            dispatch.prompt = 3
    assert await outcome == settled.to_wire()
    if accepted:
        daemon.gateway.revoke.assert_not_called()
        task.end.assert_not_called()
        assert dispatch.terminal is None
    else:
        daemon.gateway.revoke.assert_awaited_once_with(grant.target)
        task.end.assert_called_once()
        assert dispatch.terminal == "cancelled"


@pytest.mark.parametrize("state", ["lost", "exited"])
def test_failed_startup_without_prompt_has_no_turn_result(daemon, state):
    record = daemon.record_dir("startup")
    record.mkdir()
    path = record / "task.json"
    info = dict(state=state, target={"dispatch_id": "startup"}, result_ack=False, prompt_id=None, accepted=False)
    path.write_text(json.dumps(info))
    assert not daemon.unconfirmed_results()
    path.write_text(json.dumps({**info, "prompt_id": 3}))
    assert daemon.unconfirmed_results()


@pytest.fixture
def managed(grants, daemon, monkeypatch):
    from raven.acp_client.gateway_dispatch import GatewayDispatch
    from raven.agent.subagent.backends.gateway_host import HostPolicy

    policy = HostPolicy(grants.workspace, "alice", CONFIG, None, ())
    pool = grants.pool
    dispatch = GatewayDispatch(
        "OpenCode", str(grants.workspace), "dispatch", pool, policy, PLAN, grants.params["config"], grants.keys
    )
    link = pool._acquire.return_value
    link.next_channel = 1
    link.target = remote.Machine("lab", "lab", {})
    pool._nodes["lab"] = link
    pool._backoff_s = (0,)
    exchange = grants.client.request
    daemon.gateway.pull = AsyncMock(return_value=UsageBatch(()))

    async def request(method, params, **kwargs):
        if method in (protocol.AGENT_LAUNCH, protocol.AGENT_ATTACH):
            assert params["target"] == dispatch.grant.target.to_wire()
            assert not {"command", "env"}.intersection(params)
            return {"pid": 123}
        if method == protocol.AGENT_FRAME:
            return DispatchStatus(dispatch.grant.target, dispatch.task, "accepted", "installed").to_wire()
        if method == protocol.AGENT_CANCEL:
            return {}
        return await exchange(method, params, **kwargs)

    monkeypatch.setattr(grants.client, "request", AsyncMock(side_effect=request))
    return dispatch


@pytest.mark.parametrize("fault", ["database", "component", "probe", "policy", "busy", "attach_busy", "disconnect"])
async def test_temporary_verification_failure_keeps_accepted_turn_parked(managed, grants, daemon, monkeypatch, fault):
    import sqlite3

    pool = managed.link
    link = pool._nodes["lab"]
    async with managed.lifecycle():
        binding = {}
        model = managed.model(binding)
        assert model.models == ("raven-gateway/text",) and binding["RAVEN_CONNECTOR_MODEL_BINDING"]
        endpoint = await managed.launch()
        grants.keys.note_session(managed.grant, "session", "task")
        await endpoint.write(b'{"method":"session/prompt","id":3}')
        endpoint.feed_frame("before", 1)
        endpoint.detach("relay down")
        link.channels.clear()
        pool._parked["lab"] = [endpoint]
        status = DispatchStatus(managed.grant.target, endpoint.task, "accepted", "installed")
        daemon.gateway.status.return_value = status
        daemon.gateway.status.side_effect = None
        if fault == "database":
            monkeypatch.setattr(
                grants.keys, "issued", Mock(side_effect=[sqlite3.OperationalError("database is locked"), managed.grant])
            )
        elif fault == "component":
            daemon.gateway.probe.return_value = None
        elif fault == "probe":
            from raven.node.gateway_process import GatewayUnavailableError

            daemon.gateway.probe.side_effect = GatewayUnavailableError("unavailable")
        elif fault == "policy":
            from raven.node import gateway_config

            read = gateway_config._read

            def interrupted(path):
                monkeypatch.setattr(gateway_config, "_read", read)
                raise OSError("transient policy read error")

            monkeypatch.setattr(gateway_config, "_read", interrupted)
        elif fault == "busy":
            daemon.gateway.status.side_effect = [RuntimeError("busy"), status]
        elif fault == "attach_busy":
            original = link.client.request.side_effect

            async def unavailable(method, params, **kwargs):
                if method == protocol.AGENT_ATTACH:
                    link.client.request.side_effect = original
                    raise AcpRemoteError(method, protocol.BUSY, "busy")
                return await original(method, params, **kwargs)

            link.client.request.side_effect = unavailable
        else:
            link.heartbeat, link.streams = None, {}
            sibling = ChannelEndpoint(link.client, 2, target=link.target, agent="other")
            pool._parked["lab"].append(sibling)
            monkeypatch.setattr(link.client, "close", AsyncMock())
            request = link.client.request.side_effect

            async def cut(method, params, **kwargs):
                if method == protocol.DISPATCH_STATUS:
                    link.client.request.side_effect = request
                    raise AcpTimeoutError("relay down", method=method)
                return await request(method, params, **kwargs)

            link.client.request.side_effect = cut
        await pool._reattach("lab")
        assert endpoint.offline and endpoint.returncode is None
        assert pool._parked["lab"] == ([endpoint, sibling] if fault == "disconnect" else [endpoint])
        if fault == "component":
            daemon.gateway.probe.return_value = bundle.gateway_identity()
        if fault == "probe":
            daemon.gateway.probe.side_effect = None
        if fault == "disconnect":
            assert "lab" not in pool._nodes
            sibling.exited(0)
            pool._nodes["lab"] = link
        await asyncio.wait_for(pool._reconnects["lab"], 2)
        await asyncio.gather(*pool._sync_tasks)
        assert not endpoint.offline and endpoint.returncode is None and not pool._parked.get("lab")
        assert link.channels == {endpoint.channel: endpoint}
        sent = [c.args[0] for c in link.client.request.await_args_list]
        assert sent.count(protocol.AGENT_FRAME) == 1
        assert sent.count(protocol.AGENT_ATTACH) == (2 if fault == "attach_busy" else 1)
        assert protocol.AGENT_CANCEL not in sent
        daemon.gateway.revoke.assert_not_called()
        assert grants.methods.count(protocol.MODEL_GRANT_INSTALL) == 1
        await pool._notified(
            link.channels, "lab", protocol.AGENT_FRAME, dict(channel=endpoint.channel, n=2, line="after")
        )
        assert await endpoint.readline() == b"before\n"
        assert await endpoint.readline() == b"after\n"


@pytest.mark.parametrize("outcome", ["accepted", "pending", "unavailable", "offline", "mismatch", "invalid"])
async def test_lost_prompt_receipt_never_replays_inference(managed, grants, daemon, outcome):
    async with managed.lifecycle():
        endpoint = await managed.launch()
        grants.keys.note_session(managed.grant, "session", "task")
        original = grants.client.request.side_effect
        accepted = DispatchStatus(managed.grant.target, endpoint.task, "accepted", "installed")
        daemon.gateway.status.side_effect = None
        daemon.gateway.status.return_value = accepted

        async def lose(method, params, **kwargs):
            if method == protocol.AGENT_FRAME:
                if outcome == "invalid":
                    return {}
                if outcome == "offline":
                    endpoint.detach("offline")
                if outcome in ("unavailable", "offline"):
                    daemon.gateway.status.side_effect = [RuntimeError("not ready"), accepted]
                if outcome == "mismatch":
                    daemon.gateway.status.return_value = replace(
                        accepted, target=replace(accepted.target, grant_id="x")
                    )
                if outcome == "pending":
                    daemon.gateway.status.side_effect = [replace(accepted, status="pending"), accepted]
                raise AcpTimeoutError("lost receipt", method=method)
            return await original(method, params, **kwargs)

        grants.client.request.side_effect = lose
        frame = b'{"method":"session/prompt","id":3}'
        if outcome in ("invalid", "mismatch"):
            with pytest.raises(BrokenPipeError):
                await endpoint.write(frame)
        else:
            await endpoint.write(frame)
            if outcome == "offline":
                with pytest.raises(BrokenPipeError):
                    await endpoint.write(frame)
            elif outcome != "accepted":
                assert endpoint.detached and endpoint._prompt_uncertain
                await asyncio.wait_for(managed.link._reconnects["lab"], 2)
                await asyncio.gather(*managed.link._sync_tasks)
            assert outcome == "offline" or not endpoint._prompt_uncertain
        assert not endpoint._pending
        assert sum(c.args[0] == protocol.AGENT_FRAME for c in grants.client.request.await_args_list) == 1
        daemon.gateway.revoke.assert_not_called()


@pytest.mark.parametrize("stream", ["feed_frame", "feed_stderr"])
async def test_managed_pickup_rejects_replay_gap(managed, grants, daemon, stream):
    await managed._install()
    grants.keys.note_session(managed.grant, "session", "task")
    daemon.gateway.status.side_effect = None
    daemon.gateway.status.return_value = DispatchStatus(managed.grant.target, managed.task, "completed", "released")
    endpoint, _ = await managed.link.attach(
        "lab", managed.task, name="OpenCode", grant=managed.grant, keys=grants.keys, after=5, stderr_after=5
    )
    await asyncio.gather(*managed.link._sync_tasks)
    getattr(endpoint, stream)("missing line six", 7)
    assert endpoint.ended().startswith("Incomplete managed")
    assert endpoint.received == endpoint.stderr_received == 5
    assert not grants.keys.pending_results(DEVICE)


@pytest.mark.parametrize("phase", ["install", "handshake", "shutdown"])
async def test_managed_startup_cleanup_respects_ownership(managed, grants, daemon, monkeypatch, phase):
    class Stopped(Exception):
        pass

    async def stop_before_receipt(*args, **kwargs):
        raise Stopped

    with pytest.raises(Stopped):
        async with managed.lifecycle():
            if phase == "install":
                monkeypatch.setattr(grants.client, "install_grant", stop_before_receipt)
            await managed.launch()
            monkeypatch.setattr(remote, "leaving", lambda: phase == "shutdown")
            raise Stopped

    await asyncio.gather(*managed.link._sync_tasks)
    if phase == "install":
        assert not grants.keys.abandoned_installs(DEVICE)
        daemon.gateway.install.assert_not_called()
    elif phase == "handshake":
        daemon.gateway.revoke.assert_awaited_once_with(managed.grant.target)
        assert grants.keys.gateway_status(DEVICE)["revocation"] == "revoked"
    else:
        daemon.gateway.revoke.assert_not_called()
        assert (await daemon.gateway.status(managed.grant.target)).grant_status == "installed"


async def test_cancellation_during_install_waits_for_ownership_before_cleanup(managed, grants, daemon, monkeypatch):
    entered, resume = asyncio.Event(), asyncio.Event()
    install = grants.client.install_grant

    async def hold(*args, **kwargs):
        entered.set()
        await resume.wait()
        return await install(*args, **kwargs)

    async def launch():
        async with managed.lifecycle():
            await managed.launch()

    monkeypatch.setattr(grants.client, "install_grant", hold)
    task = asyncio.create_task(launch())
    await asyncio.wait_for(entered.wait(), 2)
    task.cancel()
    resume.set()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert not managed.endpoint and not grants.keys.abandoned_installs(DEVICE)
    daemon.gateway.revoke.assert_awaited_once_with(managed.grant.target)


async def test_gateway_exit_counts_wait_for_confirmed_delivery(managed, grants, daemon):
    pool = managed.link
    async with managed.lifecycle():
        endpoint = await managed.launch()
        grants.keys.note_session(managed.grant, "session", "task")
        await endpoint.write(b'{"method":"session/prompt","id":3}')
        endpoint.feed_frame("response", 1)
        endpoint.feed_stderr("diagnostic", 1)
        channels = pool._nodes["lab"].channels
        await pool._notified(channels, "lab", protocol.AGENT_EXIT, {"channel": endpoint.channel, "rc": 0})
        await asyncio.gather(*pool._sync_tasks)
        assert not channels and endpoint.returncode == 0
        assert not grants.keys.pending_results(DEVICE)
        grants.keys.note_result(managed.grant, delivered=True)
        assert grants.keys.pending_results(DEVICE) == ((managed.grant, 1, 1),)
        daemon.ack_result = Mock()
        await pool.sync_model_gateway("lab", keys=grants.keys, device=DEVICE)
        daemon.ack_result.assert_called_once_with(managed.grant, after=1, stderr_after=1)


@pytest.mark.parametrize("fault", ["device", "task", "registry", "peer", "reconcile"])
async def test_pickup_rejects_conflicting_grant_without_attaching(managed, grants, daemon, monkeypatch, fault):
    await managed._install()
    grant = managed.grant
    grants.keys.note_session(grant, "session", "task")
    peer = replace(grant.target, grant_id="another")
    pending = DispatchStatus(grant.target, grant.task, "pending", "installed")
    conflict = replace(pending, target=peer)
    if fault == "registry":
        monkeypatch.setattr(grants.keys, "issued", Mock(return_value=None))
    if fault == "peer":
        daemon.gateway.status.side_effect = [conflict]
    if fault == "reconcile":
        daemon.gateway.status.side_effect = [pending]
        monkeypatch.setattr(daemon, "reconcile", AsyncMock(return_value=conflict))
    with pytest.raises(NodeError, match="device_mismatch|dispatch_conflict"):
        await managed.link.attach(
            "other" if fault == "device" else "lab",
            "other" if fault == "task" else managed.task,
            name="OpenCode",
            grant=grant,
            keys=grants.keys,
        )
    assert not managed.link._nodes["lab"].channels
    assert all(c.args[0] != protocol.AGENT_ATTACH for c in grants.client.request.await_args_list)
    daemon.gateway.revoke.assert_not_called()


async def test_managed_channel_refuses_command_and_env_overrides(managed, grants):
    pool = managed.link
    await pool.require_managed_gateway(DEVICE)
    assert await pool.apply_model_config("lab", CONFIG, device=DEVICE) == ConfigApplied(DEVICE, CONFIG.revision)
    await managed._install()
    for command, env in [("other", {}), ("", {"PATH": "other"})]:
        with pytest.raises(NodeError, match="operation_denied"):
            await pool.open_channel(
                "lab",
                name=managed.name,
                command=command,
                env=env,
                cwd=managed.workspace,
                task=managed.task,
                grant=managed.grant,
                keys=grants.keys,
            )
    assert not pool._nodes["lab"].channels


async def test_gateway_control_refuses_other_device_before_io(grants):
    pool = grants.pool
    peer = replace(DEVICE, installation_id="other")
    grant = Grant(PLAN, "dispatch", "task", "grant", "key", 1)
    with pytest.raises(NodeError, match="device_mismatch"):
        await pool.dispatch_status("lab", grant.target, device=peer)
    with pytest.raises(NodeError, match="device_mismatch"):
        await pool.revoke_model_grant("lab", grant.target, device=peer, keys=grants.keys)
    with pytest.raises(NodeError, match="invalid_message"):
        await pool.install_model_grant("lab", replace(PLAN, device=peer), **grants.params)
    with pytest.raises(NodeError, match="invalid_message"):
        await pool.apply_model_config("lab", CONFIG.to_wire(), device=DEVICE)
    pool._acquire.assert_not_called()


async def test_corrupt_or_stale_receipts_never_reopen_or_confirm_a_grant(grants, daemon):
    pool, keys = grants.pool, grants.keys
    await pool.install_model_grant("lab", PLAN, **grants.params)
    grant = keys.issued(DEVICE, "dispatch")
    original = grants.client.request
    response = {}

    async def corrupt(method, params, **kwargs):
        if method in (protocol.MODEL_GRANT_REVOKE, protocol.DISPATCH_STATUS):
            return response
        return await original(method, params, **kwargs)

    grants.client.request = corrupt
    with pytest.raises(NodeError, match="invalid_message"):
        await pool.dispatch_status("lab", grant.target, device=DEVICE)
    response = DispatchStatus(grant.target, "different", "accepted", "installed").to_wire()
    with pytest.raises(NodeError, match="dispatch_conflict"):
        await pool.install_model_grant("lab", PLAN, **grants.params)
    response = dict(task=grant.task, grant_id="different", key_version=1, status="released")
    with pytest.raises(NodeError, match="grant_conflict"):
        await pool.revoke_model_grant("lab", grant.target, device=DEVICE, keys=keys)
    assert keys.pending_revocations(DEVICE) == (grant,)
    grants.client.request = original
    await pool.revoke_model_grant("lab", grant.target, device=DEVICE, keys=keys)
    with pytest.raises(NodeError, match="grant_closed"):
        await pool.install_model_grant("lab", PLAN, **grants.params)
    daemon.gateway.install.assert_awaited_once()


async def test_managed_reconnect_reconciles_without_replaying_prompt(grants, monkeypatch):
    pool, keys = grants.pool, grants.keys
    await pool.install_model_grant("lab", PLAN, **grants.params)
    grant = keys.issued(DEVICE, "dispatch")
    node = pool._acquire.return_value
    node.next_channel, node.channels = 1, {}
    endpoint = ChannelEndpoint(node.client, 1, target=node.target, agent="test", task=grant.task)
    endpoint.grant, endpoint.keys, endpoint._prompt_uncertain = grant, keys, True
    endpoint.feed_frame("one", 1)
    endpoint.feed_stderr("err", 1)
    monkeypatch.setattr(pool, "schedule_gateway_sync", Mock())
    pool._nodes["lab"] = node
    status = DispatchStatus(grant.target, grant.task, "accepted", "installed")
    called = []

    async def request(method, params, **kwargs):
        called.append(method)
        if method == protocol.HELLO:
            return {
                **_hello(),
                "capabilities": {"modelGatewayV1": bundle.gateway_identity()},
                "grant_install": True,
                "managed_launch": True,
                "device": DEVICE.to_wire(),
            }
        if method in (protocol.DISPATCH_STATUS, protocol.DISPATCH_RECONCILE):
            return status.to_wire()
        assert method == protocol.AGENT_ATTACH
        assert params["target"] == grant.target.to_wire()
        assert params["after"] == endpoint.received and params["stderr_after"] == 1
        endpoint.feed_frame("one", 1)
        endpoint.feed_stderr("err", 1)
        endpoint.feed_frame("two", 2)
        return {}

    monkeypatch.setattr(node.client, "request", request)
    for _ in range(2):
        pool._parked["lab"] = [endpoint]
        await pool._reattach("lab")
    assert not endpoint._prompt_uncertain
    assert called == [protocol.HELLO, protocol.DISPATCH_STATUS, protocol.AGENT_ATTACH] * 2
    assert await endpoint.readline() == b"one\n"
    assert await endpoint.readline() == b"two\n"
    assert await endpoint.readerr() == b"err\n"
    assert endpoint._frames.empty() and endpoint._stderr.empty()
    endpoint._prompt_uncertain = True
    status = replace(status, status="pending")
    pool._parked["lab"] = [endpoint]
    await pool._reattach("lab")
    assert endpoint.ended() and called[-1] == protocol.DISPATCH_RECONCILE


async def test_downgrade_requires_pause_drain_confirmations_and_explicit_migration(grants, daemon):
    pool, keys = grants.pool, grants.keys
    daemon.gateway.pull = AsyncMock(return_value=UsageBatch(()))
    old = Config.model_validate(
        {
            "subagents": {
                "agents": [
                    {
                        "kind": "acp",
                        "name": "OpenCode",
                        "preset": "opencode",
                        "command": "opencode acp",
                        "machine": "lab",
                        "ravenModelTransport": "gateway",
                        "ravenModel": {"provider": "custom", "model": PLAN.stored_model},
                    }
                ]
            }
        }
    )

    async def check(config):
        await pool.require_gateway_downgrade_ready("lab", device=DEVICE, keys=keys, config=config)

    with pytest.raises(NodeError, match="Pause"):
        await check(Config())
    keys.pause_device(DEVICE)
    pool._acquire.side_effect = NodeError("offline")
    with pytest.raises(NodeError, match="offline"):
        await check(Config())
    pool._acquire.side_effect = None
    daemon._starting.add("starting")
    with pytest.raises(NodeError, match="operation_denied"):
        await check(Config())
    daemon._starting.clear()
    record = daemon.record_dir("unconfirmed")
    record.mkdir()
    state = {"state": "exited", "target": {"dispatch_id": "held"}, "result_ack": False}
    (record / "task.json").write_text(json.dumps(state))
    with pytest.raises(NodeError, match="operation_denied"):
        await check(Config())
    (record / "task.json").write_text(json.dumps({**state, "result_ack": True}))
    daemon.gateway.usage_degraded = True
    with pytest.raises(NodeError, match="operation_denied"):
        await check(Config())
    daemon.gateway.usage_degraded = False
    with pytest.raises(NodeError, match="migrate"):
        await check(old)
    assert old.subagents.agents[0].raven_model_transport == "gateway"
    await check(Config())
    assert keys.paused(DEVICE)


@pytest.mark.parametrize("reattach", [False, True])
@pytest.mark.parametrize("stream", ["feed_frame", "feed_stderr"])
async def test_managed_attach_renews_the_deadline_only_on_new_output(managed, grants, monkeypatch, reattach, stream):
    from raven.node import client

    await managed._install()
    grant = managed.grant
    pool = managed.link
    node = pool._nodes["lab"]
    monkeypatch.setattr(pool, "_recover_gateway", AsyncMock())

    async def replay(method, params, *, timeout):
        assert method == protocol.AGENT_ATTACH and timeout is None
        endpoint = node.channels[params["channel"]]
        # Expire on the next loop tick unless accepting the next line renews the deadline.
        monkeypatch.setattr(client, "_ATTACH_TIMEOUT_S", 30)
        getattr(endpoint, stream)("line", 1)
        await asyncio.sleep(0)
        return {"rc": None}

    monkeypatch.setattr(node.client, "request", replay)
    monkeypatch.setattr(client, "_ATTACH_TIMEOUT_S", 0)
    if reattach:
        endpoint = ChannelEndpoint(node.client, 1, target=node.target, agent=managed.name, task=grant.task)
        endpoint.grant, endpoint.keys = grant, grants.keys
        endpoint.detach("offline")
        pool._parked["lab"] = [endpoint]
        await pool._reattach("lab")
        assert not endpoint.offline
    else:
        endpoint, _ = await pool.attach("lab", grant.task, name=managed.name, grant=grant, keys=grants.keys)
    assert endpoint.received + endpoint.stderr_received == 1
    assert endpoint._replay_timeout is None


async def test_duplicate_frames_do_not_keep_a_stalled_managed_attach_alive(managed, grants, monkeypatch):
    from raven.node import client

    await managed._install()
    grant = managed.grant
    pool = managed.link
    node = pool._nodes["lab"]
    monkeypatch.setattr(pool, "_recover_gateway", AsyncMock())
    monkeypatch.setattr(pool, "_lost", AsyncMock())
    monkeypatch.setattr(client, "_ATTACH_TIMEOUT_S", 0)

    async def stalled(method, params, *, timeout):
        assert method == protocol.AGENT_ATTACH and timeout is None
        endpoint = node.channels[params["channel"]]
        monkeypatch.setattr(client, "_ATTACH_TIMEOUT_S", 30)
        endpoint.feed_frame("duplicate", 1)
        endpoint.feed_stderr("duplicate", 1)
        await asyncio.sleep(0)
        pytest.fail("a duplicate renewed the timeout")

    monkeypatch.setattr(node.client, "request", stalled)
    with pytest.raises(NodeError, match="did not answer"):
        await pool.attach("lab", grant.task, name=managed.name, grant=grant, keys=grants.keys, after=1, stderr_after=1)
    pool._lost.assert_awaited_once()
    assert not node.channels


@pytest.mark.parametrize("failure", ["none", "output", "archive", "cancel"])
async def test_managed_dag_ack_follows_durable_output(managed, grants, monkeypatch, tmp_path, failure):
    from raven.acp_client import remote_runs
    from raven.acp_client.acp_agent import AcpAgentBackend, _OnMachine
    from raven.ops import remote_path
    from tests.test_subagent_dag_runner import _InMemBackend, parse_dag_spec, run_dag

    monkeypatch.setenv("RAVEN_HOME", str(tmp_path))
    monkeypatch.setattr(remote_runs, "gateway_keys", lambda _: grants.keys)
    monkeypatch.setattr(remote_path, "gateway_nodes", lambda: grants.pool)
    monkeypatch.setattr(grants.pool, "schedule_gateway_sync", Mock())
    link = grants.pool._nodes["lab"]
    remote_call = _OnMachine(link.target, managed.workspace, managed.workspace, 0, grants.pool, managed.launch, managed)
    agent = AcpAgentBackend(
        name="OpenCode", command="opencode acp", machine="lab", preset="opencode", gateway_config=True
    )
    monkeypatch.setattr(agent, "_dispatch_machine", AsyncMock(return_value=remote_call))
    monkeypatch.setattr(agent, "_open_session", AsyncMock(return_value=("session", False)))

    async def initialize(method, params):
        frame = json.loads(params["line"])
        assert frame["method"] == "initialize"
        info = {"name": "OpenCode", "version": PLAN.build}
        result = {"protocolVersion": 1, "agentInfo": info, "agentCapabilities": {}}
        managed.endpoint.feed_frame(json.dumps({"jsonrpc": "2.0", "id": frame["id"], "result": result}), 1)

    request = link.client.request.side_effect

    async def answer(method, params, **kwargs):
        status = await request(method, params, **kwargs)
        if method == protocol.AGENT_FRAME:
            frame = json.loads(params["line"])
            assert frame["method"] == "session/prompt" and status["status"] == "accepted"
            update = {"sessionUpdate": "agent_message_chunk", "content": {"type": "text", "text": "Persist me."}}
            data = {"sessionId": "session", "update": update}
            managed.endpoint.feed_frame(json.dumps({"jsonrpc": "2.0", "method": "session/update", "params": data}), 2)
            final = {"jsonrpc": "2.0", "id": frame["id"], "result": {"stopReason": "end_turn"}}
            managed.endpoint.feed_frame(json.dumps(final), 3)
            managed.endpoint.exited(0)
            grants.keys.note_result(managed.grant, counts=(3, 0))
        return status

    monkeypatch.setattr(link.client, "notify", initialize)
    link.client.request.side_effect = answer
    observed = []

    def check_pending(phase):
        (run,) = remote_runs.pending()
        assert run.grant == managed.grant and run.task_id == "review"
        assert not grants.keys.result_delivered(run.grant)
        assert not remote_runs.claim(run.task)
        observed.append(phase)

    async def postprocess(*args, **kwargs):
        check_pending("postprocess")
        if failure == "cancel":
            raise asyncio.CancelledError()

    monkeypatch.setattr(agent, "_book_usage", postprocess)

    class Storage(_InMemBackend):
        async def write_file(self, path, data):
            if path.endswith(".out.md") and b"Persist me." in data:
                phase = "archive" if ".attempt-" in path else "output"
                check_pending(phase)
                if failure == phase:
                    raise OSError("disk full")
            await super().write_file(path, data)

    graph = parse_dag_spec(
        {
            "task_summary": "test",
            "nodes": [{"id": "review", "subagent": "OpenCode", "node_summary": "test", "prompt_template": "hello"}],
        }
    )
    result = await run_dag(
        graph,
        resolve=lambda _: agent,
        backend=Storage(),
        workdir=str(tmp_path),
        run_root="/hist/mas_dag",
        nodes_root="/hist/nodes",
        history_root="/hist",
        session_key="tui:session",
    )
    assert observed == ["postprocess", "output", "archive"][: {"cancel": 1, "output": 2}.get(failure, 3)]
    assert not remote_runs.claim_path(managed.task).exists()
    if failure == "none":
        assert result.summary["completed"] == 1
        assert not remote_runs.pending()
        assert grants.keys.pending_results(DEVICE) == ((managed.grant, 3, 0),)
    else:
        (pending,) = remote_runs.pending()
        assert pending.grant == managed.grant and not pending.result_reported
        assert pending.dag_nodes_root == "/hist/nodes" and pending.dag_attempt == 1
        assert not grants.keys.pending_results(DEVICE)
