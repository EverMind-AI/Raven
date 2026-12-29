"""Supervise the optional model gateway over pipes private to one daemon and its child."""

from __future__ import annotations

import asyncio
import contextlib
import json
import os
import sys
from pathlib import Path
from urllib.parse import urlsplit

from raven.node import bundle, protocol


class GatewayUnavailableError(RuntimeError):
    """The component is absent, incompatible or no longer running."""


class GatewayProcess:
    """One per daemon. Losing a relay never closes or recreates this process."""

    def __init__(self, python: Path | None = None) -> None:
        self._python = python or Path(sys.prefix) / "gateway" / "bin" / "python"
        self._process: asyncio.subprocess.Process | None = None
        self._lock = asyncio.Lock()
        self._closed = False
        self._failed = False
        self._identity: dict | None = None

    async def probe(self) -> dict | None:
        """Verify the installed code and imports without opening an HTTP listener."""
        if self._process is None and not self._python.is_file():
            return None
        return await self._request("probe")

    async def check_endpoint(self, endpoint: str) -> bool:
        command = "endpoint " + json.dumps(endpoint)
        if len(command) >= 8192:
            return False
        # Losing a relay mid-DNS must leave the worker and its private pipe usable.
        reply = asyncio.create_task(self._request(command))
        try:
            return (await asyncio.shield(reply))["approved"]
        except asyncio.CancelledError:
            with contextlib.suppress(GatewayUnavailableError):
                await reply
            raise

    async def start(self) -> str:
        """Start an empty listener. Its address stays on the execution machine."""
        response = await self._request("start")
        return response["base_url"]

    async def _request(self, action: str) -> dict:
        async with self._lock:
            if self._closed or self._failed:
                raise GatewayUnavailableError("model gateway is offline")
            if self._process is None and not self._python.is_file():
                raise GatewayUnavailableError("model gateway is not installed")
            if self._process is not None and self._process.returncode is None and action == "probe" and self._identity:
                return self._identity.copy()
            try:
                async with asyncio.timeout(10):
                    if self._process is None:
                        self._process = await asyncio.create_subprocess_exec(
                            str(self._python),
                            "-I",
                            "-m",
                            "raven.node.gateway_worker",
                            stdin=asyncio.subprocess.PIPE,
                            stdout=asyncio.subprocess.PIPE,
                            stderr=asyncio.subprocess.DEVNULL,
                            env={"PATH": os.defpath},
                            limit=4096,
                        )
                        self._identity = await self._exchange("probe")
                        if action == "probe":
                            return self._identity.copy()
                    return await self._exchange(action)
            except asyncio.CancelledError:
                self._failed = True
                await self._stop()
                raise
            except (OSError, ValueError, TimeoutError, GatewayUnavailableError):
                self._failed = True
                await self._stop()
                raise GatewayUnavailableError("model gateway failed verification or stopped") from None

    async def _exchange(self, action: str) -> dict:
        child = self._process
        if child is None or child.stdin is None or child.stdout is None or child.returncode is not None:
            raise GatewayUnavailableError("model gateway stopped")
        child.stdin.write(action.encode("ascii") + b"\n")
        await child.stdin.drain()
        response = json.loads(await child.stdout.readline())
        if action == "probe":
            if (
                not isinstance(response, dict)
                or set(response) != {"protocol", "digest", "requirements"}
                or response["protocol"] != protocol.MODEL_GATEWAY_PROTOCOL
                or response["digest"] != bundle.digest()
                or not isinstance(response["requirements"], list)
                or len(response["requirements"]) != len(protocol.MODEL_GATEWAY_REQUIREMENTS)
                or any(
                    not isinstance(pin, str) or not pin.startswith(f"{name}==")
                    for name, pin in zip(protocol.MODEL_GATEWAY_REQUIREMENTS, response["requirements"], strict=True)
                )
            ):
                raise GatewayUnavailableError("model gateway needs an upgrade")
        elif action.startswith("endpoint "):
            if not isinstance(response, dict) or type(response.get("approved")) is not bool:
                raise GatewayUnavailableError("invalid gateway response")
        else:
            url = response.get("base_url") if isinstance(response, dict) else None
            port = urlsplit(url).port if isinstance(url, str) else None
            if not port or url != f"http://127.0.0.1:{port}/v1":
                raise GatewayUnavailableError("invalid model gateway address")
        return response

    async def close(self) -> None:
        async with self._lock:
            self._closed = True
            await self._stop()

    async def _stop(self) -> None:
        child, self._process = self._process, None
        if child is not None:
            if child.stdin is not None:
                child.stdin.close()
            try:
                await asyncio.wait_for(child.wait(), 3)
            except TimeoutError:
                child.kill()
                await child.wait()
