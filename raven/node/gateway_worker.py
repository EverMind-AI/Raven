"""Run the optional model gateway in its own environment with a private parent pipe."""

from __future__ import annotations

import asyncio
import fcntl
import json
import os
import sys
from pathlib import Path

from raven.node import bundle
from raven.node.gateway_config import GatewayConfig
from raven.node.gateway_process import _CONTROL_LIMIT
from raven.node.model_gateway import (
    ContractError,
    Device,
    GrantInstall,
    GrantTarget,
    Refusal,
    UsageAck,
    UsageBatch,
    UsagePull,
)
from raven.providers.model_gateway import ModelGateway
from raven.providers.model_gateway.credentials import CredentialStore
from raven.providers.model_gateway.transport import ChatTransport


class _Control:
    """Bind a worker to the installation's trusted policy before admitting a credential."""

    def __init__(self, root: Path | None) -> None:
        self.config = GatewayConfig(root) if root is not None else None
        self.store: CredentialStore | None = None
        self.device: Device | None = None

    def active_store(self) -> CredentialStore:
        if self.store is None:
            raise ContractError(Refusal.GRANT_CLOSED)
        return self.store

    async def reply(self, data: bytes, gateway: ModelGateway) -> dict:
        try:
            operation, params = json.loads(data)
            if operation == "issue":
                store = self.active_store()
                grant = store.resolve(GrantTarget.from_wire(params))
                if grant is None:
                    raise ContractError(Refusal.GRANT_CLOSED)
                token = store.issue(grant, gateway)
                return {"result": {"token": token.agent_token()}, "usage_degraded": store.usage_degraded}
            if operation in ("accept", "completed", "failed", "cancelled", "interrupted"):
                store = self.active_store()
                target = GrantTarget.from_wire(params)
                if operation == "accept":
                    result = await asyncio.to_thread(store.accept, target)
                else:
                    result = await asyncio.to_thread(store.release, target, operation)
                return {"result": result.to_wire(), "usage_degraded": store.usage_degraded}
            if operation in ("usage/pull", "usage/ack"):
                # A slow accounting writer must never trip the supervisor timeout and kill live grants.
                async with asyncio.timeout(3):
                    return await asyncio.to_thread(self._apply, operation, params)
            return await asyncio.to_thread(self._apply, operation, params)
        except ContractError as exc:
            return {"error": exc.code.value}
        except Exception:
            return {"error": Refusal.GATEWAY_UNAVAILABLE.value}

    def _apply(self, operation: str, params: dict) -> dict:
        config = self.config
        if config is None:
            raise ContractError(Refusal.DEVICE_UNAUTHORIZED)
        # Catalogue replacement takes the exclusive side of this lock.
        directory = os.open(config.directory, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        try:
            fcntl.flock(directory, fcntl.LOCK_SH)
            device = config.device()
            if operation == "install":
                delivery = GrantInstall.from_sensitive_params(params, device=device)
                target = delivery.grant.target
            elif operation == "usage/pull":
                target = UsagePull.from_wire(params)
            elif operation == "usage/ack":
                target = UsageAck.from_wire(params)
            elif operation in ("status", "revoke"):
                target = GrantTarget.from_wire(params)
            else:
                raise ContractError()
            if target.device != device or (self.device is not None and self.device != device):
                raise ContractError(Refusal.DEVICE_MISMATCH)
            if self.store is None:
                self.store = CredentialStore(device, verify=config.verify, directory=config.directory)
                self.device = device
            if isinstance(target, (UsagePull, UsageAck)):
                fcntl.flock(directory, fcntl.LOCK_UN)
            if isinstance(target, UsagePull):
                result = self.store.pull(target)
                while len(json.dumps(result.to_wire())) > _CONTROL_LIMIT:
                    if len(result.events) <= 1:
                        raise ContractError(Refusal.GATEWAY_UNAVAILABLE)
                    result = UsageBatch(result.events[: len(result.events) // 2])
            elif isinstance(target, UsageAck):
                result = self.store.ack(target)
            elif operation == "install":
                result = self.store.install(delivery)
            elif operation == "revoke":
                result = self.store.release(target)
            else:
                result = self.store.status(target)
            return {"result": result.to_wire(), "usage_degraded": self.store.usage_degraded}
        finally:
            os.close(directory)


async def main() -> None:
    import httpx  # noqa: F401 - check the optional component dependencies before reporting readiness

    from raven.providers.model_gateway.outbound import approve_endpoint

    identity = bundle.gateway_identity()
    if sys.argv[1:] == ["--check"]:
        print(json.dumps(identity, sort_keys=True))
        return
    control = _Control(Path(sys.argv[2]) if len(sys.argv) == 3 and sys.argv[1] == "--dir" else None)
    transport = ChatTransport(
        lambda grant: control.active_store().credential(grant),
        observe=lambda *args: control.active_store().observe(*args),
        observe_unreachable=lambda *args: control.active_store().observe(*args, upstream_unreachable=True),
    )
    gateway = ModelGateway(resolve=lambda target: control.active_store().resolve(target), infer=transport)
    address = None
    try:
        while command := await asyncio.to_thread(sys.stdin.buffer.readline, _CONTROL_LIMIT):
            if not command.endswith(b"\n"):
                return
            if command == b"probe\n":
                reply = identity
            elif command.startswith(b"endpoint "):
                try:
                    async with asyncio.timeout(5):
                        await approve_endpoint(json.loads(command.removeprefix(b"endpoint ")))
                except (OSError, ValueError):
                    reply = {"approved": False}
                else:
                    reply = {"approved": True}
            elif command.startswith(b"control "):
                reply = await control.reply(command.removeprefix(b"control "), gateway)
            elif command == b"start\n":
                if address is None:
                    address = await gateway.start()
                reply = {"base_url": address}
            else:
                return
            del command
            print(json.dumps(reply), flush=True)
            del reply
    finally:
        try:
            await gateway.close()
        finally:
            await transport.close()
            if control.store is not None:
                await asyncio.to_thread(control.store.close)


if __name__ == "__main__":
    asyncio.run(main())
