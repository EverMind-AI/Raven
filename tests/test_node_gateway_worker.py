"""Exercise the daemon, private worker protocol and managed ACP lifecycle with in-memory pipes."""

from __future__ import annotations

import asyncio
import hashlib
import io
import json
import os
import queue
import secrets
import sys
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest

from raven.node import bundle, protocol
from raven.node.gateway_process import GatewayProcess, GatewayUnavailableError
from raven.node.model_gateway import ContractError, Grant, GrantInstall, TokenUsage, UsageAck, UsagePull
from tests.test_node_gateway_config import CONFIG, DEVICE, PLAN

pytestmark = pytest.mark.skipif(sys.platform != "linux", reason="Linux Node worker")


class _WorkerPipe:
    def __init__(self):
        self.commands = queue.Queue()
        self.stdout = asyncio.StreamReader()
        self.stdin = SimpleNamespace(write=self.commands.put, drain=AsyncMock(), close=lambda: self.commands.put(b""))
        self.returncode = None

    def send(self, line, *, flush):
        assert flush
        self.stdout.feed_data(line.encode() + b"\n")

    async def wait(self):
        await asyncio.shield(self.task)
        self.returncode = 0
        return self.returncode


@pytest.fixture
async def worker(tmp_path, monkeypatch):
    from raven.node import gateway_worker, server

    root = tmp_path / "node"
    root.mkdir(mode=0o700)
    daemon = server.Daemon(root)
    config = daemon.gateway_config
    config.directory.mkdir(mode=0o700)
    executable = tmp_path / "opencode"
    executable.write_bytes(b"verified fixture")
    executable.chmod(0o700)
    policy = {
        "authorized": True,
        "device": DEVICE.to_wire(),
        "endpoints": [PLAN.endpoint],
        "opencode_sha256": hashlib.sha256(executable.read_bytes()).hexdigest(),
    }
    path = config.directory / "policy.json"
    path.write_text(json.dumps(policy))
    path.chmod(0o600)
    daemon._env = {"PATH": str(tmp_path)}
    monkeypatch.setattr("subprocess.check_output", Mock(return_value=PLAN.build.encode()))
    approve = AsyncMock(return_value=PLAN.endpoint)
    monkeypatch.setattr("raven.providers.model_gateway.outbound.approve_endpoint", approve)
    pipe = _WorkerPipe()
    stdin = SimpleNamespace(buffer=SimpleNamespace(readline=lambda limit: pipe.commands.get(timeout=10)))
    monkeypatch.setattr(gateway_worker, "sys", SimpleNamespace(argv=["worker", "--dir", str(root)], stdin=stdin))
    monkeypatch.setattr(gateway_worker, "print", pipe.send, raising=False)

    async def spawn(*argv, **kwargs):
        assert argv[1:] == ("-I", "-m", "raven.node.gateway_worker", "--dir", str(root))
        assert kwargs["env"] == {"PATH": os.defpath}
        pipe.task = asyncio.create_task(gateway_worker.main())
        return pipe

    monkeypatch.setattr(asyncio, "create_subprocess_exec", spawn)
    daemon.gateway = GatewayProcess(Path(sys.executable), root=root)
    node = server.Node(io.BytesIO(), daemon)
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    grant = Grant(PLAN, "dispatch", "task", "grant", "key", 1)
    try:
        await node.hello({"protocol": protocol.PROTOCOL})
        handshake = await node.hello(
            {
                "protocol": protocol.MODEL_GATEWAY_PROTOCOL,
                "digest": bundle.digest(),
                "capabilities": [protocol.MODEL_GATEWAY_CAPABILITY],
                "component": bundle.gateway_identity(),
            }
        )
        assert handshake["managed_launch"]
        await node.gateway_request(protocol.MODEL_CONFIG_APPLY, CONFIG.to_wire())
        yield node, grant, str(workspace), approve
    finally:
        await daemon.end_all()


