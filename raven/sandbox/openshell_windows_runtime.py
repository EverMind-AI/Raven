"""Install and run the private OpenShell MXC gateway selected by Windows onboarding."""

from __future__ import annotations

import base64
import hashlib
import importlib
import json
import os
import platform
import shutil
import socket
import ssl
import subprocess
import sys
import sysconfig
import tarfile
import tempfile
import time
import tomllib
import zipfile
from collections.abc import Callable
from contextlib import suppress
from dataclasses import dataclass
from pathlib import Path, PurePosixPath
from urllib.parse import urlsplit

import httpx

from raven.sandbox.interfaces import SandboxInitError
from raven.utils.atomic_io import atomic_replace
from raven.utils.portable_lock import file_lock

MANAGED_GATEWAY = "raven-managed-mxc"
_OPENSHELL_VERSION = "0.1.9"
_OPENSHELL_RELEASE = f"https://github.com/ai-openshell/openshell/releases/download/v{_OPENSHELL_VERSION}"
_MXC_URL = "https://registry.npmjs.org/@microsoft/mxc-sdk/-/mxc-sdk-1.0.1.tgz"
_MXC_SHA512 = "2cP925G5+lQyKzjBVha8uNtVd7XESgDBtgi1yCYYSo9M3xiFyZWtCO4SWPGTk509rdI6nqjyGcZxvEP3t6l8Hg=="
_BUSYBOX_RELEASE = "https://frippery.org/files/busybox"
_WHEEL_ORIGIN = "https://files.pythonhosted.org/packages/"
_DOWNLOAD_HOSTS = frozenset(
    {
        "github.com",
        "release-assets.githubusercontent.com",
        "objects.githubusercontent.com",
        "registry.npmjs.org",
        "frippery.org",
        "files.pythonhosted.org",
    }
)
_MAX_DOWNLOAD = 128 * 1024 * 1024
_NVIDIA_BINARIES = (
    "openshell.exe",
    "openshell-gateway.exe",
    "openshell-supervisor.exe",
    "openshell-windows-sandbox.exe",
)
_PKI_FILES = (
    "ca.crt",
    "server/tls.crt",
    "server/tls.key",
    "client/tls.crt",
    "client/tls.key",
    "jwt/signing.pem",
    "jwt/public.pem",
    "jwt/kid",
)

# The Windows wheels from uv.lock, for installing the optional SDK into an existing Raven environment.
_SDK_WHEELS = (
    (
        "1d/4a/4e06ff5d0e1ffabad396dfbe31355629203b846d35b1d99d940098fa4141/openshell-0.1.8-py3-none-any.whl",
        "4f2c802933b34eb20b4bf0cd6cb79bfc085bbb2b3fcb934772f30d6ff5ad7bfd",
    ),
    (
        "88/39/799be3f2f0f38cc727ee3b4f1445fe6d5e4133064ec2e4115069418a5bb6/cloudpickle-3.1.2-py3-none-any.whl",
        "9acb47f6afd73f60dc1df93bb801b472f05ff42fa6c84167d25cb206be1fbf4a",
    ),
)
_GRPCIO_WHEELS = {
    (3, 12): (
        "dd/48/4030a63540089d00a36cea15282623bcf084a5ea4c0ffc4685a42ef0f342/grpcio-1.85.1-cp312-cp312-win_amd64.whl",
        "eaad7e6aa9ac3aded4f6bc86a18bf2cff3de356f972bf32a5558df9788085b85",
    ),
    (3, 13): (
        "f9/f0/d2448e860d884e8c89dd9135cd9373df064c10227d90973d822c2125428d/grpcio-1.85.1-cp313-cp313-win_amd64.whl",
        "c17d61af28b322c48ab3881c685e5f6e7e367c56844cf589ee7707be9477b969",
    ),
    (3, 14): (
        "48/c9/68a6bbd2450f08942c3056acd8995ac28af2b4eeb0574c0a8e59fa59b140/grpcio-1.85.1-cp314-cp314-win_amd64.whl",
        "5f015600190124813032da0560ec950c13c257f77c1307abd77c393c0994f76f",
    ),
    (3, 15): (
        "ea/b8/b7cff7b9e1ff7b6a8d36a19ce8b9c575963e71fcbb3878b276cff6748b05/grpcio-1.85.1-cp315-cp315-win_amd64.whl",
        "b32f39c56d22d2e8722eececd4376074d94e01595a29f4f944ae0b6cea1caa70",
    ),
}


