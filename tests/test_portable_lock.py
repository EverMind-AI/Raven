"""Tests for the cross-platform advisory lock wrapper."""

from pathlib import Path

import portalocker
import pytest

from raven.utils import portable_lock


def test_windows_blocking_lock_retries_contention(tmp_path, monkeypatch):
    attempts = []
    delays = []
    released = []

    def acquire(fh, flags):
        attempts.append(flags)
        if len(attempts) < 3:
            raise portalocker.exceptions.AlreadyLocked()

    monkeypatch.setattr(portable_lock.sys, "platform", "win32")
    monkeypatch.setattr(portable_lock, "sleep", delays.append)
    monkeypatch.setattr(portalocker, "lock", acquire)
    monkeypatch.setattr(portalocker, "unlock", lambda fh: released.append(fh))

    with portable_lock.file_lock(tmp_path / "lock"):
        assert attempts == [portalocker.LOCK_EX] * 3
        assert delays == [portable_lock._WINDOWS_RETRY_DELAY_S] * 2
        assert not released

    assert len(released) == 1
    assert released[0].closed


@pytest.mark.parametrize(
    "blocking,platform,error",
    [
        (False, "win32", portalocker.exceptions.AlreadyLocked),
        (True, "win32", portalocker.exceptions.LockException),
        (True, "linux", portalocker.exceptions.AlreadyLocked),
    ],
)
def test_other_lock_failures_do_not_retry(tmp_path, monkeypatch, blocking, platform, error):
    attempts = []

    def acquire(fh, flags):
        attempts.append(flags)
        raise error()

    monkeypatch.setattr(portable_lock.sys, "platform", platform)
    monkeypatch.setattr(portalocker, "lock", acquire)

    with pytest.raises(portable_lock.LockTimeoutError) as caught:
        with portable_lock.file_lock(tmp_path / "lock", blocking=blocking):
            pytest.fail("lock acquisition should fail")

    assert isinstance(caught.value.__cause__, error)
    assert len(attempts) == 1


def test_cleanup_removes_the_anchor_after_use(tmp_path):
    anchor = tmp_path / "guard"
    with portable_lock.file_lock(anchor, blocking=False, cleanup=True):
        assert anchor.is_file()
    assert not anchor.exists()


def test_cleanup_tolerates_an_anchor_that_already_vanished(tmp_path):
    anchor = tmp_path / "guard"
    with portable_lock.file_lock(anchor, blocking=False, cleanup=True):
        anchor.unlink()
    assert not anchor.exists()


def test_cleanup_leaves_a_replaced_anchor_alone(tmp_path):
    anchor = tmp_path / "guard"
    with portable_lock.file_lock(anchor, blocking=False, cleanup=True):
        anchor.unlink()
        anchor.write_text("replacement", encoding="utf-8")
    assert anchor.read_text(encoding="utf-8") == "replacement"


def test_cleanup_ignores_an_unlink_failure(tmp_path, monkeypatch):
    anchor = tmp_path / "guard"

    def _deny(*_args, **_kwargs):
        raise PermissionError("busy")

    monkeypatch.setattr(portable_lock.os, "unlink", _deny)
    with portable_lock.file_lock(anchor, blocking=False, cleanup=True):
        pass
    assert anchor.exists()


def test_cleanup_refuses_a_lock_path_replaced_before_entry(tmp_path, monkeypatch):
    anchor = tmp_path / "guard"
    monkeypatch.setattr(portable_lock, "_same_open_file", lambda *_args, **_kwargs: False)
    with pytest.raises(portable_lock.LockTimeoutError, match="replaced"):
        with portable_lock.file_lock(anchor, blocking=False, cleanup=True):
            pytest.fail("entered the lock through a replaced anchor")


def test_cleanup_retries_the_unlink_after_close_on_windows(tmp_path, monkeypatch):
    anchor = tmp_path / "guard"
    monkeypatch.setattr(portable_lock.sys, "platform", "win32")
    with portable_lock.file_lock(anchor, blocking=False, cleanup=True):
        pass
    assert not anchor.exists()


def test_cleanup_ignores_an_unlock_failure(tmp_path, monkeypatch):
    anchor = tmp_path / "guard"

    def _deny(_fh):
        raise RuntimeError("unlock failed")

    monkeypatch.setattr(portalocker, "unlock", _deny)
    with portable_lock.file_lock(anchor, blocking=False, cleanup=True):
        pass
    assert not anchor.exists()


def test_cleanup_ignores_an_unlock_failure_after_a_replaced_path_refusal(tmp_path, monkeypatch):
    anchor = tmp_path / "guard"

    def _deny(_fh):
        raise RuntimeError("unlock failed")

    monkeypatch.setattr(portalocker, "unlock", _deny)
    monkeypatch.setattr(portable_lock, "_same_open_file", lambda *_args, **_kwargs: False)
    with pytest.raises(portable_lock.LockTimeoutError, match="replaced"):
        with portable_lock.file_lock(anchor, blocking=False, cleanup=True):
            pytest.fail("entered the lock through a replaced anchor")


def test_windows_cleanup_ignores_a_failed_unlink_after_close(tmp_path, monkeypatch):
    anchor = tmp_path / "guard"
    monkeypatch.setattr(portable_lock.sys, "platform", "win32")

    def _deny(*_args, **_kwargs):
        raise PermissionError("busy")

    monkeypatch.setattr(portable_lock.os, "unlink", _deny)
    monkeypatch.setattr(Path, "unlink", _deny)
    with portable_lock.file_lock(anchor, blocking=False, cleanup=True):
        pass
    assert anchor.exists()