async def test_private_control_preserves_binding_and_replays_usage(worker):
    node, grant, workspace, approve = worker
    gateway = node.daemon.gateway
    secret = secrets.token_hex(24)
    delivery = GrantInstall(grant, secret)
    assert await gateway.probe() == bundle.gateway_identity()
    assert not gateway.reserves(grant.task)
    assert (await gateway.install(delivery, workspace=workspace)).status == "installed"
    assert gateway.reserves(grant.task) and gateway.has_grants
    assert gateway.installed(grant.target, grant.task, workspace, ()) == grant
    with pytest.raises(ContractError, match="dispatch_conflict"):
        gateway.installed(grant.target, grant.task, workspace, ("read",))
    with pytest.raises(ContractError):
        await gateway.install(GrantInstall(grant, secrets.token_hex(24)))
    with pytest.raises(ContractError):
        await gateway.accept(grant)
    assert (await gateway.start()).startswith("http://127.0.0.1:")
    assert (await gateway.issue(grant)).agent_token() != secret
    assert (await gateway.accept(grant)).status == "accepted"
    assert (await gateway.status(grant.target)).status == "accepted"
    assert not (await gateway.pull(UsagePull(DEVICE, 0))).events
    assert await gateway.ack(UsageAck(DEVICE, 0)) == UsageAck(DEVICE, 0)
    assert (await gateway.revoke(grant.target)).status == "released"
    assert not gateway.has_grants
    with pytest.raises(ContractError, match="grant_closed"):
        gateway.installed(grant.target, grant.task, workspace, ())
    with pytest.raises(ContractError):
        await gateway.issue(grant)
    approve.side_effect = OSError()
    assert not await gateway.check_endpoint(PLAN.endpoint)
    assert not await gateway.check_endpoint("x" * 8192)
    assert all(secret.encode() not in file.read_bytes() for file in node.daemon.root.rglob("*") if file.is_file())


async def test_worker_refuses_invalid_controls_and_pages_large_usage(worker, monkeypatch):
    from raven.node import gateway_worker
    from raven.providers.model_gateway import ModelGateway

    node, grant, _, _ = worker
    control = gateway_worker._Control(node.daemon.root)
    gateway = ModelGateway()

    async def request(method, params):
        return await control.reply(json.dumps([method, params]).encode(), gateway)

    assert "error" in await request("issue", grant.target.to_wire())
    assert "error" in await request("unknown", {})
    assert "error" in await request(
        "status", replace(grant.target, device=replace(DEVICE, machine="elsewhere")).to_wire()
    )
    assert "error" in await control.reply(b"invalid JSON", gateway)
    try:
        reply = await request("install", {**grant.to_wire(), "api_key": secrets.token_hex(32)})
        assert reply["result"]["status"] == "installed"
        for i in range(8):
            control.store.observe(grant, str(i), "completed", TokenUsage(4, 2))
        monkeypatch.setattr(gateway_worker, "_CONTROL_LIMIT", 1024)
        batch = await request("usage/pull", UsagePull(DEVICE, 0).to_wire())
        events = batch["result"]["events"]
        assert 0 < len(events) < 8 and events[0]["seq"] == 1
        assert len(json.dumps(batch["result"])) <= 1024
        await request("usage/ack", UsageAck(DEVICE, len(events)).to_wire())
        next_batch = await request("usage/pull", UsagePull(DEVICE, len(events)).to_wire())
        assert next_batch["result"]["events"][0]["seq"] == len(events) + 1
        monkeypatch.setattr(gateway_worker, "_CONTROL_LIMIT", 10)
        assert "error" in await request("usage/pull", UsagePull(DEVICE, len(events)).to_wire())
    finally:
        if control.store:
            control.store.close()


@pytest.mark.parametrize("bad", [b"garbage", b'{"base_url":"http://example.org:443/v1"}'])
async def test_supervisor_retires_worker_after_invalid_listener_reply(worker, monkeypatch, bad):
    node, _, _, _ = worker
    gateway = node.daemon.gateway
    monkeypatch.setattr(gateway._process.stdout, "readline", AsyncMock(return_value=bad))
    with pytest.raises(GatewayUnavailableError):
        await gateway.start()
    assert not gateway.has_grants
    with pytest.raises(GatewayUnavailableError, match="offline"):
        await gateway.probe()


class _Agent:
    pid = 12345
    returncode = None

    def __init__(self):
        self.stdout = asyncio.StreamReader()
        self.stderr = asyncio.StreamReader()
        self.writes = asyncio.Queue()
        self.stdin = SimpleNamespace(
            write=lambda line: self.writes.put_nowait(json.loads(line)),
            drain=AsyncMock(),
            is_closing=lambda: self.returncode is not None,
            close=self.exit,
        )
        self.exited = asyncio.Event()

    def output(self, **frame):
        self.stdout.feed_data(json.dumps({"jsonrpc": "2.0", **frame}).encode() + b"\n")

    def exit(self):
        if self.returncode is None:
            self.returncode = 0
            self.stdout.feed_eof()
            self.stderr.feed_eof()
            self.exited.set()

    async def wait(self):
        await self.exited.wait()
        return self.returncode


async def _install(node, grant, workspace):
    params = {"grant": grant.to_wire(), "workspace": workspace}
    assert await node.gateway_request(protocol.MODEL_GRANT_PREFLIGHT, params) == grant.to_wire()
    install = {**grant.to_wire(), "api_key": secrets.token_urlsafe(32)}
    receipt = await node.gateway_request(protocol.MODEL_GRANT_INSTALL, install)
    assert receipt["status"] == "installed"
    return {"channel": 1, "target": grant.target.to_wire(), "task": grant.task, "cwd": workspace, "local_tools": []}


