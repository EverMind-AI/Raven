"""Cross-platform advisory file lock.

Serializes cross-process (and cross-thread) writers to a shared file by
taking an exclusive lock on a sibling ``.lock`` anchor via ``portalocker``
(POSIX ``fcntl.flock`` + Windows ``LockFileEx`` under the hood).

Used instead of ``fcntl`` directly, which is POSIX-only: an ``import fcntl``
guarded for Windows degrades to *unlocked* there, and a concurrent write is
then lost rather than serialized.
"""

from __future__ import annotations

import time
from contextlib import contextmanager
from pathlib import Path
from typing import Iterator

import portalocker

_POLL_INTERVAL_S = 0.01


class LockTimeoutError(RuntimeError):
    """Raised for a non-blocking or timed acquire when another holder has the lock."""


@contextmanager
def file_lock(lock_path: Path, *, blocking: bool = True, timeout: float | None = None) -> Iterator[None]:
    """Hold an exclusive advisory lock on ``lock_path`` for the block's body.

    The anchor file is created on first use. With ``blocking=False`` a
    :class:`LockTimeoutError` is raised immediately if another process holds it.
    With ``timeout`` set (in seconds), polls non-blocking until the deadline and
    raises :class:`LockTimeoutError` if the lock stays held.
    """
    lock_path = Path(lock_path)
    lock_path.parent.mkdir(parents=True, exist_ok=True)
    flags = portalocker.LOCK_EX
    if not blocking or timeout is not None:
        flags |= portalocker.LOCK_NB

    fh = open(lock_path, "a+")
    try:
        if timeout is None:
            try:
                portalocker.lock(fh, flags)
            except portalocker.exceptions.LockException as exc:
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
        try:
            yield
        finally:
            try:
                portalocker.unlock(fh)
            except Exception:
                pass
    finally:
        fh.close()


__all__ = ["file_lock", "LockTimeoutError"]
