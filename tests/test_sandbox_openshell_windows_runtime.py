"""Test Windows MXC installation and startup without running Windows programs."""

import base64
import contextlib
import ctypes
import hashlib
import io
import json
import shutil
import socket
import subprocess
import tarfile
import tomllib
import zipfile
from ctypes import wintypes
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock, Mock

import pytest

from raven.sandbox import SandboxInitError
from raven.sandbox import openshell_windows_runtime as windows


def _download_response(chunks=(), next_url=None):
    response = Mock()
    response.next_request = SimpleNamespace(url=next_url) if next_url else None
    response.iter_bytes.return_value = chunks
    return response


def _download_client(response):
    client = MagicMock()
    client.__enter__.return_value = client
    client.__exit__.return_value = False
    client.stream.return_value = contextlib.nullcontext(response)
    return client


@pytest.fixture
def runtime(tmp_path):
    return windows.WindowsOpenShellRuntime(tmp_path / "Raven OpenShell", "x64")


@pytest.fixture
def release(tmp_path, monkeypatch):
    executables = {name: name.encode("ascii") for name in windows._NVIDIA_BINARIES}
    archive = tmp_path / "vendor.zip"
    with zipfile.ZipFile(archive, "w") as source:
        for name, data in executables.items():
            source.writestr(f"release/bin/{name}", data)
        source.writestr("../../unwanted.txt", "unwanted")

    mxc, mxc_binary = tmp_path / "mxc.tgz", b"mxc-executable"
    with tarfile.open(mxc, "w:gz") as target:
        item = tarfile.TarInfo("package/bin/x64/wxc-exec.exe")
        item.size = len(mxc_binary)
        target.addfile(item, io.BytesIO(mxc_binary))
    busybox = tmp_path / "busybox.exe"
    busybox.write_bytes(b"busybox-executable")

    build = windows._WindowsBuild(
        hashlib.sha256(archive.read_bytes()).hexdigest(),
        tuple(hashlib.sha256(data).hexdigest() for data in executables.values()),
        hashlib.sha256(mxc_binary).hexdigest(),
        "u",
        hashlib.sha256(busybox.read_bytes()).hexdigest(),
    )
    monkeypatch.setitem(windows._BUILDS, "x64", build)
    monkeypatch.setattr(windows, "_MXC_SHA512", base64.b64encode(hashlib.sha512(mxc.read_bytes()).digest()).decode())
    downloads = Mock(
        side_effect=lambda url, target: shutil.copyfile(
            {".zip": archive, ".tgz": mxc, ".exe": busybox}[target.suffix], target
        )
    )
    publishers = Mock()
    monkeypatch.setattr(windows, "_download", downloads)
    monkeypatch.setattr(windows, "_verify_publishers", publishers)
    return SimpleNamespace(archive=archive, mxc=mxc, downloads=downloads, publishers=publishers)


def test_installer_validates_and_installs_only_the_pinned_programs(runtime, release):
    runtime.root.mkdir()
    runtime._install_bins()
    assert runtime._valid_bins(runtime.bin)
    assert {path.name for path in runtime.bin.iterdir()} == {*windows._NVIDIA_BINARIES, "wxc-exec.exe", "busybox.exe"}
    assert not (runtime.root / "unwanted.txt").exists()
    release.publishers.assert_called_once()


def test_corrupt_download_never_reaches_signature_check_or_install(runtime, release):
    runtime.root.mkdir()
    release.archive.write_bytes(b"unverified download")
    with pytest.raises(SandboxInitError, match="SHA-256"):
        runtime._install_bins()
    assert not runtime.bin.exists()
    release.publishers.assert_not_called()


def test_runtime_chooses_the_native_arm64_binaries_on_emulated_python(tmp_path, monkeypatch):
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path))
    monkeypatch.delenv("PROCESSOR_ARCHITEW6432", raising=False)
    monkeypatch.setattr(windows.platform, "machine", lambda: "AMD64")
    monkeypatch.setattr(windows, "_native_machine", lambda: 0xAA64)
    assert windows.WindowsOpenShellRuntime.for_user().arch == "arm64"