@pytest.mark.parametrize("finish", ["success", "cancel", "invalid", "split"])
async def test_managed_agent_acceptance_replay_and_release(worker, monkeypatch, finish):
    from raven.node import server

    node, grant, workspace, _ = worker
    launch = await _install(node, grant, workspace)
    agent = _Agent()
    spawn = AsyncMock(return_value=agent)
    monkeypatch.setattr(asyncio, "create_subprocess_exec", spawn)
    monkeypatch.setattr(server, "_born", lambda _: None)
    monkeypatch.setattr(server, "_end_tree", lambda _: agent.exit())
    notices = asyncio.Queue()
    monkeypatch.setattr(
        node, "notify", AsyncMock(side_effect=lambda method, params: notices.put_nowait((method, params)))
    )

    async def request(i, method, **params):
        line = json.dumps({"jsonrpc": "2.0", "id": i, "method": method, "params": params})
        return await node.frame({"channel": 1, "line": line})

    async def answer(i, **result):
        sent = await agent.writes.get()
        assert sent["id"] == i
        agent.output(id=i, result=result)
        method, frame = await notices.get()
        assert method == protocol.AGENT_FRAME and json.loads(frame["line"])["result"] == result
        return sent["params"]

    async with asyncio.timeout(5):
        with pytest.raises(server._RefusedError):
            await node.launch({**launch, "command": "unexpected"})
        assert await node.launch(launch) == {"pid": agent.pid, "task": grant.task}
        task = node.daemon.tasks[grant.task]
        env = spawn.await_args.kwargs["env"]
        token = env["RAVEN_LOCAL_MODEL_TOKEN"]
        assert token not in env["OPENCODE_CONFIG_CONTENT"]
        with pytest.raises(server._RefusedError):
            await node.stdin({"channel": 1, "data": "unframed"})
        await request(1, "initialize", protocolVersion=1, clientCapabilities={"fs": {}})
        sent = await answer(1, protocolVersion=1, agentInfo={"name": "OpenCode", "version": PLAN.build})
        assert sent["clientCapabilities"] == {}
        await request(2, "session/new", cwd=workspace, mcpServers=[])
        model = "raven-gateway/" + PLAN.client_model
        options = [{"id": "model", "currentValue": model}]
        await answer(2, sessionId="session", configOptions=options)
        await request(3, "session/set_config_option", sessionId="session", configId="model", value=model)
        await answer(3, configOptions=options)
        status = await request(4, "session/prompt", sessionId="session", prompt=[{"type": "text", "text": "hello"}])
        assert status["status"] == "accepted"
        assert (await agent.writes.get())["id"] == 4
        assert json.loads((task.record / "task.json").read_text())["accepted"]
        if finish == "success":
            other = server.Daemon(node.daemon.root)
            assert other.recover() == 0
            with pytest.raises(server._RefusedError, match="another Raven node"):
                await other.attach(node, 2, grant.task, 0)
            assert json.loads((task.record / "task.json").read_text())["state"] == "running"
            task.unsubscribe()
            agent.output(id=9, method="session/request_permission", params={"sessionId": "session"})
            assert (await agent.writes.get())["result"]["outcome"] == {"outcome": "cancelled"}
            attach = {"task": grant.task, "channel": 2, "target": grant.target.to_wire(), "after": 2, "stderr_after": 0}
            with pytest.raises(server._RefusedError):
                await node.attach({**attach, "target": {}})
            assert (await node.attach(attach))["replayed"] == 1
            assert (await notices.get())[1]["n"] == 3
            agent.stderr.feed_data(token.encode() + b"\n")
            assert (await notices.get())[0] == protocol.AGENT_STDERR
            agent.output(id=4, result={"stopReason": "end_turn"})
            assert (await notices.get())[1]["n"] == 4
        elif finish == "split":
            for text in ("before " + token[:9], token[9:18], token[18:] + " after " + token[:6]):
                update = {"sessionUpdate": "agent_message_chunk", "content": {"type": "text", "text": text}}
                agent.output(method="session/update", params={"sessionId": "session", "update": update})
            agent.output(id=4, result={"stopReason": "end_turn"})
            forwarded = [(await notices.get())[1] for _ in range(5)]
            assert [frame["n"] for frame in forwarded] == [4, 5, 6, 7, 8]
            recorded = (task.record / "frames.jsonl").read_text().splitlines()[3:]
            assert [frame["line"] for frame in forwarded] == recorded
            assert json.loads(recorded[-1])["id"] == 4
            parts = [json.loads(line)["params"]["update"]["content"]["text"] for line in recorded[:-1]]
            assert "".join(parts) == "before <redacted> after " + token[:6]
        elif finish == "cancel":
            await request(5, "session/cancel", sessionId="session")
        else:
            agent.stdout.feed_data(b"not json\n")
        await task._exit_task
        assert (await notices.get())[0] == protocol.AGENT_EXIT
        assert not node.daemon.gateway.has_grants
        assert not Path(env["HOME"]).exists()
        assert token.encode() not in (task.record / "stderr.log").read_bytes()
        status = await node.daemon.gateway.status(grant.target)
        assert (
            status.status
            == {"success": "completed", "split": "completed", "cancel": "cancelled", "invalid": "failed"}[finish]
        )
        assert node.daemon.unconfirmed_results()
        counts = await node.gateway_request(protocol.RESULT_STATUS, {"grant": grant.to_wire()})
        assert (counts["after"], counts["stderr_after"]) == {"success": (4, 1), "split": (8, 0)}.get(finish, (3, 0))
        assert await node.gateway_request(protocol.RESULT_ACK, counts) == counts
        assert not node.daemon.unconfirmed_results()


