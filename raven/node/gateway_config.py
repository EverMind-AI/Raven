"""Authorize and atomically publish a credential-free catalogue on the execution machine."""

from __future__ import annotations

import asyncio
import fcntl
import hashlib
import json
import os
import re
import shutil
import stat
import subprocess
import tempfile
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from raven.node import protocol
from raven.node.gateway_process import GatewayProcess
from raven.node.model_gateway import (
    ConfigApplied,
    ConfigApply,
    ContractError,
    Device,
    Refusal,
    RoutePlan,
    public_params,
)

OPENCODE_BUILD = "1.18.25"


@dataclass(frozen=True)
class _Policy:
    device: Device
    opencode_sha256: str
    endpoints: frozenset[str]
    local_tools: tuple[str, ...]


def _read(path: Path) -> Any:
    info = path.lstat()
    if info.st_uid != os.getuid() or info.st_nlink != 1 or info.st_mode != stat.S_IFREG | 0o600:
        raise PermissionError
    return json.loads(path.read_bytes())


def _check_build(path: str, policy: _Policy) -> str:
    try:
        executable = shutil.which("opencode", path=path)
        if not executable or not os.path.isabs(executable):
            raise ContractError(Refusal.UNSUPPORTED_BUILD)
        with open(executable, "rb") as handle:
            if hashlib.file_digest(handle, "sha256").hexdigest() != policy.opencode_sha256:
                raise ContractError(Refusal.UNSUPPORTED_BUILD)
        with tempfile.TemporaryDirectory() as home:
            version = subprocess.check_output(
                [executable, "--version"],
                stdin=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                env={
                    "PATH": path,
                    "HOME": home,
                    "OPENCODE_DISABLE_MODELS_FETCH": "true",
                    "OPENCODE_DISABLE_AUTOUPDATE": "true",
                },
                cwd=home,
                timeout=5,
            )
    except (OSError, subprocess.SubprocessError):
        raise ContractError(Refusal.UNSUPPORTED_BUILD) from None
    if version.strip() != OPENCODE_BUILD.encode():
        raise ContractError(Refusal.UNSUPPORTED_BUILD)
    return executable


def _check_routes(request: ConfigApply, policy: _Policy) -> None:
    endpoints: dict[str, str] = {}
    for plan in request.plans:
        if plan.preset != "opencode" or plan.build != OPENCODE_BUILD:
            raise ContractError(Refusal.UNSUPPORTED_BUILD)
        if plan.agent_protocol != "chat" or plan.upstream_protocol != "chat":
            raise ContractError(Refusal.UNSUPPORTED_PROTOCOL)
        if plan.client_model != plan.wire_model or any(c in plan.client_model for c in "{}"):
            raise ContractError(Refusal.MODEL_UNAVAILABLE)
        if (
            not {"tools", "streaming"}.issubset(plan.capabilities)
            or not plan.context_window_tokens
            or not plan.max_output_tokens
        ):
            raise ContractError(Refusal.UNSUPPORTED_CAPABILITY)
        if plan.endpoint not in policy.endpoints or endpoints.setdefault(plan.provider, plan.endpoint) != plan.endpoint:
            raise ContractError(Refusal.ENDPOINT_DENIED)


