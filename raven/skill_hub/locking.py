"""The per-skill install lock shared by the market installer and the bundle cache.

Checking the target directory and the swap that replaces it are two steps, and
between them another install can move the directory away -- after which the
second install's "nothing here" reading is wrong and the first one's rollback
deletes the only remaining copy. ``mkdir`` is the atomic primitive available on
every filesystem raven runs on.
"""

from __future__ import annotations

import os
import shutil
import time
import uuid
from contextlib import contextmanager
from pathlib import Path

from loguru import logger

from raven.utils.portable_lock import LockTimeoutError, file_lock

#: An install lock older than this outlived any download the deadline allows, so
#: its holder is gone rather than slow.
LOCK_STALE_S = 360.0


class InstallLockError(RuntimeError):
    """Another install of the same name holds the lock."""


def _take_lock(lock: Path) -> bool:
    """Claim the lock directory, or report that somebody else holds it."""
    try:
        os.mkdir(lock)
        return True
    except FileExistsError:
        return False


def _remove_lock_path(path: Path) -> None:
    try:
        if path.is_symlink() or not path.is_dir():
            path.unlink(missing_ok=True)
        else:
            shutil.rmtree(path, ignore_errors=True)
    except OSError:
        pass


def _take_stale_lock(lock: Path, name: str, stale_s: float, before: os.stat_result) -> bool:
    """Take one stale directory only while no other taker holds the guard."""
    guard = lock.with_name(f"{lock.name}.takeover")
    try:
        with file_lock(guard, blocking=False):
            try:
                current = lock.stat()
            except FileNotFoundError:
                return _take_lock(lock)
            except OSError:
                return False
            if (current.st_ino, current.st_mtime_ns) != (before.st_ino, before.st_mtime_ns):
                return False
            age = time.time() - current.st_mtime
            if age < stale_s:
                return False
            logger.warning("skillhub: taking over a stale install lock for '{}' ({:.0f}s old)", name, age)
            claimed = lock.with_name(f"{lock.name}.taken.{os.getpid()}.{uuid.uuid4().hex}")
            try:
                os.rename(lock, claimed)
            except OSError:
                return False
            _remove_lock_path(claimed)
            return _take_lock(lock)
    except LockTimeoutError:
        return False


@contextmanager
def install_lock(root: Path, name: str, *, stale_s: float = LOCK_STALE_S):
    """Serialise installs and removals of one unit across processes."""
    root.mkdir(parents=True, exist_ok=True)
    lock = root / f".{name}.lock"
    acquired = _take_lock(lock)
    if not acquired:
        try:
            before = lock.stat()
        except FileNotFoundError:
            acquired = _take_lock(lock)
        except OSError:
            acquired = False
        else:
            if time.time() - before.st_mtime < stale_s:
                acquired = _take_lock(lock)
            else:
                acquired = _take_stale_lock(lock, name, stale_s, before)
        if not acquired:
            raise InstallLockError(f"an install of {name} is already running; try again in a moment")
    try:
        yield
    finally:
        _remove_lock_path(lock)


__all__ = ["InstallLockError", "LOCK_STALE_S", "install_lock"]