async def test_failed_agent_start_releases_grant_and_private_home(worker, monkeypatch):
    from raven.node import server

    node, grant, workspace, _ = worker
    launch = await _install(node, grant, workspace)
    spawn = AsyncMock(side_effect=OSError("cannot launch"))
    monkeypatch.setattr(asyncio, "create_subprocess_exec", spawn)
    with pytest.raises(server._RefusedError, match="gateway_unavailable"):
        await node.launch(launch)
    assert not Path(spawn.await_args.kwargs["env"]["HOME"]).exists()
    assert not node.daemon._starting and not node.daemon.gateway.has_grants
    assert (await node.daemon.gateway.status(grant.target)).status == "failed"
    assert not node.daemon.record_dir(grant.task).exists()
    assert not node.daemon.unconfirmed_results()


async def test_failed_launch_preserves_preexisting_record(worker):
    from raven.node import server

    node, grant, workspace, _ = worker
    launch = await _install(node, grant, workspace)
    path = node.daemon.record_dir(grant.task)
    path.mkdir()
    with pytest.raises(server._RefusedError, match="dispatch_conflict"):
        await node.launch(launch)
    assert path.exists() and node.daemon.unconfirmed_results()


@pytest.mark.parametrize("failure", ["stderr", "write", "replace", "sync"])
async def test_failed_task_publication_releases_files_and_allows_drain(worker, monkeypatch, failure):
    from raven.node import server

    node, grant, workspace, _ = worker
    launch = await _install(node, grant, workspace)
    agent = _Agent()
    monkeypatch.setattr(asyncio, "create_subprocess_exec", AsyncMock(return_value=agent))
    monkeypatch.setattr(server, "_end_tree", lambda _: agent.exit())
    monkeypatch.setattr(server, "_born", lambda _: None)
    record = node.daemon.record_dir(grant.task)
    opened = []
    open_file = server.own_file

    def capture(path, *args, **kwargs):
        if failure == "stderr" and path.name == "stderr.log":
            raise OSError("cannot open stderr")
        handle = open_file(path, *args, **kwargs)
        opened.append(handle)
        return handle

    with monkeypatch.context() as during:
        during.setattr(server, "own_file", capture)
        if failure == "write":
            during.setattr(server, "_write_json", Mock(side_effect=OSError("disk full")))
        elif failure == "replace":
            during.setattr(server.os, "replace", Mock(side_effect=OSError("cannot publish")))
        elif failure == "sync":
            during.setattr(server.os, "fsync", Mock(side_effect=[None, OSError("directory sync failed")]))
        with pytest.raises(server._RefusedError, match="gateway_unavailable"):
            await node.launch(launch)
    assert opened and all(handle.closed for handle in opened)
    assert agent.exited.is_set() and not node.daemon.gateway.has_grants
    assert not record.exists() and not node.daemon.unconfirmed_results()
    cursor = UsagePull(DEVICE, 0).to_wire()
    assert await node.gateway_request(protocol.MODEL_DRAIN_CHECK, cursor) == cursor


async def test_failed_launch_does_not_remove_a_replacement_record(worker, monkeypatch):
    from raven.node import server

    node, grant, workspace, _ = worker
    launch = await _install(node, grant, workspace)
    record = node.daemon.record_dir(grant.task)

    async def replace_directory(*args, **kwargs):
        record.rename(record.with_name("previous"))
        record.mkdir()
        (record / "task.json").write_text("preserved")
        raise OSError("cannot start")

    monkeypatch.setattr(asyncio, "create_subprocess_exec", replace_directory)
    with pytest.raises(server._RefusedError, match="gateway_unavailable"):
        await node.launch(launch)
    assert (record / "task.json").read_text() == "preserved"
    assert node.daemon.unconfirmed_results()
