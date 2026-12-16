"""Unit tests for the shared Skill Hub install lock."""

from __future__ import annotations

import os
import time
from pathlib import Path

import pytest

from raven.skill_hub.locking import InstallLockError, install_lock
from raven.utils.portable_lock import file_lock


def _stale_lock(root: Path, name: str) -> Path:
    lock = root / f".{name}.lock"
    lock.mkdir()
    old = time.time() - 1_000
    os.utime(lock, (old, old))
    return lock


def test_a_second_stale_taker_is_refused_while_the_takeover_guard_is_held(tmp_path: Path) -> None:
    lock = _stale_lock(tmp_path, "demo")
    guard = tmp_path / ".demo.lock.takeover"

    with file_lock(guard, blocking=False):
        with pytest.raises(InstallLockError, match="already running"):
            with install_lock(tmp_path, "demo", stale_s=1.0):
                pytest.fail("a second stale taker entered the critical section")
        assert lock.is_dir()

    with install_lock(tmp_path, "demo", stale_s=1.0):
        assert lock.is_dir()

    assert not lock.exists()
    with file_lock(guard, blocking=False):
        pass