@pytest.mark.parametrize("verified", [True, False])
def test_sdk_install_uses_verified_wheels_outside_the_checkout(tmp_path, monkeypatch, verified):
    monkeypatch.setitem(windows.sys.modules, "openshell", None)
    uv = tmp_path / "uv.exe"
    uv.touch()
    monkeypatch.setattr(windows.os, "get_exec_path", lambda: [".", str(tmp_path)])
    monkeypatch.setattr(windows.sysconfig, "get_platform", lambda: "win-amd64")
    monkeypatch.setattr(windows.sysconfig, "get_config_var", lambda _: None)
    monkeypatch.setenv("UV_INDEX", "https://example.invalid/")
    wheel = b"pinned wheel"
    digest = hashlib.sha256(wheel).hexdigest()
    monkeypatch.setattr(windows, "_SDK_WHEELS", (("openshell.whl", digest), ("cloudpickle.whl", digest)))
    monkeypatch.setattr(windows, "_GRPCIO_WHEELS", {windows.sys.version_info[:2]: ("grpcio.whl", digest)})
    download = Mock(side_effect=lambda url, path: path.write_bytes(wheel if verified else b"unverified"))
    monkeypatch.setattr(windows, "_download", download)
    run = Mock()
    monkeypatch.setattr(windows, "_run", run)
    if not verified:
        with pytest.raises(SandboxInitError, match="SHA-256"):
            windows._ensure_sdk()
        run.assert_not_called()
        return
    windows._ensure_sdk()
    argv = run.call_args.args[0]
    assert argv[:11] == [
        str(uv),
        "pip",
        "install",
        "--python",
        windows.sys.executable,
        "--no-config",
        "--offline",
        "--no-index",
        "--no-deps",
        "--only-binary",
        ":all:",
    ]
    cwd = run.call_args.kwargs["cwd"]
    assert argv[11:] == [str(cwd / name) for name in ("openshell.whl", "cloudpickle.whl", "grpcio.whl")]
    assert "UV_INDEX" not in run.call_args.kwargs["env"]
    assert [call.args[0] for call in download.call_args_list] == [
        windows._WHEEL_ORIGIN + name for name in ("openshell.whl", "cloudpickle.whl", "grpcio.whl")
    ]


def test_sdk_bootstrap_artifacts_match_the_project_lock():
    lock = tomllib.loads((Path(__file__).resolve().parents[1] / "uv.lock").read_text(encoding="utf-8"))
    artifacts = {
        (wheel["url"], wheel["hash"])
        for package in lock["package"]
        if package["name"] in {"openshell", "grpcio", "cloudpickle"}
        for wheel in package["wheels"]
    }
    for path, digest in (*windows._SDK_WHEELS, *windows._GRPCIO_WHEELS.values()):
        assert (windows._WHEEL_ORIGIN + path, f"sha256:{digest}") in artifacts


def test_setup_reuses_verified_binaries_and_keeps_certificate_stores_separate(runtime, release, monkeypatch):
    monkeypatch.setattr(windows.sys, "getwindowsversion", lambda: SimpleNamespace(build=26100), raising=False)
    monkeypatch.setattr(windows, "_check_mxc", Mock())
    monkeypatch.setattr(windows, "_ensure_sdk", Mock())
    monkeypatch.setattr(windows, "_free_port", lambda: 17870)
    monkeypatch.setattr(windows, "_loopback_listening", lambda port: False)
    monkeypatch.setattr(runtime, "_start", Mock())
    monkeypatch.setenv("XDG_CONFIG_HOME", "external-client")

    def run(args, *, action, env):
        if "generate-certs" in args:
            bundle = Path(args[args.index("--output-dir") + 1])
            for name in windows._PKI_FILES:
                file = bundle / name
                file.parent.mkdir(parents=True, exist_ok=True)
                file.write_bytes(b"test-only certificate fixture")
            assert env["XDG_CONFIG_HOME"] != str(runtime.registration.parent)
        else:
            assert args[1:3] == ["gateway", "add"]
            assert env["XDG_CONFIG_HOME"] == str(runtime.registration.parent)
            entry = runtime.registration / "gateways" / windows.MANAGED_GATEWAY
            (entry / "mtls").mkdir(parents=True)
            for name in ("ca.crt", "tls.crt", "tls.key"):
                (entry / "mtls" / name).touch()
            (entry / "metadata.json").write_text(
                json.dumps({"gateway_endpoint": args[3], "auth_mode": "mtls"}), encoding="utf-8"
            )
        return ""

    run_checked = Mock(side_effect=run)
    monkeypatch.setattr(windows, "_run", run_checked)
    runtime.install(Mock())
    runtime.install(Mock())
    assert release.downloads.call_count == 3
    assert run_checked.call_count == 2
    config = tomllib.loads(runtime._config.read_text(encoding="utf-8"))["openshell"]
    assert config["gateway"]["bind_address"] == "127.0.0.1:17870"
    assert config["gateway"]["mtls_auth"]["enabled"] is True
    assert config["drivers"]["mxc"]["wxc_exec_path"] == (runtime.bin / "wxc-exec.exe").as_posix()
    assert windows.os.environ["XDG_CONFIG_HOME"] == "external-client"


