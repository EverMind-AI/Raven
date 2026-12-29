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
from collections.abc import Callable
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
    """Take one stale directory only while no other taker holds the guard.

    The guard anchor is removed on release: on POSIX the unlink happens while
    the flock is still held, after the takeover work, and ``file_lock`` verifies
    the path still names the locked inode before entering. A waiter that opened
    the old inode before the unlink therefore fails instead of sharing the guard
    with the next holder.
    """
    guard = lock.with_name(f"{lock.name}.takeover")
    try:
        with file_lock(guard, blocking=False, cleanup=True):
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


def _ensure_pool_dir(root: Path) -> list[Path]:
    """Create ``root`` and any missing parents, returning only what it created."""
    missing: list[Path] = []
    current = root
    while not current.exists() and not current.is_symlink():
        missing.append(current)
        parent = current.parent
        if parent == current:
            break
        current = parent
    created: list[Path] = []
    for directory in reversed(missing):
        try:
            directory.mkdir()
        except FileExistsError:
            continue
        created.append(directory)
    return created


def _remove_created_dirs(created: list[Path]) -> None:
    for directory in reversed(created):
        try:
            directory.rmdir()
        except OSError:
            pass


@contextmanager
def install_lock(
    root: Path,
    name: str,
    *,
    stale_s: float = LOCK_STALE_S,
    guard: Callable[[], None] | None = None,
):
    """Serialise installs and removals of one unit across processes.

    ``guard`` runs before the pool directory is created and again once the lock
    is held. A failing guard removes the directories this acquisition created
    before raising, so a symlink race cannot leave an empty pool outside its
    boundary.
    """
    if guard is not None:
        guard()
    created = _ensure_pool_dir(root)
    if guard is not None:
        try:
            guard()
        except BaseException:
            _remove_created_dirs(created)
            raise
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
    guard_failed = False
    try:
        if guard is not None:
            try:
                guard()
            except BaseException:
                guard_failed = True
                raise
        yield
    finally:
        _remove_lock_path(lock)
        if guard_failed:
            _remove_created_dirs(created)


__all__ = ["InstallLockError", "LOCK_STALE_S", "install_lock"]
