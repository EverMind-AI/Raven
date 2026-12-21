"""Worker receipt publication remains bounded and truthful across transient file sharing."""

from __future__ import annotations

import json
from types import SimpleNamespace

import pytest

from raven.utils import install_process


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