def test_generated_gateway_config_matches_the_pinned_mxc_schema(runtime):
    """The pinned 0.1.9 MxcComputeConfig denies unknown fields."""
    config = tomllib.loads(runtime._render_config(17870))
    assert set(config["openshell"]["drivers"]["mxc"]) == {
        "allow_driver_config",
        "backend",
        "wxc_exec_path",
    }


def test_startup_recovers_when_an_unrelated_service_takes_the_port(runtime, monkeypatch):
    runtime.gateway.mkdir(parents=True)
    runtime._config.write_text(runtime._render_config(17870), encoding="utf-8")
    monkeypatch.setattr(windows, "_loopback_listening", lambda port: port == 17870)
    monkeypatch.setattr(runtime, "_matches_certificate", lambda port: False)
    monkeypatch.setattr(windows, "_free_port", lambda: 17871)
    start = Mock()
    register = Mock()
    monkeypatch.setattr(runtime, "_start", start)
    monkeypatch.setattr(runtime, "_register", register)
    runtime.ensure_running()
    assert runtime._port() == 17871
    start.assert_called_once_with(17871)
    register.assert_called_once_with(17871)


def test_startup_preserves_its_failure_when_process_cleanup_times_out(runtime, monkeypatch):
    runtime.gateway.mkdir(parents=True)
    monkeypatch.setattr(runtime, "_valid_bins", lambda _: True)
    process = Mock()
    process.poll.return_value = None
    process.wait.side_effect = subprocess.TimeoutExpired("openshell-gateway.exe", 5)
    monkeypatch.setattr(windows.subprocess, "Popen", Mock(return_value=process))
    ticks = iter([0, 31])
    monkeypatch.setattr(windows.time, "monotonic", lambda: next(ticks))
    with pytest.raises(SandboxInitError, match="did not start"):
        runtime._start(17870)
    process.terminate.assert_called_once_with()


def test_download_streams_from_an_approved_host_to_disk(tmp_path, monkeypatch):
    response = _download_response([b"first", b"second"])
    client = _download_client(response)
    monkeypatch.setattr(windows.httpx, "Client", Mock(return_value=client))
    target = tmp_path / "download"

    windows._download("https://github.com/release", target)

    assert target.read_bytes() == b"firstsecond"
    response.raise_for_status.assert_called_once_with()


@pytest.mark.parametrize(
    ("response", "message"),
    [
        (_download_response(next_url="https://not-approved.example/file"), "redirected outside"),
        (_download_response(next_url="https://github.com/again"), "Too many redirects"),
    ],
)
def test_download_rejects_an_unapproved_redirect_or_a_redirect_loop(tmp_path, monkeypatch, response, message):
    client = _download_client(response)
    monkeypatch.setattr(windows.httpx, "Client", Mock(return_value=client))

    with pytest.raises(SandboxInitError, match=message):
        windows._download("https://github.com/release", tmp_path / "download")


def test_download_bounds_the_response_size(tmp_path, monkeypatch):
    response = _download_response([b"too large"])
    monkeypatch.setattr(windows.httpx, "Client", Mock(return_value=_download_client(response)))
    monkeypatch.setattr(windows, "_MAX_DOWNLOAD", 1)

    with pytest.raises(SandboxInitError, match="expected size limit"):
        windows._download("https://github.com/release", tmp_path / "download")


