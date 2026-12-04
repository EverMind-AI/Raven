"""Test Windows MXC installation and startup without running Windows programs."""

import base64
import hashlib
import io
import json
import shutil
import subprocess
import tarfile
import tomllib
import zipfile
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from raven.sandbox import SandboxInitError
from raven.sandbox import openshell_windows_runtime as windows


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
    return SimpleNamespace(archive=archive, downloads=downloads, publishers=publishers)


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
