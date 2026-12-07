"""Exercise the Windows OpenShell launch, path grants, and gateway authentication."""

import json
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, Mock

import pytest

from raven.sandbox import ExecResult, SandboxConfig, SandboxInitError, build_executor
from raven.sandbox import openshell_windows as windows
from raven.sandbox.openshell_executor import build_sandbox_spec, drain_pending_deletes


@pytest.fixture
def windows_paths(tmp_path, monkeypatch):
    config = (tmp_path / "config").resolve()
    workspace = (tmp_path / "workspace with spaces").resolve()
    readonly = (tmp_path / "read-only").resolve()
    busybox = (tmp_path / "busybox.exe").resolve()
    workspace.mkdir()
    readonly.mkdir()
    busybox.touch()
    monkeypatch.setenv("XDG_CONFIG_HOME", str(config))
    monkeypatch.setenv("OPENSHELL_BUSYBOX", str(busybox))
    return SimpleNamespace(config=config, workspace=workspace, readonly=readonly, busybox=busybox)


def test_windows_factory_rejects_openshell_before_opening_a_gateway(windows_paths, monkeypatch):
    monkeypatch.setattr("raven.sandbox.sys.platform", "win32")

    with pytest.raises(SandboxInitError, match="Windows supervisor.*command execution"):
        build_executor(SandboxConfig(backend="openshell"), windows_paths.workspace)


async def test_windows_executor_starts_and_executes_on_mxc(windows_paths, monkeypatch):
    pytest.importorskip("openshell")
    paths = windows_paths
    executor = windows.WindowsOpenShellExecutor(
        image="mxc:process-container",
        workspace=paths.workspace,
        extra_volumes=[[str(paths.readonly), "/input", "ro"]],
    )
    assert isinstance(executor, windows.WindowsOpenShellExecutor)
    assert executor.is_sandboxed
    assert executor.supports_process_spawning

    plane = Mock()
    plane.list_labeled.return_value = []
    plane.ocsf_lines.return_value = []
    plane.exec.side_effect = [iter([("stdout", b"ok\r\n"), ("exit", 0)]), iter([("stdout", b"child"), ("exit", 0)])]
    monkeypatch.setattr(executor, "_connect", lambda: plane)

    async with executor:
        result = await executor.exec("echo child", cwd=str(paths.readonly), timeout=10)
        assert result.stdout == "child"
        assert result.exit_code == 0
        launch = plane.create.call_args.kwargs
        assert launch["image"] == "mxc:process-container"
        driver_config = launch["driver_config"]["mxc"]
        assert set(driver_config) == {"command", "cwd"}
        assert driver_config == {
            "command": [str(paths.busybox), "sleep", "2147483647"],
            "cwd": str(paths.workspace),
        }
        assert launch["resources"] == {}
        assert launch["policy"]["filesystem"] == {
            "include_workdir": False,
            "read_only": [str(paths.busybox), str(paths.readonly)],
            "read_write": [str(paths.workspace)],
        }
        assert "landlock" not in launch["policy"]
        assert plane.exec.call_args.args[1] == [str(paths.busybox), "sh", "-c", "echo child"]
        assert plane.exec.call_args.kwargs["workdir"] == str(paths.readonly)
        assert plane.exec.call_args.kwargs["env"] == {}
    await drain_pending_deletes()
    plane.delete.assert_called_once_with(launch["name"])


def test_windows_executor_refuses_a_workspace_containing_the_gateway_registration(windows_paths):
    executor = windows.WindowsOpenShellExecutor(image="unused", workspace=windows_paths.config.parent)
    with pytest.raises(SandboxInitError, match="contains the OpenShell gateway registration"):
        executor._launch({})


