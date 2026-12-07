"""Smoke-test the experimental executor against a configured native Windows MXC gateway."""

import asyncio
import os
import shlex
import sys

import pytest
from mcp.shared.message import SessionMessage
from mcp.types import JSONRPCRequest

from raven.config.schema import NetworkPermissions
from raven.sandbox import SandboxInitError
from raven.sandbox.network_policy import compile_network_policy
from raven.sandbox.openshell_executor import drain_pending_deletes
from raven.sandbox.openshell_windows import WindowsOpenShellExecutor
from raven.sandbox.openshell_windows_runtime import MANAGED_GATEWAY, WindowsOpenShellRuntime

pytestmark = [
    pytest.mark.integration,
    pytest.mark.skipif(
        sys.platform != "win32" or os.environ.get("RAVEN_OPENSHELL_MXC_IT") != "1",
        reason="requires native Windows with a configured MXC gateway and RAVEN_OPENSHELL_MXC_IT=1",
    ),
]


async def test_mxc_workspace_and_filesystem_limits(tmp_path):
    pytest.importorskip("openshell")
    workspace = tmp_path / "workspace with spaces"
    readonly = tmp_path / "read only"
    outside = tmp_path / "outside"
    for path in (workspace, readonly, outside):
        path.mkdir()
    (readonly / "marker.txt").write_text("readable", encoding="utf-8")
    (outside / "marker.txt").write_text("outside", encoding="utf-8")
    gateway = os.environ.get("RAVEN_OPENSHELL_MXC_IT_GATEWAY")
    executor = WindowsOpenShellExecutor(
        image="mxc:process-container",
        workspace=workspace,
        gateway=gateway,
        extra_volumes=[[str(readonly), str(readonly), "ro"]],
        network_source=lambda: compile_network_policy(NetworkPermissions()),
    )
    try:
        try:
            await executor.start()
        except SandboxInitError as exc:
            if "SSH access is not configured for this supervisor" in str(exc):
                pytest.xfail("The pinned Windows supervisor does not implement the command relay")
            raise
        async with executor:
            result = await executor.exec("echo hello > 'from sandbox.txt' && cat 'from sandbox.txt'")
            assert (result.exit_code, result.stdout.strip()) == (0, "hello")
            assert (workspace / "from sandbox.txt").read_text().strip() == "hello"
            ro_file = shlex.quote((readonly / "marker.txt").as_posix())
            assert (await executor.exec(f"cat {ro_file}")).stdout == "readable"
            assert (await executor.exec(f"echo changed > {ro_file}")).exit_code != 0
            outside_file = shlex.quote((outside / "marker.txt").as_posix())
            assert (await executor.exec(f"cat {outside_file}")).exit_code != 0
            result = await executor.exec("sleep 60", timeout=1)
            assert result.exit_code == -1
            assert "timed out" in result.stderr

            busybox = (
                str(WindowsOpenShellRuntime.for_user().busybox)
                if gateway == MANAGED_GATEWAY
                else os.environ["OPENSHELL_BUSYBOX"]
            )
            read, write = await executor.start_process(
                busybox, ["sh", "-c", 'IFS= read -r line && printf "%s\\n" "$line"']
            )
            async with read, write:
                await write.send(SessionMessage(message=JSONRPCRequest(jsonrpc="2.0", id=1, method="ping")))
                reply = await asyncio.wait_for(read.receive(), timeout=20)
                assert reply.message.id == 1
    finally:
        await drain_pending_deletes()
