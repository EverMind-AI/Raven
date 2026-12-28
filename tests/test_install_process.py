"""Worker receipt publication remains bounded and truthful across transient file sharing."""

from __future__ import annotations

import json
import os
from pathlib import Path
from types import SimpleNamespace

import pytest

from raven.utils import install_process, mirrors


@pytest.mark.parametrize(
    "found,expected,same",
    [
        (r"D:\home\segment\..\tools\npm\agy.EXE", r"d:\home\tools\npm\agy.exe", True),
        ("D:/home/tools/npm/agy.exe", "d:/HOME/tools/npm/AGY.exe", True),
        (r"D:\home\tools\npm\other.exe", r"D:\home\tools\npm\agy.exe", False),
        (r"D:\other\agy.exe", r"D:\home\tools\npm\agy.exe", False),
    ],
)
def test_worker_and_service_compare_the_same_windows_executable_spellings(found, expected, same):
    from raven.agent.subagent.installer import _same_path

    assert install_process._same_executable(found, expected, windows=True) is same
    assert _same_path(found, expected, windows=True) is same
    assert not _same_path(None, expected, windows=True)


@pytest.mark.skipif(os.name == "nt", reason="POSIX host path equality is case-sensitive")
def test_worker_and_service_keep_posix_case_and_entry_ownership():
    from raven.agent.subagent.installer import _same_path

    assert not install_process._same_executable("/private/Agent", "/private/agent", windows=False)
    assert not _same_path("/private/Agent", "/private/agent", windows=False)


def test_native_validation_and_executable_share_the_same_normalized_home(tmp_path, monkeypatch):
    segment = tmp_path / "segment"
    segment.mkdir()
    home = tmp_path / "home"
    raw_home = segment / ".." / "home"
    original = {
        "manifest": str(raw_home / "tools/native/antigravity/install.json"),
        "native_root": str(raw_home / "tools/native/antigravity"),
        "executable": str(raw_home / "tools/npm/agy.exe"),
    }
    monkeypatch.setattr(install_process.subprocess, "Popen", lambda *args, **kwargs: SimpleNamespace())
    process = install_process.start_install_process(
        ["inert", "fixture"], env={}, cwd=str(tmp_path), resource=tmp_path / "resource.lock", validation=original
    )
    stored = json.loads((process.directory / "spec.json").read_text())["validation"]
    assert stored["native_root"] == str(home / "tools/native/antigravity")
    assert stored["executable"] == str(home / "tools/npm/agy.exe")
    assert Path(stored["native_root"]).parents[1] == Path(stored["executable"]).parents[1]
    assert ".." in Path(original["native_root"]).parts


@pytest.mark.parametrize("denials", [0, 1, 9, 10])
def test_receipt_replacement_retries_only_transient_permission_errors(tmp_path, monkeypatch, denials):
    target = tmp_path / "result.json"
    target.write_text('{"state":"running"}')
    replace = install_process.os.replace
    calls, waits = [], []

    def sharing_violation(source, destination):
        calls.append(destination)
        if len(calls) <= denials:
            raise PermissionError("local reader holds the destination")
        replace(source, destination)

    monkeypatch.setattr(install_process.os, "replace", sharing_violation)
    monkeypatch.setattr(install_process.time, "sleep", waits.append)
    if denials == 10:
        with pytest.raises(PermissionError):
            install_process._receipt(tmp_path, state="succeeded", returncode=0)
        assert json.loads(target.read_text())["state"] == "running"
    else:
        install_process._receipt(tmp_path, state="succeeded", returncode=0)
        assert json.loads(target.read_text()) == {"state": "succeeded", "returncode": 0}
    assert len(calls) == min(denials + 1, 10)
    assert waits == [0.02] * min(denials, 9)


def test_an_exited_worker_cannot_leave_a_running_receipt(tmp_path):
    install_process._receipt(tmp_path, state="running", returncode=None)
    process = SimpleNamespace(poll=lambda: 1, returncode=1)
    status = install_process.InstallProcess(process, tmp_path).status()
    assert status["state"] == "failed"
    assert status["returncode"] == 1
    assert "without a terminal receipt" in status["detail"]