def test_download_wraps_http_errors(tmp_path, monkeypatch):
    client = MagicMock()
    client.__enter__.return_value = client
    client.__exit__.return_value = False
    client.stream.side_effect = windows.httpx.HTTPError("offline")
    monkeypatch.setattr(windows.httpx, "Client", Mock(return_value=client))

    with pytest.raises(SandboxInitError, match="Check the network and retry"):
        windows._download("https://github.com/release", tmp_path / "download")


def test_release_unpackers_require_the_expected_payload(tmp_path):
    archive = tmp_path / "release.zip"
    with zipfile.ZipFile(archive, "w") as source:
        source.writestr("release/bin/other.exe", b"other")
    with pytest.raises(SandboxInitError, match="exactly one openshell.exe"):
        windows._unpack_nvidia(archive, tmp_path)

    mxc = tmp_path / "mxc.tgz"
    with tarfile.open(mxc, "w:gz") as source:
        directory = tarfile.TarInfo("package/bin/x64/wxc-exec.exe")
        directory.type = tarfile.DIRTYPE
        source.addfile(directory)
    with pytest.raises(SandboxInitError, match="missing its executable"):
        windows._unpack_mxc(mxc, tmp_path / "wxc-exec.exe", "x64")


def test_run_returns_stdout_and_reports_failures(monkeypatch):
    monkeypatch.setattr(windows.subprocess, "run", Mock(return_value=SimpleNamespace(returncode=0, stdout="ok")))
    assert windows._run(["tool"], action="run tool") == "ok"

    monkeypatch.setattr(windows.subprocess, "run", Mock(return_value=SimpleNamespace(returncode=7, stdout="")))
    with pytest.raises(SandboxInitError, match=r"run tool \(exit 7\)"):
        windows._run(["tool"], action="run tool")

    monkeypatch.setattr(windows.subprocess, "run", Mock(side_effect=OSError("missing")))
    with pytest.raises(SandboxInitError, match="Could not run tool"):
        windows._run(["tool"], action="run tool")


def test_publisher_check_uses_authenticode_for_all_vendor_binaries(tmp_path, monkeypatch):
    monkeypatch.setattr(windows, "_system_root", lambda: tmp_path / "Windows")
    run = Mock(return_value="")
    monkeypatch.setattr(windows, "_run", run)

    windows._verify_publishers(tmp_path)

    argv = run.call_args.args[0]
    env = run.call_args.kwargs["env"]
    assert argv[-2] == "-EncodedCommand"
    assert len(json.loads(env["RAVEN_MXC_PUBLISHERS"])) == len(windows._NVIDIA_BINARIES) + 1


@pytest.mark.parametrize(
    ("output", "ready"),
    [
        (
            json.dumps(
                {
                    "tier": "base-container",
                    "needsDaclAugmentation": False,
                    "probes": {
                        "baseContainerSupportsDenyPaths": True,
                        "baseContainerSupportsIngressHostLoopbackAllow": True,
                    },
                }
            ),
            True,
        ),
        (
            json.dumps(
                {
                    "tier": "base-container",
                    "needsDaclAugmentation": False,
                    "probes": {
                        "baseContainerSupportsDenyPaths": False,
                        "baseContainerSupportsIngressHostLoopbackAllow": True,
                    },
                }
            ),
            False,
        ),
    ],
)
def test_mxc_probe_requires_every_advertised_capability(monkeypatch, output, ready):
    monkeypatch.setattr(windows, "_run", Mock(return_value=output))
    if ready:
        windows._check_mxc(Path("wxc-exec.exe"))
    else:
        with pytest.raises(SandboxInitError, match="cannot run the MXC sandbox"):
            windows._check_mxc(Path("wxc-exec.exe"))


def test_mxc_probe_rejects_invalid_json(monkeypatch):
    monkeypatch.setattr(windows, "_run", Mock(return_value="not json"))
    with pytest.raises(SandboxInitError, match="invalid capability report"):
        windows._check_mxc(Path("wxc-exec.exe"))


def test_sdk_check_is_a_noop_when_the_sdk_imports(monkeypatch):
    monkeypatch.setitem(windows.sys.modules, "openshell", SimpleNamespace(SandboxClient=object()))
    windows._ensure_sdk()


