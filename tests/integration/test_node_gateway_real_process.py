"""Check gateway process lifetime across a real pipe, relay detach and daemon shutdown."""

from __future__ import annotations

import asyncio
import io
import sys
from pathlib import Path

import aiohttp
import pytest

from raven.node import bundle
from raven.node.gateway_process import GatewayProcess, GatewayUnavailableError

pytestmark = [pytest.mark.integration, pytest.mark.skipif(sys.platform != "linux", reason="Linux Node worker")]


async def test_daemon_retains_one_empty_listener_across_relay_disconnect(tmp_path, monkeypatch):
    from raven.node import server

    daemon = server.Daemon(tmp_path)
    node = server.Node(io.BytesIO(), daemon)
    worker = daemon.gateway = GatewayProcess(Path(sys.executable))
    monkeypatch.setenv("SYNTHETIC_PROVIDER_KEY", "not-for-the-worker")
    try:
        assert await worker.probe() == bundle.gateway_identity()
        process = worker._process
        assert process is not None and process.pid != 0
        assert b"SYNTHETIC_PROVIDER_KEY" not in Path(f"/proc/{process.pid}/environ").read_bytes()
        first, second = await asyncio.gather(worker.start(), worker.start())
        assert first == second and first.startswith("http://127.0.0.1:")
        await node.detach_all()
        assert await worker.start() == first and worker._process is process
        async with aiohttp.ClientSession() as session, session.get(first + "/models") as response:
            assert response.status == 401
    finally:
        await daemon.end_all()
    assert process.returncode == 0
    with pytest.raises(GatewayUnavailableError):
        await worker.start()


async def test_dead_worker_is_not_silently_replaced():
    worker = GatewayProcess(Path(sys.executable))
    try:
        await worker.start()
        process = worker._process
        process.kill()
        await asyncio.wait_for(process.wait(), 5)
        with pytest.raises(GatewayUnavailableError):
            await worker.start()
        with pytest.raises(GatewayUnavailableError):
            await worker.probe()
    finally:
        await worker.close()
