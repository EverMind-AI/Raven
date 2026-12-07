"""Native Windows working-directory and process-status behavior for CLI launchers.

``CreateProcess`` resolves a program that names a directory in the *caller's*
own directory -- raven's -- and never in the directory the child is given, so a
row that named its launcher relatively (``./agent``) and set a ``cwd`` looked
for it beside raven and never started. The launch now resolves it against that
``cwd``.

This is the only test that really starts one: the unit tests assert the
resolved argv, which cannot tell a resolved path that starts from one that
does not. The two directories hold different programs under the same name, so
the answer names the one that ran.
"""

from __future__ import annotations

import os
import runpy
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

from raven.agent.subagent import instances as instances_mod
from raven.agent.subagent.backends.cli_agent import CliAgentBackend

pytestmark = [
    pytest.mark.integration,
    pytest.mark.skipif(
        sys.platform != "win32",
        reason="Native Windows process behavior",
    ),
]

_SYSTEM32 = Path(os.environ.get("SystemRoot", r"C:\Windows")) / "System32"
_MARKER = "RAVEN-ROW-LAUNCHER"


def _copy(name: str, target: Path) -> Path:
    """A copy of a system program under another name, so the test really runs one."""
    source = _SYSTEM32 / name
    if not source.is_file():
        pytest.skip(f"{source} is not there")
    target.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy2(source, target)
    return target


async def test_a_relative_launcher_starts_in_the_rows_own_directory(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The row's copy runs, not the one that sits where this process runs."""
    row = tmp_path / "row"
    row.mkdir()
    _copy("cmd.exe", row / "agent.exe")
    # The same name in the directory this process runs in: a launch that
    # resolved the program the Windows way would start this one instead, and
    # the marker would not be in the answer.
    here = tmp_path / "here"
    here.mkdir()
    _copy("where.exe", here / "agent.exe")
    monkeypatch.chdir(here)

    backend = CliAgentBackend(
        name="rowagent",
        command=f"./agent /c echo {_MARKER}",
        cwd=str(row),
        registry=instances_mod.InstanceRegistry(path=tmp_path / "inst.json"),
    )

    reply = await backend.run("task", task_id="t1", workspace=tmp_path, executor=None)

    assert _MARKER in reply


@pytest.mark.parametrize(("native_code", "expected_code", "status"), [(0xC000013A, 130, "cancelled"), (15, 1, "error")])
def test_raven_code_classifies_the_status_of_a_terminated_child(native_code, expected_code, status):
    import _winapi

    launcher = Path(__file__).resolve().parents[2] / "agents" / "raven-code" / "run.py"
    classify = runpy.run_path(str(launcher))["_process_result"]
    child = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(30)"])
    try:
        _winapi.TerminateProcess(child._handle, native_code)
        child_code = child.wait(timeout=10)
    finally:
        if child.poll() is None:
            child.kill()
            child.wait(timeout=5)

    assert child_code == native_code
    result = classify(child_code, required=True)
    assert (result.exit_code, result.status) == (expected_code, status)