def test_a_finished_receipt_is_not_overwritten_by_observer_exit_state(tmp_path):
    install_process._receipt(tmp_path, state="succeeded", returncode=0)
    process = SimpleNamespace(poll=lambda: None, returncode=None)
    assert install_process.InstallProcess(process, tmp_path).status()["state"] == "succeeded"


def test_exit_after_an_earlier_running_read_reloads_the_final_receipt(tmp_path):
    install_process._receipt(tmp_path, state="running", returncode=None)

    def finished():
        install_process._receipt(tmp_path, state="succeeded", returncode=0)
        return 0

    process = SimpleNamespace(poll=finished, returncode=0)
    assert install_process.InstallProcess(process, tmp_path).status()["state"] == "succeeded"


@pytest.mark.parametrize("failure", ["missing_spec", "invalid_json", "missing_resource"])
def test_initialization_errors_publish_a_terminal_reason(tmp_path, monkeypatch, failure):

    spec = tmp_path / "spec.json"
    if failure == "invalid_json":
        spec.write_text("{")
    elif failure == "missing_resource":
        spec.write_text(json.dumps({"resource": str(tmp_path / "absent/lock"), "timeout": 10}))
    monkeypatch.setattr(install_process.signal, "signal", lambda *_: None)
    assert install_process._worker(spec) == 1
    result = json.loads((tmp_path / "result.json").read_text())
    assert result["state"] == "failed" and result["returncode"] == 1
    assert "initialization" in result["detail"] or "No such file" in result["detail"]


def test_required_bins_cannot_be_empty_without_a_repair_tree(tmp_path):
    package = tmp_path / "package"
    package.mkdir()
    (package / "package.json").write_text('{"name":"fixture","version":"1.0.0","bin":"entry.js"}')
    (package / "entry.js").write_bytes(b"")
    manifest = tmp_path / "package.json"
    manifest.write_text("{}")
    target = {
        "manifest": str(package / "package.json"),
        "name": "fixture",
        "version": "1.0.0",
        "entry_manifest": str(manifest),
        "require_bins": True,
    }
    assert not install_process.target_complete(target)
    (package / "entry.js").write_text("inert entry")
    assert install_process.target_complete(target)


@pytest.mark.parametrize("bins,body", [(None, b"entry"), ({"adapter": "entry.js"}, b"")])
def test_mirror_projects_cannot_reuse_missing_or_empty_bins(tmp_path, bins, body):
    from raven.agent.subagent.adapter_install import mirror_target

    package = tmp_path / "node_modules/fixture"
    package.mkdir(parents=True)
    manifest = {"private": True, "dependencies": {"fixture": "1.0.0"}}
    (tmp_path / "package.json").write_text(json.dumps(manifest))
    metadata = {"name": "fixture", "version": "1.0.0", "bin": bins}
    (package / "package.json").write_text(json.dumps(metadata))
    (package / "entry.js").write_bytes(body)
    target = mirror_target(tmp_path, manifest)
    assert not install_process.target_complete(target)
    metadata["bin"] = {"adapter": "entry.js"}
    (package / "package.json").write_text(json.dumps(metadata))
    (package / "entry.js").write_text("inert valid entry")
    assert install_process.target_complete(target)


def test_installation_and_original_mirror_locks_use_the_same_os_resource(tmp_path):
    import portalocker

    resource = tmp_path / "mirror.lock"
    with mirrors._exclusive(resource, 0):
        assert install_process.resource_busy(resource)
    with resource.open("a+b") as handle:
        portalocker.lock(handle, portalocker.LOCK_EX | portalocker.LOCK_NB)
        with pytest.raises(TimeoutError):
            with mirrors._exclusive(resource, 0):
                pytest.fail("original Connect must not overlap an installation writer")
    assert not install_process.resource_busy(resource)