def test_managed_executor_reopens_its_gateway_without_shell_environment(windows_paths, monkeypatch):
    runtime = windows.WindowsOpenShellRuntime(windows_paths.config / "managed", "x64")
    monkeypatch.delenv("OPENSHELL_BUSYBOX")
    monkeypatch.delenv("XDG_CONFIG_HOME")
    monkeypatch.setattr(runtime, "ensure_running", Mock())
    monkeypatch.setattr(windows.WindowsOpenShellRuntime, "for_user", lambda: runtime)
    connect = Mock()
    monkeypatch.setattr(windows, "_connect_gateway", connect)
    executor = windows.WindowsOpenShellExecutor(
        image="unused", workspace=windows_paths.workspace, gateway=windows.MANAGED_GATEWAY
    )
    executor._connect()
    runtime.ensure_running.assert_called_once()
    connect.assert_called_once_with(windows.MANAGED_GATEWAY, runtime.registration, timeout=30.0)
    launch = executor._launch({})
    assert set(launch.driver_config["mxc"]) == {"command", "cwd"}
    assert launch.driver_config["mxc"]["command"][0] == str(runtime.busybox)


def test_windows_network_rules_match_native_executables(windows_paths):
    executor = windows.WindowsOpenShellExecutor(image="unused", workspace=windows_paths.workspace)
    rules = {
        "all": {"name": "all", "binaries": [{"path": "/**"}]},
        "exact": {"name": "exact", "binaries": [{"path": r"C:\Windows\System32\curl.exe"}]},
    }
    converted = executor._launch(rules).policy["network_policies"]
    assert converted["all"]["binaries"] == [{"path": "**"}]
    assert converted["exact"] == rules["exact"]
    assert rules["all"]["binaries"] == [{"path": "/**"}]


def test_windows_sdk_launch_uses_a_detached_workload(windows_paths):
    pytest.importorskip("openshell")
    executor = windows.WindowsOpenShellExecutor(image="unused", workspace=windows_paths.workspace)
    launch = executor._launch({})
    assert launch.policy["ui"] == {
        "allow_graphical_ui": True,
        "clipboard": "none",
        "allow_input_injection": False,
    }
    spec = build_sandbox_spec(
        image=launch.image, policy=launch.policy, driver_config=launch.driver_config, resources=launch.resources
    )
    assert list(spec.command) == launch.driver_config["mxc"]["command"]
    assert not spec.tty
    # SandboxPolicy.ui is field 7: UiPolicy{allow_graphical_ui: true, clipboard: NONE}.
    assert spec.policy.SerializeToString().endswith(b"\x3a\x04\x08\x01\x10\x01")


@pytest.fixture
def registration(tmp_path, monkeypatch):
    openshell = pytest.importorskip("openshell")
    root = tmp_path / "openshell"
    directory = root / "gateways" / "raven-mxc"
    directory.mkdir(parents=True)
    (root / "active_gateway").write_text("raven-mxc\n", encoding="utf-8")
    monkeypatch.delenv("OPENSHELL_GATEWAY", raising=False)
    metadata = directory / "metadata.json"
    metadata.write_text(
        json.dumps({"gateway_endpoint": "https://127.0.0.1:17670", "auth_mode": "mtls"}), encoding="utf-8"
    )
    client = MagicMock()
    client._stub.GetGatewayInfo.return_value = SimpleNamespace(compute_drivers=[SimpleNamespace(name="mxc")])
    constructor = Mock(return_value=client)
    monkeypatch.setattr(openshell, "SandboxClient", constructor)
    return SimpleNamespace(root=root, directory=directory, metadata=metadata, client=client, constructor=constructor)


def test_windows_gateway_uses_registered_client_certificates(registration):
    assert windows._connect_gateway(None, registration.root, 5.0) is registration.client
    args, kwargs = registration.constructor.call_args
    assert args == ("127.0.0.1:17670",)
    assert kwargs["tls"].key_path == registration.directory / "mtls" / "tls.key"
    assert kwargs["tls"].cert_path == registration.directory / "mtls" / "tls.crt"