@dataclass(frozen=True)
class _WindowsBuild:
    archive_sha256: str
    openshell_sha256: tuple[str, ...]
    mxc_sha256: str
    busybox_variant: str
    busybox_sha256: str

    def binaries(self) -> dict[str, str]:
        return {
            **dict(zip(_NVIDIA_BINARIES, self.openshell_sha256, strict=True)),
            "wxc-exec.exe": self.mxc_sha256,
            "busybox.exe": self.busybox_sha256,
        }


_BUILDS = {
    "x64": _WindowsBuild(
        "f95c30cfc957d1d3150269c6e681c5cadec4a717408956e7ff3a9d265056ffc4",
        (
            "6ceb2c281e607b0dae48b58a04779c78e9747473db1f6006ba95b39326ae331d",
            "73693d257b7d04e7cff70fbb87469a2421e5ee835d7d8c01fe5efd7cdf8c36b3",
            "5361660bcf9072b839786555387d60dbc1867be0c932ce2bd4b68792dc0c68c6",
            "168079859f5ff02983114f8878910e11604110082343f6e84b279ea7039c552e",
        ),
        "090f5d1f7bb93104ab08dcd4e8034ef954aeefcdaf6658dde5f7dff4cfc12f3a",
        "u",
        "6e263d154d8548d1eb936f65d1d8312c80df31c45974e48d6335e4dcc0f4f34c",
    ),
    "arm64": _WindowsBuild(
        "253413c616685ca1633a9f9d279ae4514c493a1a996c057e88feb53d9dba8131",
        (
            "b10173660cba40a99c5e929adfa08c72669d9bd485f95ef87a5d7b09c5d5b806",
            "94d9e156113f595cd3be53a7594db58fa5d8da2e29af46db01f884b8941bb0b1",
            "0e64891ea7b641d498cf5a59d31bcf4555ae4a4a1e9500633cc1f4da78984348",
            "9b8e7ff97b2bb83093e8634800aa2df66309428922e20357ec82e65b09922d15",
        ),
        "91aa4171e8809f33f19622c381116188eab7d8c8cffad231230a31b58146ee77",
        "a",
        "e67f873d19d58c535cc9f0c4965ffd622e19b7bab87e3da89cb2185fb54464d7",
    ),
}


def _download(url: str, target: Path) -> None:
    try:
        with httpx.Client(timeout=30) as client:
            for _ in range(5):
                parsed = urlsplit(url)
                if parsed.scheme != "https" or parsed.hostname not in _DOWNLOAD_HOSTS:
                    raise SandboxInitError("The OpenShell download redirected outside the approved release hosts.")
                with client.stream("GET", url) as response:
                    if response.next_request is not None:
                        url = str(response.next_request.url)
                        continue
                    response.raise_for_status()
                    size = 0
                    with target.open("wb") as output:
                        for chunk in response.iter_bytes():
                            size += len(chunk)
                            if size > _MAX_DOWNLOAD:
                                raise SandboxInitError(f"The {target.name} download exceeded the expected size limit.")
                            output.write(chunk)
                    return
    except httpx.HTTPError as exc:
        raise SandboxInitError(f"Could not download {target.name}. Check the network and retry.") from exc
    raise SandboxInitError(f"Too many redirects while downloading {target.name}.")


def _digest(path: Path, algorithm: str = "sha256") -> bytes:
    with path.open("rb") as data:
        return hashlib.file_digest(data, algorithm).digest()


def _unpack_nvidia(archive: Path, target: Path) -> None:
    with zipfile.ZipFile(archive) as source:
        for name in _NVIDIA_BINARIES:
            matches = [
                entry for entry in source.infolist() if PurePosixPath(entry.filename).parts[-2:] == ("bin", name)
            ]
            if len(matches) != 1:
                raise SandboxInitError(f"The OpenShell release archive does not contain exactly one {name}.")
            with source.open(matches[0]) as item, (target / name).open("wb") as output:
                shutil.copyfileobj(item, output)


