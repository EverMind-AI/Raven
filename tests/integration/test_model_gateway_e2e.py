"""Stop the Host mid-stream and recover an offline tool turn twice with dropped acknowledgements."""

from __future__ import annotations

import asyncio
import hashlib
import json
import os
import secrets
import sqlite3
import sys
from contextlib import asynccontextmanager, closing
from functools import partial
from pathlib import Path

import pytest

from raven.node.gateway_process import GatewayProcess

pytestmark = [pytest.mark.integration, pytest.mark.skipif(sys.platform != "linux", reason="Linux gateway release lab")]
_HERE = Path(__file__).parent


@asynccontextmanager
async def _process(home, script, *args, **environment):
    proc = await asyncio.create_subprocess_exec(
        sys.executable,
        "-I",
        str(_HERE / script),
        *args,
        cwd=home,
        env={"HOME": str(home), "PATH": os.defpath, **environment},
        stdin=asyncio.subprocess.PIPE,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
    )
    try:
        yield proc
    finally:
        if proc.returncode is None:
            proc.kill()
        await proc.wait()


async def _until(path, proc):
    async with asyncio.timeout(45):
        while not path.exists():
            assert proc.returncode is None, (await proc.stderr.read()).decode()
            await asyncio.sleep(0.025)


def _node(root, work, port):
    from raven.node import server

    agent = work / "opencode"
    agent.write_text(f"#!{sys.executable} -I\n" + (_HERE / "_gateway_release_agent.py").read_text())
    agent.chmod(0o700)
    worker = work / "worker"
    worker.write_text(f"""#!{sys.executable} -I
import asyncio, sys, time
from pathlib import Path
from raven.node.gateway_worker import main
from raven.providers.model_gateway import outbound, transport
clock = time.time
time.time = lambda: clock() + (60 * 86400 if Path({str(work / "advance")!r}).exists() else 0)
async def fixture(url, **kwargs):
    if url != 'https://models.invalid/v1':
        raise ValueError
    return 'http://127.0.0.1:{port}/v1'
outbound.approve_endpoint = transport.approve_endpoint = fixture
sys.argv = sys.argv[3:]
asyncio.run(main())
""")
    worker.chmod(0o700)
    daemon = server.Daemon(root)
    daemon.gateway = GatewayProcess(worker, root=root)
    daemon._env = {"PATH": str(work)}
    directory = daemon.gateway_config.directory
    directory.mkdir(mode=0o700)
    policy = directory / "policy.json"
    policy.write_text(
        json.dumps(
            {
                "device": {"authority_id": "host", "installation_id": "instance-b", "machine": "lab"},
                "authorized": True,
                "local_tools": ["read"],
                "opencode_sha256": hashlib.sha256(agent.read_bytes()).hexdigest(),
                "endpoints": ["https://models.invalid/v1"],
            }
        )
    )
    policy.chmod(0o600)
    return daemon


def _check_usage(root, acknowledged):
    (database,) = root.glob("model-gateway/*/usage.sqlite3")
    with closing(sqlite3.connect(database)) as db:
        assert db.execute("SELECT acknowledged FROM cursor").fetchone() == (acknowledged,)
        assert db.execute("SELECT COUNT(*), COUNT(payload) FROM events").fetchone() == (2, 2 - acknowledged)


@pytest.mark.production_timing
async def test_host_stops_during_stream_and_lost_acks_do_not_repeat_work(tmp_path):
    from raven.node import server

    home, root, work, provider = (tmp_path / name for name in ("host", "node", "work", "provider"))
    for path in home, root, work, provider:
        path.mkdir(mode=0o700)
    workspace = work / "instance"
    workspace.mkdir()
    (workspace / "proof.txt").write_text("NODE_ONLY_PROOF")
    settings = {"work": str(work), "argv": [sys.executable, "-I", "-m", "raven.node", "--attach", "--dir", str(root)]}
    (home / "lab.json").write_text(json.dumps(settings))
    secret = secrets.token_urlsafe(32)

    def host(phase):
        return _process(home, "_gateway_release_host.py", phase, RAVEN_HOME=str(home))

    async with _process(provider, "_gateway_release_provider.py", "127.0.0.1", "0", GW_LAB_KEY=secret) as upstream:
        await _until(provider / "port", upstream)
        daemon = _node(root, work, int((provider / "port").read_text()))
        socket = server.socket_path(root)
        server.own_dir(socket.parent)
        async with await asyncio.start_unix_server(partial(server._connection, daemon), path=socket):
            try:
                async with host("start") as initial:
                    initial.stdin.write((secret + "\n").encode())
                    await initial.stdin.drain()
                    await _until(home / "accepted", initial)
                    await _until(provider / "streaming", initial)
                    assert daemon.gateway.has_grants
                    (task,) = daemon.running()
                    assert task.dispatch.accepted
                    process = daemon.gateway._process
                    for pid in (task.proc.pid, process.pid):
                        for file in ("cmdline", "environ"):
                            assert secret.encode() not in Path(f"/proc/{pid}/{file}").read_bytes()
                    initial.kill()
                    await initial.wait()
                async with asyncio.timeout(12):
                    while daemon.connections:
                        await asyncio.sleep(0.02)
                (work / "advance").touch()
                (provider / "resume").touch()
                await asyncio.wait_for(asyncio.shield(task._exit_task), 20)
                assert task.rc == 0 and not daemon.gateway.has_grants
                record = task.record / "task.json"
                assert json.loads(record.read_bytes())["result_ack"] is False
                _check_usage(root, 0)
                for phase in ("drop", "confirm", "confirm"):
                    async with host(phase) as recovered:
                        out, err = await asyncio.wait_for(recovered.communicate(), 40)
                        assert recovered.returncode == 0, err.decode()
                        assert b"result=1 usage=2 grants=1 released" in out
                        assert secret.encode() not in out + err
                    _check_usage(root, 0 if phase == "drop" else 2)
                    assert json.loads(record.read_bytes())["result_ack"] is (phase != "drop")
                assert (home / "usage-ack").exists() and (home / "agent-result.ack").exists()
                assert (home / "displayed").read_text() == "GW_RELEASE_OK"
                assert (workspace / "tool-count").read_text().splitlines() == ["read"]
                assert (provider / "calls").read_text().splitlines() == ["127.0.0.1 1", "127.0.0.1 3"]
                for tree in (root, home, work):
                    for path in tree.rglob("*"):
                        if path.is_file():
                            assert secret.encode() not in path.read_bytes()
            finally:
                await daemon.end_all()
                socket.unlink(missing_ok=True)
