"""Exercise installer output and Windows batch process ownership using inert local children."""

from __future__ import annotations

import io
import json
import os
import subprocess
import sys
import time
from pathlib import Path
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


@pytest.mark.skipif(os.name != "nt", reason="Windows journal recovery must cross the native locked worker")
@pytest.mark.parametrize("owned", [False, True])
@pytest.mark.parametrize("spelling", ["canonical", "parent_home", "alternate_path"])
def test_windows_worker_requires_a_proven_journal_before_reconciling_an_existing_alias(
    tmp_path, monkeypatch, owned, spelling
):
    import hashlib

    from raven.utils import native_install as native
    from tests.test_native_installer import Response

    data = b"inert Windows raw fixture"
    pin = {
        "preset": "antigravity",
        "version": "1.6.1",
        "system": "win32",
        "arch": "x64",
        "libc": "",
        "url": "https://native.example.test/fixed/raw.exe",
        "algorithm": "sha256",
        "digest": hashlib.sha256(data).hexdigest(),
        "format": "raw",
        "entry": "agy.exe",
        "size": len(data),
        "max_download": len(data) + 1024,
        "max_expanded": 1024 * 1024,
        "strip_prefix": "",
        "links": False,
        "required": [],
    }
    home = tmp_path / "home"
    if spelling == "parent_home":
        segment = tmp_path / "segment"
        segment.mkdir()
        home = segment / ".." / "home"
    root, alias = home / "tools/native/antigravity", home / "tools/npm/agy.exe"
    if owned:
        original = native._atomic_json

        def interrupted(path, record):
            if path == Path(os.path.abspath(root)) / "install.json":
                raise OSError("controlled interruption before authority")
            original(path, record)

        with monkeypatch.context() as patch:
            patch.setattr(native, "_atomic_json", interrupted)
            with pytest.raises(OSError):
                native.install(pin, root, alias, opener=lambda url: Response(data, url))
        assert native.recoverable(root, pin, alias)
    else:
        alias.parent.mkdir(parents=True)
        alias.write_bytes(b"retained unknown owner")
    before = alias.read_bytes()
    completed = tmp_path / "child-completed"
    child = (
        "import importlib.util,json,pathlib,sys;"
        "s=importlib.util.spec_from_file_location('native_case',sys.argv[1]);m=importlib.util.module_from_spec(s);s.loader.exec_module(m);"
        "m.install(json.loads(sys.argv[2]),pathlib.Path(sys.argv[3]),pathlib.Path(sys.argv[4]),"
        "opener=lambda url:(_ for _ in ()).throw(AssertionError('Recovery must not download')));"
        "pathlib.Path(sys.argv[5]).write_text('completed')"
    )
    target = {
        "native": pin,
        "native_root": str(root),
        "manifest": str(root / "install.json"),
        "name": "antigravity",
        "version": "1.6.1",
        "executable": str(alias),
        "command": "agy",
        "reject_conflict": True,
        "pending_file": str(root / ".pending"),
        "resource": str(alias.parent / ".installation.lock"),
    }
    selected = str(alias.parent).swapcase() + os.sep if spelling == "alternate_path" else str(alias.parent)
    env = {**os.environ, "PATH": selected + os.pathsep + os.environ.get("PATH", "")}
    job = install_process.start_install_process(
        [sys.executable, "-I", "-c", child, native.__file__, json.dumps(pin), str(root), str(alias), str(completed)],
        env=env,
        cwd=str(tmp_path),
        resource=Path(target["resource"]),
        validation=target,
        complete_file=root / ".complete.json",
        timeout=15,
    )
    assert job.process.wait(timeout=25) == (0 if owned else 1)
    assert completed.exists() is owned
    assert native.ready(root, pin, alias) is owned
    assert alias.read_bytes() == before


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


@pytest.mark.skipif(os.name == "nt", reason="POSIX inherited-lock orphan ownership")
def test_a_download_keeps_its_output_reader_after_the_requesting_worker_dies(tmp_path):
    script = tmp_path / "writer.py"
    script.write_text("""import pathlib,sys,time
root=pathlib.Path(__file__).parent
(root/'ready').touch()
for _ in range(30):
    sys.stdout.buffer.write(b'x'*8192)
    sys.stdout.buffer.flush()
    time.sleep(.03)
(root/'complete').touch()
""")
    resource = tmp_path / "cache.lock"
    job = install_process.start_install_process(
        [sys.executable, str(script)], env=dict(os.environ), cwd=str(tmp_path), resource=resource
    )
    deadline = time.monotonic() + 15
    while not (tmp_path / "ready").exists():
        assert job.process.poll() is None and time.monotonic() < deadline
        time.sleep(0.01)
    job.process.kill()
    job.process.wait(timeout=5)
    assert install_process.resource_busy(resource)
    while not (tmp_path / "complete").exists() or install_process.resource_busy(resource):
        assert time.monotonic() < deadline
        time.sleep(0.02)