def test_sdk_bootstrap_requires_uv(monkeypatch):
    monkeypatch.setitem(windows.sys.modules, "openshell", None)
    monkeypatch.setattr(windows.os, "get_exec_path", lambda: [])
    with pytest.raises(SandboxInitError, match="requires uv on PATH"):
        windows._ensure_sdk()


def test_sdk_bootstrap_rejects_an_unsupported_interpreter(monkeypatch):
    monkeypatch.setitem(windows.sys.modules, "openshell", None)
    uv = Path(windows.sys.executable).with_name("uv.exe")
    monkeypatch.setattr(windows.os, "get_exec_path", lambda: [str(uv.parent)])
    monkeypatch.setattr(Path, "is_file", lambda _: True)
    monkeypatch.setattr(windows.sysconfig, "get_platform", lambda: "win-arm64")
    monkeypatch.setitem(windows._GRPCIO_WHEELS, windows.sys.version_info[:2], ("wheel", "digest"))
    with pytest.raises(SandboxInitError, match="standard x64 CPython"):
        windows._ensure_sdk()


def test_windows_environment_keeps_only_allowlisted_user_paths(tmp_path, monkeypatch):
    monkeypatch.setenv("SystemRoot", str(tmp_path / "Windows"))
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path / "Local"))
    monkeypatch.setenv("SECRET_TOKEN", "must not cross")
    env = windows._windows_environment()
    assert env["SystemRoot"] == str(tmp_path / "Windows")
    assert env["LOCALAPPDATA"] == str(tmp_path / "Local")
    assert "SECRET_TOKEN" not in env


@pytest.mark.parametrize("listening", [True, False])
def test_loopback_probe_distinguishes_open_and_closed_ports(monkeypatch, listening):
    if listening:
        with socket.socket() as listener:
            listener.bind(("127.0.0.1", 0))
            listener.listen()
            assert windows._loopback_listening(listener.getsockname()[1])
    else:
        monkeypatch.setattr(windows.socket, "create_connection", Mock(side_effect=OSError("closed")))
        assert not windows._loopback_listening(9)


def test_free_port_returns_a_usable_tcp_port():
    port = windows._free_port()
    with socket.socket() as listener:
        listener.bind(("127.0.0.1", port))


def test_native_machine_reads_the_windows_process_architecture(monkeypatch):
    kernel = Mock()
    query = Mock()

    def answer(_process, _machine, native):
        ctypes.cast(native, ctypes.POINTER(wintypes.USHORT))[0] = 0xAA64
        return True

    query.side_effect = answer
    kernel.IsWow64Process2 = query
    monkeypatch.setattr(windows.os, "name", "nt")
    monkeypatch.setattr(ctypes, "WinDLL", Mock(return_value=kernel), raising=False)

    assert windows._native_machine() == 0xAA64


def test_user_runtime_uses_the_native_architecture_and_local_app_data(tmp_path, monkeypatch):
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path))
    monkeypatch.setattr(windows, "_native_machine", lambda: None)
    monkeypatch.delenv("PROCESSOR_ARCHITEW6432", raising=False)
    monkeypatch.setattr(windows.platform, "machine", lambda: "aarch64")
    selected = windows.WindowsOpenShellRuntime.for_user()
    assert selected.arch == "arm64"
    assert selected.root == (tmp_path / "Raven" / "OpenShell").resolve()


def test_user_runtime_rejects_unknown_platforms_or_missing_local_app_data(monkeypatch):
    monkeypatch.setattr(windows, "_native_machine", lambda: 0x1234)
    with pytest.raises(SandboxInitError, match="x64 or ARM64"):
        windows.WindowsOpenShellRuntime.for_user()


def test_install_rejects_an_old_windows_build(runtime, monkeypatch):
    monkeypatch.setattr(windows.sys, "getwindowsversion", lambda: SimpleNamespace(build=22631), raising=False)
    with pytest.raises(SandboxInitError, match="Windows 11 24H2"):
        runtime.install(Mock())


def test_install_wraps_filesystem_failures(runtime, monkeypatch):
    monkeypatch.setattr(windows.sys, "getwindowsversion", lambda: SimpleNamespace(build=26100), raising=False)
    monkeypatch.setattr(runtime, "_valid_bins", Mock(side_effect=OSError("denied")))
    with pytest.raises(SandboxInitError, match="Could not set up the OpenShell runtime"):
        runtime.install(Mock())