@pytest.mark.parametrize(
    ("endpoint", "auth_mode"),
    [
        ("http://127.0.0.1:17670", "mtls"),
        ("https://gateway.example.com:17670", "mtls"),
        ("https://127.0.0.1:17670", "oidc"),
    ],
)
def test_windows_gateway_rejects_nonlocal_or_unauthenticated_registration(registration, endpoint, auth_mode):
    registration.metadata.write_text(
        json.dumps({"gateway_endpoint": endpoint, "auth_mode": auth_mode}), encoding="utf-8"
    )
    with pytest.raises(SandboxInitError, match="loopback HTTPS"):
        windows._connect_gateway(None, registration.root, 5.0)
    registration.constructor.assert_not_called()


def test_windows_gateway_rejects_the_docker_driver(registration):
    registration.client._stub.GetGatewayInfo.return_value.compute_drivers[0].name = "docker"
    with pytest.raises(SandboxInitError, match="compute_driver"):
        windows._connect_gateway(None, registration.root, 5.0)
    registration.client.close.assert_called_once()


def test_registration_root_falls_back_to_the_user_config_directory(tmp_path, monkeypatch):
    monkeypatch.delenv("XDG_CONFIG_HOME", raising=False)
    monkeypatch.delenv("APPDATA", raising=False)
    monkeypatch.setenv("HOME", str(tmp_path))
    assert windows._registration_root() == (tmp_path / ".config" / "openshell").resolve()


def test_busybox_must_be_an_absolute_existing_file(monkeypatch):
    monkeypatch.setenv("OPENSHELL_BUSYBOX", "relative/busybox.exe")
    with pytest.raises(SandboxInitError, match="absolute path"):
        windows._busybox()


@pytest.mark.parametrize("name", ["", "../outside", r"C:\outside"])
def test_gateway_registration_rejects_an_unsafe_name(tmp_path, name):
    root = (tmp_path / "openshell").resolve()
    with pytest.raises(SandboxInitError, match="gateway registration"):
        windows._connect_gateway(name, root, 5.0)


def test_gateway_registration_rejects_a_directory_symlink_outside_the_root(tmp_path):
    root = (tmp_path / "openshell").resolve()
    outside = (tmp_path / "outside").resolve()
    outside.mkdir()
    gateways = root / "gateways"
    gateways.mkdir(parents=True)
    try:
        (gateways / "escaped").symlink_to(outside, target_is_directory=True)
    except OSError:
        pytest.skip("this Windows account cannot create a symlink")
    with pytest.raises(SandboxInitError, match="outside the OpenShell config directory"):
        windows._connect_gateway("escaped", root, 5.0)


def test_probe_windows_gateway_starts_the_managed_runtime(tmp_path, monkeypatch):
    runtime = SimpleNamespace(registration=(tmp_path / "managed").resolve(), ensure_running=Mock())
    monkeypatch.setattr(windows.WindowsOpenShellRuntime, "for_user", lambda: runtime)
    client = MagicMock()
    client.__enter__.return_value = client
    connect = Mock(return_value=client)
    monkeypatch.setattr(windows, "_connect_gateway", connect)

    windows.probe_windows_gateway(windows.MANAGED_GATEWAY)

    runtime.ensure_running.assert_called_once_with()
    connect.assert_called_once_with(windows.MANAGED_GATEWAY, runtime.registration, timeout=5.0)
    client.list_all.assert_called_once_with(workspace="default", page_size=1)


def test_probe_windows_gateway_checks_busybox_for_a_byo_gateway(tmp_path, monkeypatch):
    client = MagicMock()
    client.__enter__.return_value = client
    connect = Mock(return_value=client)
    monkeypatch.setattr(windows, "_connect_gateway", connect)
    monkeypatch.setattr(windows, "_busybox", lambda: tmp_path / "busybox.exe")
    monkeypatch.setattr(windows, "_registration_root", lambda: tmp_path / "openshell")

    windows.probe_windows_gateway("existing")

    connect.assert_called_once_with("existing", tmp_path / "openshell", timeout=5.0)
    client.list_all.assert_called_once_with(workspace="default", page_size=1)


