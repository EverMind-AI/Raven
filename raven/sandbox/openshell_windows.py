"""Native Windows SandBox launches using OpenShell's MXC compute driver."""

from __future__ import annotations

import asyncio
import json
import os
import secrets
import tempfile
from collections.abc import Callable
from pathlib import Path, PurePath, PureWindowsPath
from typing import TYPE_CHECKING, Any
from urllib.parse import urlsplit

from raven.sandbox.interfaces import SandboxInitError
from raven.sandbox.mounts import MountTable
from raven.sandbox.openshell_executor import (
    OpenShellControlPlane,
    OpenShellExecutor,
    SDKControlPlane,
    _SandboxLaunch,
    drain_pending_deletes,
)
from raven.sandbox.openshell_windows_runtime import MANAGED_GATEWAY, WindowsOpenShellRuntime

if TYPE_CHECKING:
    from openshell import SandboxClient

WINDOWS_GATEWAY_HELP = "Configure a local OpenShell MXC gateway with mTLS, then run openshell status."


def _registration_root() -> Path:
    config_home = os.environ.get("XDG_CONFIG_HOME") or os.environ.get("APPDATA")
    if not config_home:
        config_home = Path(os.environ.get("HOME") or Path.home()) / ".config"
    return (Path(config_home) / "openshell").resolve()


def _busybox() -> Path:
    path = Path(os.environ.get("OPENSHELL_BUSYBOX") or "")
    if not path.is_absolute() or not path.is_file():
        raise SandboxInitError("Set OPENSHELL_BUSYBOX to the absolute path of the trusted busybox-w32 executable.")
    return path.resolve()


def _connect_gateway(gateway: str | None, registration_root: Path, timeout: float) -> SandboxClient:
    from openshell import SandboxClient, TlsConfig
    from openshell._proto import openshell_pb2

    try:
        name = gateway or os.environ.get("OPENSHELL_GATEWAY")
        if not name:
            name = (registration_root / "active_gateway").read_text(encoding="utf-8").strip()
        if not name or name in (".", "..") or PureWindowsPath(name).name != name or ":" in name:
            raise ValueError("invalid gateway name")
        directory = (registration_root / "gateways" / name).resolve()
        if not directory.is_relative_to(registration_root):
            raise ValueError("gateway registration is outside the OpenShell config directory")
        metadata = json.loads((directory / "metadata.json").read_text(encoding="utf-8"))
        url = urlsplit(metadata["gateway_endpoint"])
        if (
            url.scheme != "https"
            or url.hostname not in ("localhost", "127.0.0.1", "::1")
            or url.username is not None
            or url.path not in ("", "/")
            or url.query
            or url.fragment
            or metadata.get("auth_mode") != "mtls"
        ):
            raise ValueError("expected a loopback HTTPS gateway registered with mTLS")
        port = url.port or 443
        host = "[::1]" if url.hostname == "::1" else url.hostname
        mtls = directory / "mtls"
        client = SandboxClient(
            f"{host}:{port}",
            tls=TlsConfig(ca_path=mtls / "ca.crt", cert_path=mtls / "tls.crt", key_path=mtls / "tls.key"),
            timeout=timeout,
        )
    except (OSError, ValueError, KeyError, TypeError) as exc:
        raise SandboxInitError(
            f"Could not use the OpenShell gateway registration: {exc}. {WINDOWS_GATEWAY_HELP}"
        ) from exc
    try:
        info = client._stub.GetGatewayInfo(openshell_pb2.GetGatewayInfoRequest(), timeout=timeout)
        if not any(driver.name == "mxc" for driver in info.compute_drivers):
            raise SandboxInitError('OpenShell\'s gateway must use compute_driver = "mxc" on Windows.')
        return client
    except BaseException:
        client.close()
        raise


def probe_windows_gateway(gateway: str | None) -> None:
    """Check the Windows prerequisites and authenticate to the configured MXC gateway."""
    if gateway == MANAGED_GATEWAY:
        runtime = WindowsOpenShellRuntime.for_user()
        runtime.ensure_running()
        registration = runtime.registration
    else:
        _busybox()
        registration = _registration_root()
    with _connect_gateway(gateway, registration, timeout=5.0) as client:
        client.list_all(workspace="default", page_size=1)


async def install_windows_openshell(progress: Callable[[str], None]) -> str:
    """Prepare and probe the experimental MXC sandbox on a development host."""
    await asyncio.to_thread(WindowsOpenShellRuntime.for_user().install, progress)
    progress("Testing the OpenShell sandbox")
    with tempfile.TemporaryDirectory(prefix="raven-mxc-workspace-") as workspace:
        executor = WindowsOpenShellExecutor(
            image="mxc:process-container",
            workspace=Path(workspace),
            gateway=MANAGED_GATEWAY,
            network_source=dict,
            verify_timeout=15,
            create_timeout=60,
        )
        try:
            async with executor:
                pass
        finally:
            await drain_pending_deletes()
    return MANAGED_GATEWAY