class GatewayConfig:
    """The local policy is provisioned outside the relay by the owner of the dedicated SSH account."""

    def __init__(self, root: Path):
        self.directory = root / "model-gateway"

    def _policy(self) -> _Policy:
        try:
            root = self.directory.parent.lstat()
            if not stat.S_ISDIR(root.st_mode) or root.st_uid != os.getuid() or root.st_mode & 0o022:
                raise PermissionError
            info = self.directory.lstat()
            if info.st_uid != os.getuid() or info.st_mode != stat.S_IFDIR | 0o700:
                raise PermissionError
            data = _read(self.directory / "policy.json")
            if (
                type(data) is not dict
                or data.keys() - {"local_tools"} != {"device", "authorized", "opencode_sha256", "endpoints"}
                or data.get("local_tools", []) not in ([], ["read"])
                or data["authorized"] is not True
                or not isinstance(data["opencode_sha256"], str)
                or not re.fullmatch("[0-9a-f]{64}", data["opencode_sha256"])
                or not isinstance(data["endpoints"], list)
                or not all(isinstance(endpoint, str) for endpoint in data["endpoints"])
            ):
                raise ValueError
            device = Device.from_wire(data["device"])
            if device.machine == "local":
                raise ValueError
            return _Policy(
                device, data["opencode_sha256"], frozenset(data["endpoints"]), tuple(data.get("local_tools", []))
            )
        except (FileNotFoundError, PermissionError, ValueError, RecursionError):
            raise ContractError(Refusal.DEVICE_UNAUTHORIZED) from None
        except OSError:
            raise ContractError(Refusal.GATEWAY_UNAVAILABLE) from None

    def device(self) -> Device:
        return self._policy().device

    def _path(self, device: Device) -> Path:
        scope = json.dumps([device.authority_id, device.installation_id]).encode()
        return self.directory / f"{hashlib.sha256(scope).hexdigest()}.json"

    def _current(self, device: Device) -> ConfigApply | None:
        try:
            data = _read(self._path(device))
        except FileNotFoundError:
            return None
        except (OSError, ValueError, RecursionError):
            raise ContractError(Refusal.GATEWAY_UNAVAILABLE) from None
        current = ConfigApply.from_wire(data)
        if current.device != device:
            raise ContractError(Refusal.DEVICE_MISMATCH)
        return current

    def verify(self, plan: RoutePlan) -> None:
        """Check a new grant against local authorization and the complete active plan."""
        policy = self._policy()
        if plan.device != policy.device:
            raise ContractError(Refusal.DEVICE_MISMATCH)
        current = self._current(policy.device)
        if current is None or plan.revision != current.revision:
            raise ContractError(Refusal.STALE_REVISION)
        if plan not in current.plans:
            raise ContractError(Refusal.MODEL_UNAVAILABLE)
        _check_routes(current, policy)

    def check_workspace(self, workspace: str) -> None:
        try:
            if type(workspace) is not str or not os.path.isabs(workspace):
                raise ValueError
            path = Path(workspace).resolve(strict=True)
            root = self.directory.parent.resolve(strict=True)
            if (
                path.is_relative_to(root)
                or root.is_relative_to(path)
                or not path.is_dir()
                or not os.access(path, os.R_OK | os.W_OK | os.X_OK)
            ):
                raise ValueError
        except (OSError, RuntimeError, ValueError):
            raise ContractError(Refusal.OPERATION_DENIED) from None

    def tools(self, requested: object) -> tuple[str, ...]:
        if not isinstance(requested, list) or requested not in ([], list(self._policy().local_tools)):
            raise ContractError(Refusal.OPERATION_DENIED)
        return tuple(requested)

    async def preflight(
        self,
        plan: RoutePlan,
        workspace: str,
        gateway: GatewayProcess,
        env: Callable[[], Awaitable[dict[str, str]]],
    ) -> str:
        self.verify(plan)
        policy = self._policy()
        self.check_workspace(workspace)
        executable = await asyncio.to_thread(_check_build, (await env()).get("PATH", ""), policy)
        if not await gateway.check_endpoint(plan.endpoint):
            raise ContractError(Refusal.ENDPOINT_DENIED)
        if self._policy() != policy:
            raise ContractError(Refusal.DEVICE_UNAUTHORIZED)
        self.verify(plan)
        return executable

    def _repeated(self, request: ConfigApply) -> bool:
        current = self._current(request.device)
        if current is None or current.revision < request.revision:
            return False
        if current != request:
            raise ContractError(Refusal.STALE_REVISION)
        return True

    def _publish(self, request: ConfigApply, policy: _Policy) -> None:
        # Daemons of different code versions can share one installation's state.
        directory = os.open(self.directory, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        try:
            fcntl.flock(directory, fcntl.LOCK_EX)
            if self._policy() != policy:
                raise ContractError(Refusal.DEVICE_UNAUTHORIZED)
            if self._repeated(request):
                return
            with tempfile.NamedTemporaryFile(dir=self.directory, delete=False) as handle:
                try:
                    handle.write(json.dumps(request.to_wire()).encode())
                    handle.flush()
                    os.fsync(handle.fileno())
                    os.replace(handle.name, self._path(request.device))
                    os.fsync(directory)
                finally:
                    Path(handle.name).unlink(missing_ok=True)
        finally:
            os.close(directory)

    async def apply(
        self,
        params: dict[str, Any],
        device: Device,
        gateway: GatewayProcess,
        env: Callable[[], Awaitable[dict[str, str]]],
    ) -> ConfigApplied:
        policy = self._policy()
        if policy.device != device:
            raise ContractError(Refusal.DEVICE_MISMATCH)
        request = public_params(protocol.MODEL_CONFIG_APPLY, params, device=device)
        if not isinstance(request, ConfigApply):
            raise ContractError()
        _check_routes(request, policy)
        if not self._repeated(request):
            if request.plans:
                await asyncio.to_thread(_check_build, (await env()).get("PATH", ""), policy)
                for endpoint in sorted({p.endpoint for p in request.plans}):
                    if not await gateway.check_endpoint(endpoint):
                        raise ContractError(Refusal.ENDPOINT_DENIED)
            await asyncio.to_thread(self._publish, request, policy)
        return ConfigApplied(device, request.revision)