async def test_windows_install_runs_a_smoke_sandbox_and_drains_its_delete(monkeypatch):
    runtime = Mock()
    monkeypatch.setattr(windows.WindowsOpenShellRuntime, "for_user", lambda: runtime)
    instances = []

    class _Executor:
        def __init__(self, **kwargs):
            self.kwargs = kwargs
            self.entered = False
            self.exited = False
            instances.append(self)

        async def __aenter__(self):
            self.entered = True
            return self

        async def __aexit__(self, *_exc):
            self.exited = True

    monkeypatch.setattr(windows, "WindowsOpenShellExecutor", _Executor)
    drain = AsyncMock()
    monkeypatch.setattr(windows, "drain_pending_deletes", drain)
    progress = Mock()

    gateway = await windows.install_windows_openshell(progress)

    assert gateway == windows.MANAGED_GATEWAY
    assert runtime.install.call_args.args == (progress,)
    assert instances[0].entered is True
    assert instances[0].exited is True
    assert instances[0].kwargs["gateway"] == windows.MANAGED_GATEWAY
    drain.assert_awaited_once_with()


def test_windows_helpers_keep_native_paths_and_name_the_gateway_requirement(windows_paths):
    executor = windows.WindowsOpenShellExecutor(image="unused", workspace=windows_paths.workspace)
    assert executor._mounts.translate_process_path(r"C:\Tools\bin\test.exe") == r"C:\Tools\bin\test.exe"
    assert "MXC" in executor._gateway_requirements()


def test_unmanaged_windows_executor_uses_the_registered_gateway(windows_paths, monkeypatch):
    executor = windows.WindowsOpenShellExecutor(image="unused", workspace=windows_paths.workspace, gateway="lab")
    client = Mock()
    connect = Mock(return_value=client)
    monkeypatch.setattr(windows, "_connect_gateway", connect)

    plane = executor._connect()

    assert plane._client is client
    connect.assert_called_once_with("lab", windows_paths.config / "openshell", timeout=30.0)


def test_managed_executor_rejects_a_workspace_inside_its_runtime(tmp_path, monkeypatch):
    runtime = SimpleNamespace(
        root=(tmp_path / "runtime").resolve(),
        gateway=(tmp_path / "runtime" / "gateway").resolve(),
        busybox=(tmp_path / "runtime" / "busybox.exe").resolve(),
        registration=(tmp_path / "runtime" / "gateway" / "client" / "openshell").resolve(),
    )
    monkeypatch.setattr(windows.WindowsOpenShellRuntime, "for_user", lambda: runtime)
    executor = windows.WindowsOpenShellExecutor(
        image="unused",
        workspace=runtime.root / "workspace",
        gateway=windows.MANAGED_GATEWAY,
    )
    with pytest.raises(SandboxInitError, match="managed OpenShell runtime must be outside"):
        executor._launch({})


def test_windows_executor_rejects_a_drive_root_grant(windows_paths):
    executor = windows.WindowsOpenShellExecutor(image="unused", workspace=windows_paths.config / "workspace")
    executor._mounts = SimpleNamespace(
        mounts=lambda: [("/", "/", False)],
        workspace=windows_paths.workspace,
        guest_workspace="/",
    )
    with pytest.raises(SandboxInitError, match="Unsafe MXC filesystem grant"):
        executor._launch({})


async def test_windows_startup_probe_reports_a_workspace_that_is_not_writable(windows_paths):
    executor = windows.WindowsOpenShellExecutor(image="unused", workspace=windows_paths.workspace)
    executor._startup_probe = AsyncMock(return_value=ExecResult(stdout="", stderr="access denied", exit_code=1))
    with pytest.raises(SandboxInitError, match="could not write"):
        await executor._verify(Mock(), "rv123")
