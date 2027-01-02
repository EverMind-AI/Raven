"""Drive private grant installation over the Node relay and a real isolated gateway worker."""

from __future__ import annotations

import asyncio
import hashlib
import json
import os
import secrets
import sys
from dataclasses import replace
from functools import partial
from pathlib import Path

import pytest

from raven.acp_client import remote
from raven.acp_client.protocol import AcpTimeoutError
from raven.config.schema import Config
from raven.node import bundle, protocol
from raven.node.client import NodeError, NodePool, _GatewayClient
from raven.node.gateway_process import GatewayProcess, GatewayUnavailableError
from raven.node.model_gateway import (
    ConfigApply,
    ContractError,
    Device,
    Grant,
    GrantInstall,
    GrantReceipt,
    RoutePlan,
)
from raven.providers.gateway_keys import GatewayKeys, ProviderKeyPolicy

pytestmark = [pytest.mark.integration, pytest.mark.skipif(sys.platform != "linux", reason="Linux gateway worker")]


@pytest.fixture
def installation(tmp_path):
    from raven.node.gateway_config import GatewayConfig

    root = tmp_path / "node"
    root.mkdir(mode=0o700)
    device = Device("host", "install", "lab")
    plan = RoutePlan(
        device,
        12,
        "opencode",
        "1.18.25",
        "gateway",
        "custom",
        "custom/demo",
        "demo",
        "demo",
        "chat",
        "chat",
        "https://8.8.8.8/v1",
        ("chat", "models"),
        ("tools", "streaming"),
        65536,
        4096,
    )
    executable = tmp_path / "opencode"
    executable.write_text('#!/bin/sh\ntest "$1" = --version && echo 1.18.25\n')
    executable.chmod(0o700)
    config = GatewayConfig(root)
    config.directory.mkdir(mode=0o700)
    path = config.directory / "policy.json"
    path.write_text(
        json.dumps(
            {
                "device": device.to_wire(),
                "authorized": True,
                "endpoints": [plan.endpoint],
                "opencode_sha256": hashlib.sha256(executable.read_bytes()).hexdigest(),
            }
        )
    )
    path.chmod(0o600)
    return root, plan


def _worker(root):
    return GatewayProcess(Path(sys.executable), root=root)


def _private(root, worker, secret):
    proc = Path("/proc") / str(worker._process.pid)
    assert secret not in (proc / "cmdline").read_bytes()
    assert secret not in (proc / "environ").read_bytes()
    for path in root.rglob("*"):
        if path.is_file():
            assert secret not in path.read_bytes()


async def test_private_pipe_checks_catalogue_and_never_resurrects_an_interrupted_grant(installation):
    from raven.node.gateway_config import GatewayConfig

    root, plan = installation
    config = GatewayConfig(root)
    grant = Grant(plan, "dispatch", "task", "grant", "key", 3)
    secret = secrets.token_urlsafe(32)
    install = GrantInstall(grant, secret)
    worker = _worker(root)
    try:
        with pytest.raises(ContractError, match="stale_revision"):
            await worker.install(install)
        assert not worker.has_grants
        config._publish(ConfigApply(plan.device, plan.revision, (plan,)), config._policy())
        with pytest.raises(ContractError, match="device_mismatch"):
            other = replace(plan, device=replace(plan.device, installation_id="different"))
            await worker.install(GrantInstall(replace(grant, plan=other), secret))
        with pytest.raises(ContractError, match="model_unavailable"):
            await worker.install(GrantInstall(replace(grant, plan=replace(plan, wire_model="other")), secret))
        with pytest.raises(ContractError):
            await worker.install(GrantInstall(grant, "x" * 65536))
        assert not worker.has_grants
        receipt = await worker.install(install)
        assert worker.has_grants and worker.reserves(grant.task)
        assert receipt == GrantReceipt(grant.task, grant.grant_id, 3, "installed")
        assert await worker.install(install) == receipt
        with pytest.raises(ContractError, match="grant_conflict"):
            await worker.install(GrantInstall(grant, secret + "changed"))
        old = replace(grant, dispatch_id="previous", task="previous", grant_id="previous", key_version=2)
        with pytest.raises(ContractError, match="stale_revision"):
            await worker.install(GrantInstall(old, secret))
        assert (await worker.status(grant.target)).status == "pending"
        _private(root, worker, secret.encode())
        worker._process.kill()
        await asyncio.wait_for(worker._process.wait(), 5)
        assert not worker.has_grants
        with pytest.raises(GatewayUnavailableError):
            await worker.status(grant.target)
    finally:
        await worker.close()

    recovered = _worker(root)
    try:
        status = await recovered.status(grant.target)
        assert (status.status, status.grant_status) == ("interrupted", "released")
        with pytest.raises(ContractError, match="grant_closed"):
            await recovered.install(install)
        assert not recovered.has_grants
        _private(root, recovered, secret.encode())
    finally:
        await recovered.close()


