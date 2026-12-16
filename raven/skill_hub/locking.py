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
from contextlib import contextmanager
from pathlib import Path

from loguru import logger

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


@contextmanager
def install_lock(root: Path, name: str, *, stale_s: float = LOCK_STALE_S):
    """Serialise installs and removals of one unit across processes."""
    root.mkdir(parents=True, exist_ok=True)
    lock = root / f".{name}.lock"
    if not _take_lock(lock):
        try:
            age = time.time() - lock.stat().st_mtime
        except OSError:
            # The holder released it between the two attempts, so there is nothing
            # to be blocked by -- reporting "already running" about an install that
            # has finished would be a lie the caller cannot act on.
            age = stale_s + 1
        if age < stale_s and not _take_lock(lock):
            raise InstallLockError(f"an install of {name} is already running; try again in a moment")
        if age >= stale_s:
            # Older than any install could legitimately take, so the holder died
            # mid-swap (a crash between the two renames leaves exactly this).
            #
            # The takeover has to be one atomic step. Removing the directory and
            # then creating it lets every process that saw the same stale lock
            # proceed together -- which is the interleaving the lock exists to
            # prevent, and it stayed possible while the takeover was a log line
            # and a fall-through. Only the process whose rename succeeds owns it.
            logger.warning("skillhub: taking over a stale install lock for '{}' ({:.0f}s old)", name, age)
            claimed = lock.with_name(f"{lock.name}.taken.{os.getpid()}")
            try:
                os.rename(lock, claimed)
            except OSError:
                raise InstallLockError(f"an install of {name} is already running; try again in a moment") from None
            shutil.rmtree(claimed, ignore_errors=True)
            if not _take_lock(lock):
                raise InstallLockError(f"an install of {name} is already running; try again in a moment")
    try:
        yield
    finally:
        shutil.rmtree(lock, ignore_errors=True)


__all__ = ["InstallLockError", "LOCK_STALE_S", "install_lock"]