@pytest.mark.skipif(os.name == "nt", reason="POSIX supervisor owns the live process group")
def test_successful_installation_also_reaps_its_leftover_descendants(tmp_path):
    script = tmp_path / "launcher.py"
    script.write_text("""import pathlib,subprocess,sys
child=subprocess.Popen([sys.executable,'-c','import time;time.sleep(120)'])
pathlib.Path(__file__).with_name('descendant.pid').write_text(str(child.pid))
""")
    job = install_process.start_install_process(
        [sys.executable, str(script)], env=dict(os.environ), cwd=str(tmp_path), resource=tmp_path / "cache.lock"
    )
    assert job.process.wait(timeout=20) == 0
    assert job.status()["state"] == "succeeded"
    pid = (tmp_path / "descendant.pid").read_text()
    state = subprocess.run(["ps", "-o", "stat=", "-p", pid], capture_output=True, text=True, timeout=5).stdout.strip()
    assert not state or state.startswith("Z"), state
    assert not install_process.resource_busy(tmp_path / "cache.lock")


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
    if sink == "legacy_encoding":
        raw = io.BytesIO()
    else:
        reader, writer = os.pipe()
        os.close(reader)
        raw = os.fdopen(writer, "wb")
    text = io.TextIOWrapper(raw, encoding="cp1252", errors="strict")
    with monkeypatch.context() as patched:
        patched.setattr(install_process.sys, "stdout", text)
        patched.setattr(install_process.signal, "signal", lambda *_: None)
        assert install_process._worker(path) == 0
        if sink == "legacy_encoding":
            assert "\ufffd" in raw.getvalue().decode("utf-8")
    assert json.loads((tmp_path / "result.json").read_text())["state"] == "succeeded"
    text.close()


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


def test_cleanup_error_does_not_skip_the_lock_release_or_terminal_receipt(local_child, tmp_path, monkeypatch):
    spec = {
        **local_child,
        "resource": str(local_child["resource"]),
        "complete_file": None,
        "timeout": 20,
        "validation": None,
        "reuse_complete": True,
    }
    path = tmp_path / "spec.json"
    path.write_text(json.dumps(spec))
    finish = install_process._finish_installer
    calls = []

    def failed_once(proc, job):
        calls.append(proc)
        if len(calls) == 1:
            raise OSError("local fixture refuses the first cleanup")
        return finish(proc, job)

    monkeypatch.setattr(install_process, "_finish_installer", failed_once)
    monkeypatch.setattr(install_process.signal, "signal", lambda *_: None)
    assert install_process._worker(path) == 1
    result = json.loads((tmp_path / "result.json").read_text())
    assert result["state"] == "failed" and "cleanup" in result["detail"]
    assert len(calls) == 2
    assert not install_process.resource_busy(local_child["resource"])


def test_mirror_worker_cold_warm_update_and_repair_are_one_transaction(tmp_path, monkeypatch):
    root, directory = tmp_path / "mirror", tmp_path / "job"
    root.mkdir()
    directory.mkdir()
    package = root / "node_modules/@fixture/agent"
    body = f"""import json, pathlib, sys
root = pathlib.Path({str(root)!r})
package = pathlib.Path({str(package)!r})
package.mkdir(parents=True, exist_ok=True)
(package / 'package.json').write_text(json.dumps({{'name':'@fixture/agent','version':'1.0.0','bin':'entry.js'}}))
(package / 'entry.js').write_text('inert fixture')
with (root / 'calls').open('a') as stream: stream.write(pathlib.Path(sys.argv[0]).name + '\\n')
"""
    for action in ("install", "update"):
        (tmp_path / action).write_text(body, encoding="utf-8")
    target = {
        "manifest": str(root / "package.json"),
        "project": {"private": True, "dependencies": {"@fixture/agent": "1.0.0"}},
        "packages": [str(package / "package.json")],
        "pending_file": str(root / ".pending"),
        "boundary": str(root),
        "repair_tree": str(root / "node_modules"),
    }
    spec = {
        "argv": [sys.executable, "install"],
        "cwd": str(tmp_path),
        "resource": str(root / "cache.lock"),
        "complete_file": str(root / ".installed"),
        "validation": target,
        "timeout": 20,
        "reuse_complete": True,
    }
    path = directory / "spec.json"
    monkeypatch.setattr(install_process.signal, "signal", lambda *_: None)

    def run():
        path.write_text(json.dumps(spec), encoding="utf-8")
        assert install_process._worker(path) == 0
        assert install_process.target_complete(target)
        assert not Path(target["pending_file"]).exists()

    run()
    run()
    assert (root / "calls").read_text().splitlines() == ["install"]
    spec["reuse_complete"] = False
    run()
    assert (root / "calls").read_text().splitlines() == ["install", "update"]
    spec["reuse_complete"] = True
    (package / "entry.js").unlink()
    run()
    assert (directory / "previous_modules/@fixture/agent/package.json").is_file()
    assert (root / "calls").read_text().splitlines() == ["install", "update", "install"]


@pytest.mark.parametrize("reason", ["stopped", "timeout", "version_conflict", "missing_target"])
def test_worker_refusals_are_terminal_without_publishing_completion(local_child, tmp_path, monkeypatch, reason):
    directory = tmp_path / "job"
    directory.mkdir()
    manifest = tmp_path / "package.json"
    manifest.write_text('{"name":"user-owned","version":"2.0.0"}')
    target = {
        "manifest": str(manifest),
        "name": "@fixture/agent",
        "version": "1.0.0",
        "executable": str(tmp_path / "entry"),
    }
    spec = {
        **local_child,
        "resource": str(local_child["resource"]),
        "timeout": 20,
        "complete_file": str(tmp_path / ".complete"),
        "validation": None,
        "reuse_complete": True,
    }
    if reason == "stopped":
        (directory / "stop").touch()
    elif reason == "timeout":
        spec["timeout"] = 0
    elif reason == "version_conflict":
        spec["validation"] = {**target, "reject_conflict": True, "command": "raven-local-fixture-no-program"}
    else:
        spec["validation"] = target
    path = directory / "spec.json"
    path.write_text(json.dumps(spec), encoding="utf-8")
    monkeypatch.setattr(install_process.signal, "signal", lambda *_: None)
    assert install_process._worker(path) == (124 if reason == "timeout" else 1)
    assert json.loads((directory / "result.json").read_text())["state"] == "failed"
    assert json.loads(manifest.read_text())["name"] == "user-owned"
    assert not Path(spec["complete_file"]).exists()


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