def _unpack_mxc(archive: Path, target: Path, arch: str) -> None:
    with tarfile.open(archive, "r:gz") as source:
        entry = source.getmember(f"package/bin/{arch}/wxc-exec.exe")
        item = source.extractfile(entry) if entry.isfile() else None
        if item is None:
            raise SandboxInitError("The Microsoft MXC SDK archive is missing its executable.")
        with item, target.open("wb") as output:
            shutil.copyfileobj(item, output)


def _run(
    argv: list[str], *, action: str, env: dict[str, str] | None = None, cwd: Path | None = None, timeout: int = 90
) -> str:
    try:
        result = subprocess.run(
            argv,
            stdin=subprocess.DEVNULL,
            capture_output=True,
            encoding="utf-8",
            errors="replace",
            env=env,
            cwd=cwd,
            timeout=timeout,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise SandboxInitError(f"Could not {action}.") from exc
    if result.returncode != 0:
        raise SandboxInitError(f"Could not {action} (exit {result.returncode}).")
    return result.stdout


def _verify_publishers(directory: Path) -> None:
    publishers = {str(directory / name): "NVIDIA Corporation" for name in _NVIDIA_BINARIES}
    publishers[str(directory / "wxc-exec.exe")] = "Microsoft Corporation"
    script = """
        $ErrorActionPreference = 'Stop'
        foreach ($file in (ConvertFrom-Json $env:RAVEN_MXC_PUBLISHERS).PSObject.Properties) {
            $signature = Get-AuthenticodeSignature -LiteralPath $file.Name
            if ($signature.Status -ne 'Valid' -or
                $signature.SignerCertificate.GetNameInfo('SimpleName', $false) -ne $file.Value) { exit 1 }
        }
        """
    powershell = _system_root() / "System32" / "WindowsPowerShell" / "v1.0" / "powershell.exe"
    _run(
        [
            str(powershell),
            "-NoProfile",
            "-NonInteractive",
            "-EncodedCommand",
            base64.b64encode(script.encode("utf-16-le")).decode("ascii"),
        ],
        action="verify the NVIDIA and Microsoft Authenticode signatures",
        env={**_windows_environment(), "RAVEN_MXC_PUBLISHERS": json.dumps(publishers)},
    )


def _system_root() -> Path:
    return Path(os.environ.get("SystemRoot") or r"C:\Windows")


def _windows_environment() -> dict[str, str]:
    names = {"TEMP", "TMP", "LOCALAPPDATA", "APPDATA", "USERPROFILE", "PROGRAMDATA"}
    root = _system_root()
    system = root / "System32"
    return {
        **{key: value for key, value in os.environ.items() if key.upper() in names},
        "SystemRoot": str(root),
        "WINDIR": str(root),
        "PATH": ";".join(map(str, (system, root, system / "Wbem"))),
        "COMSPEC": str(system / "cmd.exe"),
    }


def _check_mxc(executable: Path) -> None:
    output = _run([str(executable), "--probe"], action="probe Microsoft MXC", env=_windows_environment(), timeout=45)
    try:
        facts = json.loads(output)
        probes = facts["probes"]
        ready = (
            facts["tier"] == "base-container"
            and facts["needsDaclAugmentation"] is False
            and probes["baseContainerSupportsDenyPaths"] is True
            and probes["baseContainerSupportsIngressHostLoopbackAllow"] is True
        )
    except (ValueError, TypeError, KeyError) as exc:
        raise SandboxInitError("Microsoft MXC returned an invalid capability report.") from exc
    if not ready:
        raise SandboxInitError(
            "This PC cannot run the MXC sandbox. Windows 11 24H2 or later with the September 2026 update "
            "or newer and native ProcessContainer support is required."
        )


def _ensure_sdk() -> None:
    try:
        from openshell import SandboxClient  # noqa: F401

        return
    except ImportError:
        pass
    candidates = (Path(directory.strip('"')) / "uv.exe" for directory in os.get_exec_path())
    uv = next((path for path in candidates if path.is_absolute() and path.is_file()), None)
    if uv is None:
        raise SandboxInitError("Automatic installation of the OpenShell Python SDK requires uv on PATH.")
    grpcio = _GRPCIO_WHEELS.get(sys.version_info[:2])
    if (
        grpcio is None
        or sys.implementation.name != "cpython"
        or sysconfig.get_platform() != "win-amd64"
        or sysconfig.get_config_var("Py_GIL_DISABLED")
    ):
        raise SandboxInitError("Automatic installation of the OpenShell SDK requires standard x64 CPython 3.12-3.15.")
    with tempfile.TemporaryDirectory(prefix="raven-openshell-sdk-") as temporary:
        directory = Path(temporary)
        wheels = []
        for path, sha256 in (*_SDK_WHEELS, grpcio):
            wheel = directory / PurePosixPath(path).name
            _download(_WHEEL_ORIGIN + path, wheel)
            if _digest(wheel).hex() != sha256:
                raise SandboxInitError(f"The {wheel.name} download failed its SHA-256 check.")
            wheels.append(str(wheel))
        _run(
            [
                str(uv),
                "pip",
                "install",
                "--python",
                sys.executable,
                "--no-config",
                "--offline",
                "--no-index",
                "--no-deps",
                "--only-binary",
                ":all:",
                *wheels,
            ],
            action="install the OpenShell Python SDK into Raven's environment",
            env=_windows_environment(),
            cwd=directory,
            timeout=180,
        )
    importlib.invalidate_caches()


def _loopback_listening(port: int) -> bool:
    try:
        with socket.create_connection(("127.0.0.1", port), timeout=0.4):
            return True
    except OSError:
        return False


def _free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as listener:
        listener.bind(("127.0.0.1", 0))
        return listener.getsockname()[1]


def _native_machine() -> int | None:
    if os.name != "nt":
        return None
    import ctypes
    from ctypes import wintypes

    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel.GetCurrentProcess.argtypes = []
    kernel.GetCurrentProcess.restype = wintypes.HANDLE
    query = getattr(kernel, "IsWow64Process2", None)
    if query is None:
        return None
    query.argtypes = [wintypes.HANDLE, ctypes.POINTER(wintypes.USHORT), ctypes.POINTER(wintypes.USHORT)]
    query.restype = wintypes.BOOL
    process, native = wintypes.USHORT(), wintypes.USHORT()
    if query(kernel.GetCurrentProcess(), ctypes.byref(process), ctypes.byref(native)):
        return native.value
    return None


class WindowsOpenShellRuntime:
    """A versioned runtime and a loopback gateway owned by the current Windows user."""

    def __init__(self, root: Path, arch: str) -> None:
        self.root = root
        self.arch = arch
        self.bin = root / f"runtime-{_OPENSHELL_VERSION}-{arch}"
        self.gateway = root / "gateway"
        self.registration = self.gateway / "client" / "openshell"
        self.busybox = self.bin / "busybox.exe"
        self._pki = self.gateway / "pki"
        self._config = self.gateway / "gateway.toml"
        self._lock = root / "gateway.lock"

    @classmethod
    def for_user(cls) -> WindowsOpenShellRuntime:
        native = _native_machine()
        if native is not None:
            arch = {0x8664: "x64", 0xAA64: "arm64"}.get(native)
        else:
            machine = (os.environ.get("PROCESSOR_ARCHITEW6432") or platform.machine()).lower()
            arch = {"amd64": "x64", "x86_64": "x64", "arm64": "arm64", "aarch64": "arm64"}.get(machine)
        local_app_data = os.environ.get("LOCALAPPDATA")
        if arch is None or not local_app_data:
            raise SandboxInitError("Automatic OpenShell setup requires an x64 or ARM64 Windows user account.")
        return cls((Path(local_app_data) / "Raven" / "OpenShell").resolve(), arch)

    def install(self, progress: Callable[[str], None]) -> None:
        if sys.getwindowsversion().build < 26100:
            raise SandboxInitError("Automatic OpenShell setup requires Windows 11 24H2 or later.")
        try:
            with file_lock(self._lock):
                if not self._valid_bins(self.bin):
                    progress("Downloading and verifying the OpenShell runtime")
                    self._install_bins()
                progress("Checking Microsoft MXC support")
                _check_mxc(self.bin / "wxc-exec.exe")
                progress("Checking the OpenShell Python SDK")
                _ensure_sdk()
                progress("Preparing the local OpenShell gateway")
                self._prepare_gateway()
        except (OSError, ValueError, KeyError, zipfile.BadZipFile, tarfile.TarError) as exc:
            raise SandboxInitError(f"Could not set up the OpenShell runtime under {self.root}: {exc}") from exc

    def _valid_bins(self, directory: Path) -> bool:
        try:
            return all(
                _digest(directory / name).hex() == expected for name, expected in _BUILDS[self.arch].binaries().items()
            )
        except OSError:
            return False

    def _install_bins(self) -> None:
        pin = _BUILDS[self.arch]
        with tempfile.TemporaryDirectory(dir=self.root) as temporary:
            scratch = Path(temporary)
            payload = scratch / "bin"
            payload.mkdir()
            archive = scratch / "OpenShell Windows.zip"
            mxc = scratch / "Microsoft MXC SDK.tgz"
            _download(f"{_OPENSHELL_RELEASE}/OpenShell-Windows-{_OPENSHELL_VERSION}-{self.arch}.zip", archive)
            if _digest(archive).hex() != pin.archive_sha256:
                raise SandboxInitError("The OpenShell release archive failed its SHA-256 check.")
            _unpack_nvidia(archive, payload)
            _download(_MXC_URL, mxc)
            if base64.b64encode(_digest(mxc, "sha512")).decode("ascii") != _MXC_SHA512:
                raise SandboxInitError("The Microsoft MXC SDK archive failed its SHA-512 check.")
            _unpack_mxc(mxc, payload / "wxc-exec.exe", self.arch)
            _download(
                f"{_BUSYBOX_RELEASE}/busybox-w64{pin.busybox_variant}-FRP-6075-g169694ebd.exe", payload / "busybox.exe"
            )
            if not self._valid_bins(payload):
                raise SandboxInitError("An OpenShell, MXC or BusyBox executable failed its SHA-256 check.")
            _verify_publishers(payload)
            self.bin.mkdir(exist_ok=True)
            for name in pin.binaries():
                os.replace(payload / name, self.bin / name)

    def _environment(self) -> dict[str, str]:
        return {
            **_windows_environment(),
            "XDG_CONFIG_HOME": str(self.registration.parent),
            "XDG_STATE_HOME": str(self.gateway / "state"),
            "XDG_DATA_HOME": str(self.gateway / "data"),
            "OPENSHELL_LOCAL_TLS_DIR": str(self._pki),
            "OPENSHELL_SYSTEM_GATEWAY_DIR": str(self.gateway / "system-registry"),
            "OPENSHELL_TELEMETRY_ENABLED": "false",
        }

    def _prepare_gateway(self) -> None:
        self.gateway.mkdir(exist_ok=True)
        if not all((self._pki / name).is_file() for name in _PKI_FILES):
            with tempfile.TemporaryDirectory(dir=self.gateway) as temporary:
                scratch = Path(temporary)
                _run(
                    [
                        str(self.bin / "openshell-gateway.exe"),
                        "generate-certs",
                        "--output-dir",
                        str(scratch / "pki"),
                        "--server-san",
                        "127.0.0.1",
                        "--server-san",
                        "host.openshell.internal",
                    ],
                    action="generate certificates for the local OpenShell gateway",
                    env={**self._environment(), "XDG_CONFIG_HOME": str(scratch / "registry")},
                )
                bundle = scratch / "pki"
                if not all((bundle / name).is_file() for name in _PKI_FILES):
                    raise SandboxInitError("OpenShell did not generate a complete certificate bundle.")
                for name in _PKI_FILES:
                    source, target = bundle / name, self._pki / name
                    target.parent.mkdir(parents=True, exist_ok=True)
                    os.replace(source, target)
        if not self._config.is_file():
            atomic_replace(self._config, self._render_config(_free_port()))
        self._ensure_registered()

    def _ensure_registered(self) -> None:
        port = self._port()
        if _loopback_listening(port):
            if not self._matches_certificate(port):
                port = _free_port()
                atomic_replace(self._config, self._render_config(port))
                self._start(port)
        else:
            self._start(port)
        self._register(port)

    def _matches_certificate(self, port: int) -> bool:
        context = ssl.create_default_context(cafile=str(self._pki / "ca.crt"))
        context.load_cert_chain(str(self._pki / "client/tls.crt"), str(self._pki / "client/tls.key"))
        context.set_alpn_protocols(["h2"])
        try:
            with socket.create_connection(("127.0.0.1", port), timeout=1) as connection:
                with context.wrap_socket(connection, server_hostname="127.0.0.1"):
                    return True
        except OSError:
            return False

    def _register(self, port: int) -> None:
        endpoint = f"https://127.0.0.1:{port}"
        entry = self.registration / "gateways" / MANAGED_GATEWAY
        try:
            metadata = json.loads((entry / "metadata.json").read_text(encoding="utf-8"))
        except (OSError, ValueError):
            metadata = {}
        if (
            isinstance(metadata, dict)
            and metadata.get("gateway_endpoint") == endpoint
            and metadata.get("auth_mode") == "mtls"
            and all((entry / "mtls" / name).is_file() for name in ("ca.crt", "tls.crt", "tls.key"))
        ):
            return
        if not self._valid_bins(self.bin):
            raise SandboxInitError(
                "The managed OpenShell executables are missing or changed. Reinstall with raven onboard."
            )
        if (entry / "metadata.json").is_file():
            _run(
                [str(self.bin / "openshell.exe"), "gateway", "remove", MANAGED_GATEWAY],
                action="replace Raven's previous OpenShell registration",
                env=self._environment(),
            )
        _run(
            [str(self.bin / "openshell.exe"), "gateway", "add", endpoint, "--local", "--name", MANAGED_GATEWAY],
            action="register the local OpenShell gateway",
            env=self._environment(),
        )

    def _render_config(self, port: int) -> str:
        def quote(path: Path) -> str:
            return json.dumps(path.as_posix(), ensure_ascii=False)

        return f"""[openshell]
version = 2

[openshell.gateway]
name = "{MANAGED_GATEWAY}"
bind_address = "127.0.0.1:{port}"
compute_driver = "mxc"
guest_tls_ca = {quote(self._pki / "ca.crt")}

[openshell.gateway.tls]
cert_path = {quote(self._pki / "server/tls.crt")}
key_path = {quote(self._pki / "server/tls.key")}
client_ca_path = {quote(self._pki / "ca.crt")}

[openshell.gateway.mtls_auth]
enabled = true

[openshell.gateway.gateway_jwt]
signing_key_path = {quote(self._pki / "jwt/signing.pem")}
public_key_path = {quote(self._pki / "jwt/public.pem")}
kid_path = {quote(self._pki / "jwt/kid")}
gateway_id = "{MANAGED_GATEWAY}"

[openshell.drivers.mxc]
allow_driver_config = true
backend = "process_container"
wxc_exec_path = {quote(self.bin / "wxc-exec.exe")}
state_dir = {quote(self.gateway / "mxc-state")}
pc_allow_local_network = true
"""

    def _port(self) -> int:
        try:
            config = tomllib.loads(self._config.read_text(encoding="utf-8"))
            address = config["openshell"]["gateway"]["bind_address"]
            host, port = address.split(":")
            if host != "127.0.0.1" or not 0 < int(port) <= 65535:
                raise ValueError("invalid loopback endpoint")
            return int(port)
        except (OSError, ValueError, KeyError, TypeError, AttributeError) as exc:
            raise SandboxInitError(
                "The managed OpenShell gateway is not configured. Run raven onboard to set it up."
            ) from exc

    def ensure_running(self) -> None:
        """Start the previously installed gateway on the first use after login."""
        try:
            with file_lock(self._lock):
                self._ensure_registered()
        except OSError as exc:
            raise SandboxInitError(f"Could not start the managed OpenShell gateway under {self.root}.") from exc

    def _start(self, port: int) -> None:
        if not self._valid_bins(self.bin):
            raise SandboxInitError(
                "The managed OpenShell executables are missing or changed. Reinstall with raven onboard."
            )
        log = self.gateway / "gateway.log"
        with log.open("ab") as output:
            process = subprocess.Popen(
                [str(self.bin / "openshell-gateway.exe"), "--config", str(self._config), "--port", str(port)],
                stdin=subprocess.DEVNULL,
                stdout=output,
                stderr=subprocess.STDOUT,
                cwd=self.gateway,
                env=self._environment(),
                creationflags=getattr(subprocess, "DETACHED_PROCESS", 0)
                | getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0),
            )
        try:
            deadline = time.monotonic() + 30
            while process.poll() is None and time.monotonic() < deadline:
                if _loopback_listening(port) and self._matches_certificate(port):
                    return
                time.sleep(0.2)
            raise SandboxInitError(f"The local OpenShell gateway did not start. See {log}.")
        except BaseException:
            if process.poll() is None:
                with suppress(OSError, subprocess.TimeoutExpired):
                    process.terminate()
                    process.wait(timeout=5)
            raise
