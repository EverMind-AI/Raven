"""Exercise installer output and Windows batch process ownership using inert local children."""

from __future__ import annotations

import io
import json
import os
import sys
import time
from types import SimpleNamespace

import pytest

from raven.utils import install_process

pytestmark = pytest.mark.integration

_CHILD = """\
import pathlib, subprocess, sys, time
directory = pathlib.Path(__file__).parent
if sys.argv[1] == 'tree':
    child = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(120)'])
    (directory / 'child.pid').write_text(str(child.pid))
    time.sleep(120)
else:
    sys.stdout.buffer.write(b'local installer output: \\xff')
    sys.stdout.buffer.flush()
"""


@pytest.fixture
def local_child(tmp_path):
    script = tmp_path / "child.py"
    script.write_text(_CHILD, encoding="utf-8")
    argv = [sys.executable, "-I", str(script)]
    if os.name == "nt":
        shim = tmp_path / "fake.cmd"
        shim.write_text(f'@"{sys.executable}" -I "{script}" %*\n', encoding="utf-8")
        argv = [str(shim)]
    return {
        "argv": [*argv, "output"],
        "env": dict(os.environ),
        "cwd": str(tmp_path),
        "resource": tmp_path / "cache.lock",
    }


def test_completed_worker_reports_utf8_without_a_traceback(local_child, tmp_path):
    with (tmp_path / "output.log").open("w+b") as output:
        job = install_process.start_install_process(**local_child, output=output)
        assert job.process.wait(timeout=30) == 0
        assert job.status()["state"] == "succeeded"
        output.seek(0)
        said = output.read().decode("utf-8")
    assert "local installer output: \ufffd" in said
    assert "UnicodeEncodeError" not in said and "Traceback" not in said


@pytest.mark.parametrize("sink", ["legacy_encoding", "broken_pipe"])
def test_worker_output_cannot_change_installation_success(local_child, tmp_path, monkeypatch, sink):
    spec = {
        **local_child,
        "resource": str(local_child["resource"]),
        "complete_file": None,
        "timeout": 20,
        "validation": None,
        "reuse_complete": True,
    }
    path = tmp_path / "spec.json"
    path.write_text(json.dumps(spec), encoding="utf-8")
    raw = io.BytesIO()
    text = io.TextIOWrapper(raw, encoding="cp1252", errors="strict")

    class BrokenPipe:
        def write(self, _):
            raise BrokenPipeError("local log consumer has closed")

    monkeypatch.setattr(
        install_process.sys, "stdout", text if sink == "legacy_encoding" else SimpleNamespace(buffer=BrokenPipe())
    )
    monkeypatch.setattr(install_process.signal, "signal", lambda *_: None)
    assert install_process._worker(path) == 0
    if sink == "legacy_encoding":
        assert "\ufffd" in raw.getvalue().decode("utf-8")
    assert json.loads((tmp_path / "result.json").read_text())["state"] == "succeeded"
    text.detach()


def test_a_permanent_terminal_receipt_error_returns_a_failure(local_child, tmp_path, monkeypatch):
    spec = {
        **local_child,
        "resource": str(local_child["resource"]),
        "complete_file": None,
        "timeout": 20,
        "validation": None,
        "reuse_complete": True,
    }
    path = tmp_path / "spec.json"
    path.write_text(json.dumps(spec), encoding="utf-8")
    receipt = install_process._receipt

    def denied(directory, **fields):
        if fields["state"] == "succeeded":
            raise PermissionError("local fixture denies terminal receipt")
        receipt(directory, **fields)

    monkeypatch.setattr(install_process, "_receipt", denied)
    monkeypatch.setattr(install_process.signal, "signal", lambda *_: None)
    assert install_process._worker(path) == 1
    process = SimpleNamespace(poll=lambda: 1, returncode=1)
    assert install_process.InstallProcess(process, tmp_path).status()["state"] == "failed"


@pytest.mark.skipif(os.name != "nt", reason="Windows batch file and JobObject ownership")
@pytest.mark.parametrize("action", ["timeout", "stop"])
def test_windows_batch_worker_ends_its_descendants(local_child, tmp_path, action):
    import _winapi

    spec = {**local_child, "argv": [*local_child["argv"][:-1], "tree"]}
    job = install_process.start_install_process(**spec, timeout=5 if action == "timeout" else None)
    handle = None
    try:
        deadline = time.monotonic() + 20
        while not (tmp_path / "child.pid").exists():
            assert job.process.poll() is None, job.status()
            assert time.monotonic() < deadline
            time.sleep(0.02)
        handle = _winapi.OpenProcess(0x00100001, False, int((tmp_path / "child.pid").read_text()))
        assert _winapi.WaitForSingleObject(handle, 0) == _winapi.WAIT_TIMEOUT
        if action == "stop":
            job.stop()
        assert job.process.wait(timeout=30) == (124 if action == "timeout" else 1)
        assert job.status()["state"] == "failed"
        assert _winapi.WaitForSingleObject(handle, 5000) == _winapi.WAIT_OBJECT_0
    finally:
        if job.process.poll() is None:
            job.stop()
            job.process.wait(timeout=20)
        if handle is not None:
            if _winapi.WaitForSingleObject(handle, 0) == _winapi.WAIT_TIMEOUT:
                _winapi.TerminateProcess(handle, 99)
            _winapi.CloseHandle(handle)