async def test_status_after_lost_ack_and_reconnect_does_not_resend_the_key(installation, tmp_path, monkeypatch):
    from raven.node import server

    root, plan = installation
    device = plan.device
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    daemon = server.Daemon(root)
    daemon.gateway = _worker(root)
    daemon._env = {"PATH": str(tmp_path)}
    keys = GatewayKeys(tmp_path / "host" / "policy.db", authority_id=device.authority_id)
    keys.add(ProviderKeyPolicy("lab-key", "custom", "alice", (device,), (plan.stored_model,)))
    secret = secrets.token_urlsafe(32)
    config = Config.model_validate(
        {
            "providers": {
                "custom": {
                    "apiKey": secret,
                    "models": ["demo"],
                    "protocol": "chat",
                    "apiBase": plan.endpoint,
                }
            }
        }
    )
    params = dict(
        keys=keys,
        config=config,
        subject="alice",
        device=device,
        dispatch_id="dispatch",
        task="task",
        workspace=str(workspace),
    )

    def prepare(machine):
        return (
            remote.Machine(machine, machine, {}),
            root / "relay.log",
            [sys.executable, "-I", "-m", "raven.node", "--attach", "--dir", str(root)],
            dict(os.environ),
            bundle.install_name(),
        )

    sent = []
    install = _GatewayClient.install_grant

    async def lose_receipt(client, delivery, *, timeout):
        sent.append(await install(client, delivery, timeout=timeout))
        raise AcpTimeoutError("lost receipt", method=protocol.MODEL_GRANT_INSTALL)

    monkeypatch.setattr(_GatewayClient, "install_grant", lose_receipt)
    pool = NodePool(strict_host_key=True)
    monkeypatch.setattr(pool, "_prepare", prepare)
    socket = server.socket_path(root)
    server.own_dir(socket.parent)
    async with await asyncio.start_unix_server(partial(server._connection, daemon), path=socket):
        try:
            await pool.apply_model_config("lab", ConfigApply(device, plan.revision, (plan,)), device=device)
            with pytest.raises(NodeError):
                await pool.install_model_grant("lab", plan, **{**params, "workspace": str(root)})
            assert not sent and len(keys.audit()) == 1
            receipt = await pool.install_model_grant("lab", plan, **params)
            assert sent == [receipt]
            assert receipt.status == "installed"
            await pool.close_all()
            assert daemon.gateway.has_grants
            assert await pool.install_model_grant("lab", plan, **params) == receipt
            assert sent == [receipt] and len(keys.audit()) == 2
            grant = keys.issued(device, "dispatch")
            status = await pool.dispatch_status("lab", grant.target, device=device)
            assert (status.task, status.status, status.grant_status) == ("task", "pending", "installed")
            assert secret not in repr((receipt, status, keys.audit()))
            with pytest.raises(NodeError, match="dispatch_conflict"):
                await pool.call(
                    "lab",
                    protocol.AGENT_LAUNCH,
                    {"task": grant.task, "channel": 1, "command": "true", "cwd": str(workspace)},
                )
            assert not daemon.tasks
            released = await pool.revoke_model_grant("lab", grant.target, device=device)
            assert released == replace(receipt, status="released")
            assert not daemon.gateway.has_grants
            assert (await pool.dispatch_status("lab", grant.target, device=device)).grant_status == "released"
            _private(tmp_path, daemon.gateway, secret.encode())
        finally:
            await pool.close_all()
            await daemon.end_all()
            socket.unlink(missing_ok=True)


