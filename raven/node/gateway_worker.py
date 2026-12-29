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
from raven.node.model_gateway import ContractError, Device, GrantInstall, GrantTarget, Refusal
from raven.providers.model_gateway.credentials import CredentialStore


class _Control:
    """Bind a worker to the installation's trusted policy before admitting a credential."""

    def __init__(self, root: Path | None) -> None:
        self.config = GatewayConfig(root) if root is not None else None
        self.store: CredentialStore | None = None
        self.device: Device | None = None

    def _apply(self, data: bytes) -> dict:
        config = self.config
        if config is None:
            raise ContractError(Refusal.DEVICE_UNAUTHORIZED)
        # Catalogue replacement takes the exclusive side of this lock.
        directory = os.open(config.directory, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        try:
            fcntl.flock(directory, fcntl.LOCK_SH)
            device = config.device()
            operation, params = json.loads(data)
            if operation == "install":
                delivery = GrantInstall.from_sensitive_params(params, device=device)
                target = delivery.grant.target
            elif operation in ("status", "revoke"):
                target = GrantTarget.from_wire(params)
            else:
                raise ContractError()
            if target.device != device or (self.device is not None and self.device != device):
                raise ContractError(Refusal.DEVICE_MISMATCH)
            if self.store is None:
                self.store = CredentialStore(device, verify=config.verify, directory=config.directory)
                self.device = device
            if operation == "install":
                result = self.store.install(delivery)
            elif operation == "revoke":
                result = self.store.release(target)
            else:
                result = self.store.status(target)
            return {"result": result.to_wire(), "usage_degraded": self.store.usage_degraded}
        finally:
            os.close(directory)

    def reply(self, data: bytes) -> dict:
        try:
            return self._apply(data)
        except ContractError as exc:
            return {"error": exc.code.value}
        except Exception:
            # Only public refusal codes may cross the pipe, including on storage faults.
            return {"error": Refusal.GATEWAY_UNAVAILABLE.value}


async def main() -> None:
    import httpx  # noqa: F401 - check the optional component dependencies before reporting readiness

    from raven.providers.model_gateway import ModelGateway
    from raven.providers.model_gateway.outbound import approve_endpoint

    identity = bundle.gateway_identity()
    if sys.argv[1:] == ["--check"]:
        print(json.dumps(identity, sort_keys=True))
        return
    control = _Control(Path(sys.argv[2]) if len(sys.argv) == 3 and sys.argv[1] == "--dir" else None)
    gateway = ModelGateway()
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
                reply = await asyncio.to_thread(control.reply, command.removeprefix(b"control "))
            elif command == b"start\n":
                if address is None:
                    address = await gateway.start()
                reply = {"base_url": address}
            else:
                return
            del command
            print(json.dumps(reply), flush=True)
    finally:
        try:
            await gateway.close()
        finally:
            if control.store is not None:
                await asyncio.to_thread(control.store.close)


if __name__ == "__main__":
    asyncio.run(main())
