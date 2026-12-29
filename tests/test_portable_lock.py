"""Tests for the cross-platform advisory lock wrapper."""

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