async def test_managed_result_survives_sweep_and_reuse_until_both_streams_acknowledged(installation, monkeypatch):
    import io

    from raven.node import server

    directory, plan = installation
    grant = Grant(plan, "dispatch", "task", "grant", "key", 3)

    daemon = server.Daemon(directory)
    node = server.Node(io.BytesIO(), daemon)
    params = {
        "command": f"""{sys.executable} -c "import sys; print('output'); print('warning', file=sys.stderr)" """,
        "cwd": str(directory),
        "task": grant.task,
    }
    task = await daemon.launch(node, 1, params)
    task.target = grant.target
    await task._exit_task
    later = server.Daemon(directory)
    monkeypatch.setattr(protocol, "TASK_KEEP_S", -1)
    assert later.sweep() == 0
    with pytest.raises(server._RefusedError, match="unavailable for reuse"):
        await later.launch(node, 1, params)
    assert (later.record_dir(grant.task) / "frames.jsonl").read_bytes() == b"output\n"
    for after, stderr_after in ((1, 0), (0, 1), (2, 1)):
        with pytest.raises(ContractError):
            later.ack_result(grant, after=after, stderr_after=stderr_after)
    with pytest.raises(ContractError):
        later.ack_result(replace(grant, dispatch_id="another"), after=1, stderr_after=1)
    assert later.sweep() == 0
    later.ack_result(grant, after=1, stderr_after=1)
    later.ack_result(grant, after=1, stderr_after=1)
    assert later.sweep() == 1


async def test_usage_storage_failure_does_not_prevent_install_or_release(installation, caplog):
    from raven.node.gateway_config import GatewayConfig

    root, plan = installation
    config = GatewayConfig(root)
    config._publish(ConfigApply(plan.device, plan.revision, (plan,)), config._policy())
    scope = config._path(plan.device).with_suffix("")
    scope.mkdir(mode=0o700)
    (scope / "usage.sqlite3").mkdir()
    worker = _worker(root)
    grant = Grant(plan, "dispatch", "task", "grant", "alias", 1)
    secret = secrets.token_urlsafe(32)
    try:
        receipt = await worker.install(GrantInstall(grant, secret))
        assert receipt.status == "installed"
        assert worker.usage_degraded
        assert (await worker.revoke(grant.target)).status == "released"
        assert "usage storage is degraded" in caplog.text
        assert secret not in caplog.text
        _private(root, worker, secret.encode())
    finally:
        await worker.close()


async def test_lost_relay_during_private_install_does_not_interrupt_the_worker(installation, monkeypatch):
    from raven.node.gateway_config import GatewayConfig

    root, plan = installation
    config = GatewayConfig(root)
    config._publish(ConfigApply(plan.device, plan.revision, (plan,)), config._policy())
    worker = _worker(root)
    grant = Grant(plan, "dispatch", "task", "grant", "alias", 1)
    arrived, resume = asyncio.Event(), asyncio.Event()
    original = worker._exchange

    async def pause(action):
        if getattr(action, "operation", None) == "install":
            arrived.set()
            await resume.wait()
        return await original(action)

    monkeypatch.setattr(worker, "_exchange", pause)
    try:
        assert await worker.probe() == bundle.gateway_identity()
        async with asyncio.timeout(10), asyncio.TaskGroup() as tasks:
            installing = tasks.create_task(worker.install(GrantInstall(grant, secrets.token_hex(32))))
            await arrived.wait()
            assert worker.reserves(grant.task)
            installing.cancel()
            resume.set()
            with pytest.raises(asyncio.CancelledError):
                await installing
        assert worker.has_grants and worker.reserves(grant.task)
        assert (await worker.status(grant.target)).grant_status == "installed"
        assert (await worker.revoke(grant.target)).status == "released"
        assert not worker.reserves(grant.task)
    finally:
        resume.set()
        await worker.close()
