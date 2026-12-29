"""Disconnect a real Raven node relay independently of a loopback Chat provider.

The test driver owns the provider and the pause barriers. Host and node run
under distinct temporary homes on one kernel, without network namespaces.
"""

from __future__ import annotations

import asyncio
import json
import os
import secrets
import sys
import tempfile
from contextlib import asynccontextmanager
from pathlib import Path

from aiohttp import web

from raven.node import server


def read_rows(path: Path) -> list:
    return [json.loads(line) for line in path.read_text().splitlines()] if path.exists() else []


@asynccontextmanager
async def process(home: Path, *command: str, daemon=False):
    home.mkdir(exist_ok=True)
    proc = await asyncio.create_subprocess_exec(
        sys.executable,
        "-I",
        *command,
        cwd=home,
        env={"HOME": str(home), "PATH": os.defpath, "TMPDIR": tempfile.gettempdir()},
        stdin=asyncio.subprocess.PIPE,
        stdout=asyncio.subprocess.PIPE,
    )
    try:
        yield proc
    finally:
        proc.stdin.close()
        if daemon and proc.returncode is None:
            proc.terminate()
        try:
            await asyncio.wait_for(proc.wait(), 5)
        except TimeoutError:
            proc.kill()
            await proc.wait()


class ChatProvider:
    def __init__(self):
        self.requests = []
        self.failure = None
        self.release_stream = asyncio.Event()
        app = web.Application()
        app.router.add_post("/v1/chat/completions", self.chat)
        self.runner = web.AppRunner(app, handler_cancellation=True)

    async def start(self):
        await self.runner.setup()
        self.site = web.TCPSite(self.runner, "127.0.0.1", 0)
        await self.site.start()
        self.port = self.runner.addresses[0][1]

    async def chat(self, request: web.Request):
        body = await request.json()
        self.requests.append((request.remote, body))
        if request.headers.get("Authorization") != "Bearer synthetic-lab":
            return web.Response(status=401)
        if self.failure in (401, 429):
            return web.json_response({"error": {"message": "synthetic refusal"}}, status=self.failure)

        seq = len(self.requests)
        chunk = {"id": f"chatcmpl-{seq}", "object": "chat.completion.chunk", "created": 1, "model": body["model"]}
        response = web.StreamResponse(headers={"Content-Type": "text/event-stream"})
        await response.prepare(request)

        async def send(delta: dict, finish=None):
            choice = {"index": 0, "delta": delta, "finish_reason": finish}
            await response.write(f"data: {json.dumps(dict(chunk, choices=[choice]))}\n\n".encode())

        await send({"role": "assistant"})
        if seq == 1:
            await self.release_stream.wait()
        if self.failure == "partial":
            await response.write(b'data: {"choices":[')
            return response
        if body["messages"][-1]["role"] == "tool":
            await send({"content": "proof received"}, "stop")
        else:
            function = {"name": "read_proof", "arguments": "{}"}
            await send(
                {"tool_calls": [{"index": 0, "id": "call-proof", "type": "function", "function": function}]},
                "tool_calls",
            )
        usage = {"prompt_tokens": seq * 10, "completion_tokens": 4, "total_tokens": seq * 10 + 4}
        await response.write(f"data: {json.dumps(dict(chunk, choices=[], usage=usage))}\n\ndata: [DONE]\n\n".encode())
        return response


class GatewayLab:
    def __init__(self, root: Path):
        self.node = root / "node"
        self.host = root / "host"
        self.workspace = self.node / "workspace"
        self.record = self.node / "tasks" / "task-demo-01"
        self.proof = secrets.token_hex(12)
        self.provider = ChatProvider()

    @asynccontextmanager
    async def running(self):
        self.workspace.mkdir(parents=True)
        (self.workspace / "proof.txt").write_text(self.proof)
        try:
            await self.provider.start()
            async with process(
                self.node, "-m", "raven.node", "--serve", "--dir", str(self.node), daemon=True
            ) as daemon:
                self.daemon = daemon
                sock = server.socket_path(self.node)
                async with asyncio.timeout(15):
                    while not sock.exists():
                        assert daemon.returncode is None
                        await asyncio.sleep(0.01)
                yield self
        finally:
            self.provider.release_stream.set()
            await self.provider.runner.cleanup()

    def host_process(self, *args):
        script = Path(__file__).with_name("_model_gateway_host.py")
        return process(self.host, str(script), str(self.node), str(self.workspace), *args)

    @asynccontextmanager
    async def dispatch(self, pause_at: str):
        if pause_at != "stream":
            self.provider.release_stream.set()
        async with self.host_process("dispatch", str(self.provider.port), pause_at) as host:
            async with asyncio.timeout(15):
                started = json.loads(await host.stdout.readline())
                assert started["daemon"] == self.daemon.pid
                while not (self.workspace / "paused").exists():
                    assert host.returncode is None
                    assert not self.exited(), (self.record / "stderr.log").read_text()
                    await asyncio.sleep(0.01)
            yield host
        assert host.returncode == 0

    def resume(self):
        (self.workspace / "resume").touch()
        self.provider.release_stream.set()

    def exited(self):
        record = self.record / "task.json"
        return record.exists() and json.loads(record.read_text())["state"] == "exited"

    async def finish(self, expected_rc=0):
        async with asyncio.timeout(15):
            while not self.exited():
                assert self.daemon.returncode is None
                await asyncio.sleep(0.01)
        assert json.loads((self.record / "task.json").read_text())["rc"] == expected_rc, (
            (self.record / "stderr.log").read_text(),
            read_rows(self.record / "frames.jsonl"),
        )
        return read_rows(self.record / "frames.jsonl")

    async def restart_host(self, *, drop_ack=False):
        async with self.host_process("drop_ack" if drop_ack else "recover") as host:
            out, _ = await asyncio.wait_for(host.communicate(), 15)
            assert host.returncode == 0
            report = json.loads(out)
            assert report["daemon"] == self.daemon.pid
            return report
