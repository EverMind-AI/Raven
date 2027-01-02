"""Supervise the optional model gateway over pipes private to one daemon and its child."""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import os
import re
import sys
from collections import Counter
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import urlsplit

from raven.node import bundle, protocol
from raven.node.model_gateway import (
    ContractError,
    DispatchStatus,
    Grant,
    GrantInstall,
    GrantReceipt,
    GrantTarget,
    LocalToken,
    Refusal,
    UsageAck,
    UsageBatch,
    UsagePull,
)

_CONTROL_LIMIT = 65536


@dataclass(frozen=True, slots=True, repr=False)
class _Control:
    operation: str
    payload: GrantInstall | GrantTarget | UsagePull | UsageAck

    workspace: str | None = None
    local_tools: tuple[str, ...] = ()

    def encode(self) -> bytes:
        if isinstance(self.payload, GrantInstall):
            params = {**self.payload.grant.to_wire(), "api_key": self.payload.upstream_key()}
        else:
            params = self.payload.to_wire()
        data = b"control " + json.dumps([self.operation, params]).encode("ascii") + b"\n"
        if len(data) > _CONTROL_LIMIT:
            raise ContractError()
        return data


class GatewayUnavailableError(RuntimeError):
    """The component is absent, incompatible or no longer running."""


class GatewayProcess:
    """One per daemon. Losing a relay never closes or recreates this process."""

    def __init__(self, python: Path | None = None, *, root: Path | None = None) -> None:
        self._python = python or Path(sys.prefix) / "gateway" / "bin" / "python"
        self._process: asyncio.subprocess.Process | None = None
        self._lock = asyncio.Lock()
        self._closed = False
        self._failed = False
        self._identity: dict | None = None
        self._root = root
        self._installed: dict[GrantTarget, tuple[Grant, str | None, tuple[str, ...]]] = {}
        self._installing: Counter[str] = Counter()
        self.usage_degraded = False

    @property
    def has_grants(self) -> bool:
        child = self._process
        return bool(self._installing) or bool(self._installed and child is not None and child.returncode is None)

    def reserves(self, task: str) -> bool:
        """Prevent an ordinary Agent launch from taking a managed task id."""
        return task in self._installing or (
            self.has_grants and any(g.task == task for g, _, _ in self._installed.values())
        )

    def installed(self, target: GrantTarget, task: str, workspace: str, local_tools: tuple[str, ...]) -> Grant:
        binding = self._installed.get(target)
        if binding is None or not self.has_grants:
            raise ContractError(Refusal.GRANT_CLOSED)
        if (binding[0].task, binding[1], binding[2]) != (task, workspace, local_tools):
            raise ContractError(Refusal.DISPATCH_CONFLICT)
        return binding[0]

    async def install(
        self, delivery: GrantInstall, *, workspace: str | None = None, local_tools: tuple[str, ...] = ()
    ) -> GrantReceipt:
        """Forward one authenticated install privately and verify its public acknowledgement."""
        grant = delivery.grant
        self._installing[grant.task] += 1
        try:
            return GrantReceipt.from_wire(await self._control(_Control("install", delivery, workspace, local_tools)))
        finally:
            self._installing[grant.task] -= 1
            if not self._installing[grant.task]:
                del self._installing[grant.task]

    async def issue(self, grant: Grant) -> LocalToken:
        result = await self._control(_Control("issue", grant.target))
        token = result.get("token")
        if not isinstance(token, str) or not re.fullmatch(r"[A-Za-z0-9_-]{43}", token):
            raise GatewayUnavailableError("invalid local token")
        return LocalToken(grant, token)

    async def accept(self, grant: Grant) -> DispatchStatus:
        status = DispatchStatus.from_wire(await self._control(_Control("accept", grant.target)))
        if status != DispatchStatus(grant.target, grant.task, "accepted", "installed"):
            raise GatewayUnavailableError("unexpected gateway dispatch status")
        return status

    async def finish(self, target: GrantTarget, status: str) -> GrantReceipt:
        if status not in ("completed", "failed", "cancelled", "interrupted"):
            raise ContractError()
        return GrantReceipt.from_wire(await self._control(_Control(status, target)))

    async def status(self, target: GrantTarget) -> DispatchStatus:
        result = DispatchStatus.from_wire(await self._control(_Control("status", target)))
        if result.target != target:
            raise GatewayUnavailableError("unexpected gateway dispatch status")
        return result

    async def pull(self, request: UsagePull) -> UsageBatch:
        batch = UsageBatch.from_wire(await self._control(_Control(protocol.USAGE_PULL, request)))
        batch.through(request)
        return batch

    async def ack(self, request: UsageAck) -> UsageAck:
        if UsageAck.from_wire(await self._control(_Control(protocol.USAGE_ACK, request))) != request:
            raise ContractError()
        return request

    async def revoke(self, target: GrantTarget) -> GrantReceipt:
        return GrantReceipt.from_wire(await self._control(_Control("revoke", target)))

    async def _control(self, command: _Control | str) -> dict:
        if self._root is None and isinstance(command, _Control):
            raise ContractError(Refusal.DEVICE_UNAUTHORIZED)
        # A disconnected relay must not abandon the response in the shared pipe.
        reply = asyncio.create_task(self._request(command))
        try:
            return await asyncio.shield(reply)
        except asyncio.CancelledError:
            with contextlib.suppress(GatewayUnavailableError, ContractError):
                await reply
            raise

    def _result(self, command: _Control, response: dict) -> dict:
        if type(response) is not dict:
            raise GatewayUnavailableError("invalid gateway control response")
        if "error" in response:
            if response["error"] in Refusal:
                raise ContractError(Refusal(response["error"]))
            raise GatewayUnavailableError("unknown gateway refusal")
        if set(response) != {"result", "usage_degraded"} or type(response["usage_degraded"]) is not bool:
            raise GatewayUnavailableError("invalid gateway control response")
        if response["usage_degraded"] and not self.usage_degraded:
            logging.getLogger(__name__).warning("Model gateway usage storage is degraded")
        self.usage_degraded = response["usage_degraded"]
        # Update under the pipe lock, even if the relay lost the receipt.
        if isinstance(command.payload, GrantInstall):
            grant = command.payload.grant
            receipt = GrantReceipt.from_wire(response["result"])
            if receipt != GrantReceipt(grant.task, grant.grant_id, grant.key_version, "installed"):
                raise GatewayUnavailableError("unexpected gateway grant receipt")
            binding = (grant, command.workspace, command.local_tools)
            if self._installed.setdefault(grant.target, binding) != binding:
                raise ContractError(Refusal.DISPATCH_CONFLICT)
        elif isinstance(command.payload, GrantTarget) and command.operation in (
            "revoke",
            "completed",
            "failed",
            "cancelled",
            "interrupted",
        ):
            receipt = GrantReceipt.from_wire(response["result"])
            if receipt.grant_id != command.payload.grant_id or receipt.status != "released":
                raise GatewayUnavailableError("unexpected gateway release receipt")
            self._installed.pop(command.payload, None)
        return response["result"]

    async def probe(self) -> dict | None:
        """Verify the installed code and imports without opening an HTTP listener."""
        if self._process is None and not self._python.is_file():
            return None
        return await self._control("probe")

    async def check_endpoint(self, endpoint: str) -> bool:
        command = "endpoint " + json.dumps(endpoint)
        if len(command) >= 8192:
            return False
        return (await self._control(command))["approved"]

    async def start(self) -> str:
        """Start an empty listener. Its address stays on the execution machine."""
        response = await self._control("start")
        return response["base_url"]

    async def _request(self, action: str | _Control) -> dict:
        async with self._lock:
            if self._closed or self._failed:
                raise GatewayUnavailableError("model gateway is offline")
            if self._process is None and not self._python.is_file():
                raise GatewayUnavailableError("model gateway is not installed")
            if self._process is not None and self._process.returncode is None and action == "probe" and self._identity:
                return self._identity.copy()
            try:
                if self._process is None:
                    # Cold imports on small machines can outlast the normal control request budget.
                    async with asyncio.timeout(45):
                        self._process = await asyncio.create_subprocess_exec(
                            str(self._python),
                            "-I",
                            "-m",
                            "raven.node.gateway_worker",
                            *(("--dir", str(self._root)) if self._root is not None else ()),
                            stdin=asyncio.subprocess.PIPE,
                            stdout=asyncio.subprocess.PIPE,
                            stderr=asyncio.subprocess.DEVNULL,
                            env={"PATH": os.defpath},
                            limit=_CONTROL_LIMIT + 4096,
                        )
                        self._identity = await self._exchange("probe")
                    if action == "probe":
                        return self._identity.copy()
                async with asyncio.timeout(10):
                    return await self._exchange(action)
            except asyncio.CancelledError:
                self._failed = True
                await self._stop()
                raise
            except ContractError:
                raise
            except (OSError, ValueError, TimeoutError, GatewayUnavailableError):
                self._failed = True
                await self._stop()
                raise GatewayUnavailableError("model gateway failed verification or stopped") from None

    async def _exchange(self, action: str | _Control) -> dict:
        child = self._process
        if child is None or child.stdin is None or child.stdout is None or child.returncode is not None:
            raise GatewayUnavailableError("model gateway stopped")
        child.stdin.write(action.encode() if isinstance(action, _Control) else action.encode("ascii") + b"\n")
        await child.stdin.drain()
        response = json.loads(await child.stdout.readline())
        if isinstance(action, _Control):
            return self._result(action, response)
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

    async def wait_stopped(self) -> None:
        if self._process is not None:
            await self._process.wait()

    async def close(self) -> None:
        async with self._lock:
            self._closed = True
            await self._stop()

    async def _stop(self) -> None:
        self._installed.clear()
        child, self._process = self._process, None
        if child is not None:
            if child.stdin is not None:
                child.stdin.close()
            try:
                await asyncio.wait_for(child.wait(), 3)
            except TimeoutError:
                child.kill()
                await child.wait()