def test_installer_rejects_changed_mxc_or_payload_hashes(runtime, release, monkeypatch):
    runtime.root.mkdir()
    monkeypatch.setattr(windows, "_MXC_SHA512", "not-the-pinned-digest")
    with pytest.raises(SandboxInitError, match="Microsoft MXC SDK archive failed"):
        runtime._install_bins()

    monkeypatch.setattr(
        windows,
        "_MXC_SHA512",
        base64.b64encode(hashlib.sha512(release.mxc.read_bytes()).digest()).decode(),
    )
    monkeypatch.setattr(runtime, "_valid_bins", Mock(return_value=False))
    with pytest.raises(SandboxInitError, match="executable failed its SHA-256"):
        runtime._install_bins()


def test_gateway_setup_rejects_an_incomplete_certificate_bundle(runtime, monkeypatch):
    runtime.root.mkdir()
    monkeypatch.setattr(windows, "_run", Mock(return_value=""))
    with pytest.raises(SandboxInitError, match="complete certificate bundle"):
        runtime._prepare_gateway()


def test_gateway_port_parser_rejects_an_unsafe_endpoint(runtime):
    runtime.gateway.mkdir(parents=True)
    runtime._config.write_text(
        '[openshell.gateway]\nbind_address = "0.0.0.0:17670"\n',
        encoding="utf-8",
    )
    with pytest.raises(SandboxInitError, match="not configured"):
        runtime._port()


def test_certificate_probe_returns_false_when_the_port_closes(runtime, monkeypatch):
    context = Mock()
    monkeypatch.setattr(windows.ssl, "create_default_context", lambda **_kwargs: context)
    monkeypatch.setattr(windows.socket, "create_connection", Mock(side_effect=OSError("closed")))
    assert not runtime._matches_certificate(17670)
    context.set_alpn_protocols.assert_called_once_with(["h2"])


def test_registration_replaces_a_stale_entry_with_the_command_line(runtime, monkeypatch):
    entry = runtime.registration / "gateways" / windows.MANAGED_GATEWAY
    entry.mkdir(parents=True)
    (entry / "metadata.json").write_text("{}", encoding="utf-8")
    monkeypatch.setattr(runtime, "_valid_bins", lambda _path: True)
    run = Mock(return_value="")
    monkeypatch.setattr(windows, "_run", run)

    runtime._register(17870)

    assert [call.args[0][1:3] for call in run.call_args_list] == [
        ["gateway", "remove"],
        ["gateway", "add"],
    ]


def test_registration_refuses_missing_managed_binaries(runtime, monkeypatch):
    entry = runtime.registration / "gateways" / windows.MANAGED_GATEWAY
    entry.mkdir(parents=True)
    (entry / "metadata.json").write_text("{}", encoding="utf-8")
    monkeypatch.setattr(runtime, "_valid_bins", lambda _path: False)
    with pytest.raises(SandboxInitError, match="missing or changed"):
        runtime._register(17870)


def test_ensure_running_wraps_filesystem_failures(runtime, monkeypatch):
    monkeypatch.setattr(runtime, "_ensure_registered", Mock(side_effect=OSError("denied")))
    with pytest.raises(SandboxInitError, match="Could not start the managed OpenShell gateway"):
        runtime.ensure_running()


def test_start_refuses_missing_managed_binaries(runtime, monkeypatch):
    monkeypatch.setattr(runtime, "_valid_bins", lambda _path: False)
    with pytest.raises(SandboxInitError, match="missing or changed"):
        runtime._start(17870)


def test_start_returns_after_the_gateway_answers_with_its_certificate(runtime, monkeypatch):
    runtime.gateway.mkdir(parents=True)
    monkeypatch.setattr(runtime, "_valid_bins", lambda _path: True)
    monkeypatch.setattr(windows.subprocess, "Popen", Mock(return_value=SimpleNamespace(poll=lambda: None)))
    monkeypatch.setattr(windows, "_loopback_listening", lambda _port: True)
    monkeypatch.setattr(runtime, "_matches_certificate", lambda _port: True)
    monkeypatch.setattr(windows.time, "monotonic", Mock(side_effect=[0, 1]))
    runtime._start(17870)