class _NativePaths(MountTable):
    """MXC grants access to the original host path, without a mount target."""

    @property
    def guest_workspace(self) -> str:
        return str(self.workspace)

    def mounts(self) -> list[tuple[str, str, bool]]:
        grants = {self.workspace: False}
        for host, _, mode in self.extra_volumes:
            path = Path(host).resolve()
            grants[path] = grants.get(path, False) or mode == "ro"
        return [(str(path), str(path), read_only) for path, read_only in grants.items()]

    def roots(self) -> list[tuple[PurePath, str]]:
        return [(Path(host), guest) for host, guest, _ in self.mounts()]

    @staticmethod
    def guest_mount_path(guest_root: str, relative: PurePath) -> str:
        return str(Path(guest_root, relative))

    def translate_process_path(self, text: str) -> str:
        return text


class WindowsOpenShellExecutor(OpenShellExecutor):
    """An MXC sandbox with Windows path grants and a busybox-w32 shell."""

    def __init__(self, image: str, workspace: Path, **kwargs: Any) -> None:
        super().__init__(image, workspace, **kwargs)
        self._managed = WindowsOpenShellRuntime.for_user() if self._gateway == MANAGED_GATEWAY else None
        self._shell = self._managed.busybox if self._managed else _busybox()
        self._registration_root = self._managed.registration if self._managed else _registration_root()
        self._private_gateway_dir = self._managed.gateway if self._managed else self._registration_root
        self._mounts = _NativePaths(self._mounts.workspace.resolve(), self._mounts.extra_volumes)

    def _connect(self) -> SDKControlPlane:
        if self._managed is not None:
            self._managed.ensure_running()
        client = _connect_gateway(self._gateway, self._registration_root, timeout=30.0)
        return SDKControlPlane(gateway=self._gateway, workspace=self._gateway_workspace, client=client)

    @staticmethod
    def _gateway_requirements() -> str:
        return WINDOWS_GATEWAY_HELP

    def _launch(self, network_policies: dict[str, dict]) -> _SandboxLaunch:
        readonly = [self._shell]
        readwrite: list[Path] = []
        for host, _, read_only in self._mounts.mounts():
            path = Path(host)
            (readonly if read_only else readwrite).append(path)
        if self._managed is not None and any(
            path.is_relative_to(self._managed.root) or self._managed.root.is_relative_to(path) for path in readwrite
        ):
            raise SandboxInitError(
                "The managed OpenShell runtime must be outside writable workspace and volume grants."
            )
        for path in [*readonly, *readwrite]:
            if path.parent == path or path.is_relative_to(self._private_gateway_dir):
                raise SandboxInitError(f"Unsafe MXC filesystem grant: {path}. Grant a dedicated workspace directory.")
            if self._private_gateway_dir.is_relative_to(path):
                raise SandboxInitError(
                    f"MXC filesystem grant {path} contains the OpenShell gateway registration. Use a narrower path."
                )
        policy = {
            "version": 1,
            "filesystem": {
                "include_workdir": False,
                "read_only": [str(path) for path in readonly],
                "read_write": [str(path) for path in readwrite],
            },
            # MXC's Win32k lockdown kills console processes at DLL init; the
            # graphical UI grant is what lets busybox start, and the two
            # restrictive grants keep clipboard and input injection closed.
            "ui": {"allow_graphical_ui": True, "clipboard": "none", "allow_input_injection": False},
            "network_policies": self._gateway_network_rules(network_policies),
        }
        return _SandboxLaunch(
            image="mxc:process-container",
            policy=policy,
            driver_config={
                "mxc": {
                    "command": [str(self._shell), "sleep", "2147483647"],
                    "cwd": self._mounts.guest_workspace,
                }
            },
            resources={},
        )

    @staticmethod
    def _gateway_network_rules(rules: dict[str, dict]) -> dict[str, dict]:
        # Raven's POSIX wildcard starts with a slash, which drive paths do not have.
        return {
            name: {
                **rule,
                "binaries": [
                    {**binary, "path": "**"} if binary.get("path") == "/**" else binary
                    for binary in rule.get("binaries", [])
                ],
            }
            for name, rule in rules.items()
        }

    def _command_argv(self, command: str) -> list[str]:
        return [str(self._shell), "sh", "-c", command]

    async def _verify(self, plane: OpenShellControlPlane, name: str) -> None:
        temp = f".raven-openshell-{secrets.token_hex(8)}"
        probe = f"(set -C; : > {temp}) && rm -- {temp} && echo ok"
        result = await self._startup_probe(plane, name, self._command_argv(probe), self._mounts.guest_workspace)
        if result.exit_code != 0 or result.stdout.split() != ["ok"]:
            raise SandboxInitError(
                f"OpenShell sandbox {name} could not write to {self._mounts.guest_workspace}: {result.stderr}"
            )
