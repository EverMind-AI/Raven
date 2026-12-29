"""Cross-platform advisory file lock.

Serializes cross-process (and cross-thread) writers to a shared file by
taking an exclusive lock on a sibling ``.lock`` anchor via ``portalocker``
(POSIX ``fcntl.flock`` + Windows ``msvcrt.locking`` under the hood).

Used instead of ``fcntl`` directly, which is POSIX-only: an ``import fcntl``
guarded for Windows degrades to *unlocked* there, and a concurrent write is
then lost rather than serialized.
"""

from __future__ import annotations

import os
import sys
import time
from contextlib import contextmanager
from pathlib import Path
from time import sleep
from typing import Iterator

import portalocker

_POLL_INTERVAL_S = 0.01


class LockTimeoutError(RuntimeError):
    """Raised for a non-blocking or timed acquire when another holder has the lock."""


_WINDOWS_RETRY_DELAY_S = 0.05


def _same_open_file(lock_path: Path, fh) -> bool:
    try:
        return os.path.samestat(os.stat(lock_path), os.fstat(fh.fileno()))
    except OSError:
        return False


def _unlink_if_same(lock_path: Path, fh) -> None:
    if not _same_open_file(lock_path, fh):
        return
    try:
        os.unlink(lock_path)
    except OSError:
        pass


@contextmanager
def file_lock(
    lock_path: Path,
    *,
    blocking: bool = True,
    timeout: float | None = None,
    cleanup: bool = False,
) -> Iterator[None]:
    """Hold an exclusive advisory lock on ``lock_path`` for the block's body.

    The anchor file is created on first use. With ``blocking=False`` a
    :class:`LockTimeoutError` is raised immediately if another process holds it.
    With ``timeout`` set (in seconds), polls non-blocking until the deadline and
    raises :class:`LockTimeoutError` if the lock stays held.
    A blocking acquire waits for as long as the contention lasts: the Windows
    backend's own blocking call gives up after about ten seconds, so it is
    retried rather than reported. A short delay between retries avoids a busy
    loop if the backend reports contention immediately. The retry cannot tell
    another process's contention from a same-process re-entry through a second
    handle, so a re-entering caller waits indefinitely -- the self-deadlock POSIX ``flock``
    already has.

    ``cleanup=True`` removes the anchor when the block ends. On POSIX the unlink
    happens while the flock is still held, after the block, and a same-inode
    check rejects a lock acquired through an anchor another holder unlinked; on
    Windows the open handle blocks the unlink and it is retried after close, so
    the anchor disappears once nobody holds it.
    """
    lock_path = Path(lock_path)
    lock_path.parent.mkdir(parents=True, exist_ok=True)
    flags = portalocker.LOCK_EX
    if not blocking or timeout is not None:
        flags |= portalocker.LOCK_NB

    fh = open(lock_path, "a+")
    unlink_after_close = False
    try:
        if timeout is None:
            while True:
                try:
                    portalocker.lock(fh, flags)
                    break
                except portalocker.exceptions.LockException as exc:
                    if blocking and sys.platform == "win32" and isinstance(exc, portalocker.exceptions.AlreadyLocked):
                        sleep(_WINDOWS_RETRY_DELAY_S)
                        continue
                    raise LockTimeoutError(f"lock already held: {lock_path}") from exc
        else:
            deadline = time.monotonic() + max(0.0, timeout)
            while True:
                try:
                    portalocker.lock(fh, flags)
                    break
                except portalocker.exceptions.LockException as exc:
                    remaining = deadline - time.monotonic()
                    if remaining <= 0:
                        raise LockTimeoutError(f"lock timed out after {timeout}s: {lock_path}") from exc
                    time.sleep(min(_POLL_INTERVAL_S, remaining))
        if cleanup and not _same_open_file(lock_path, fh):
            try:
                portalocker.unlock(fh)
            except Exception:
                pass
            raise LockTimeoutError(f"lock path was replaced: {lock_path}")
        try:
            yield
        finally:
            if cleanup:
                _unlink_if_same(lock_path, fh)
                unlink_after_close = sys.platform == "win32"
            try:
                portalocker.unlock(fh)
            except Exception:
                pass
    finally:
        fh.close()
        if unlink_after_close:
            try:
                lock_path.unlink(missing_ok=True)
            except OSError:
                pass


__all__ = ["file_lock", "LockTimeoutError"]
