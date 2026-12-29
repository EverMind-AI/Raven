"""Unit tests for the shared Skill Hub install lock."""

from __future__ import annotations

import os
import time
from pathlib import Path
from types import SimpleNamespace

import pytest

from raven.skill_hub import locking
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


def test_install_lock_removes_a_lock_replaced_by_a_file(tmp_path: Path) -> None:
    lock = tmp_path / ".demo.lock"

    with install_lock(tmp_path, "demo"):
        lock.rmdir()
        lock.write_text("replacement", encoding="utf-8")

    assert not lock.exists()


def test_install_lock_ignores_a_lock_it_cannot_remove(tmp_path: Path, monkeypatch) -> None:
    lock = tmp_path / ".demo.lock"

    def _deny(*_args, **_kwargs):
        raise OSError("busy")

    monkeypatch.setattr(locking, "shutil", SimpleNamespace(rmtree=_deny))
    with install_lock(tmp_path, "demo"):
        pass

    assert lock.is_dir()


def test_a_stale_takeover_creates_the_lock_when_the_old_one_vanished(tmp_path: Path) -> None:
    lock = _stale_lock(tmp_path, "demo")
    before = lock.stat()
    lock.rmdir()

    assert locking._take_stale_lock(lock, "demo", 1.0, before)
    assert lock.is_dir()
    lock.rmdir()


def test_a_stale_takeover_refuses_when_the_lock_stat_fails(tmp_path: Path, monkeypatch) -> None:
    lock = _stale_lock(tmp_path, "demo")
    before = lock.stat()
    original = Path.stat
    calls = {"n": 0}

    def _stat(self, *args, **kwargs):
        if self == lock and calls["n"] == 0:
            calls["n"] += 1
            raise PermissionError("denied")
        return original(self, *args, **kwargs)

    monkeypatch.setattr(Path, "stat", _stat)
    assert locking._take_stale_lock(lock, "demo", 1.0, before) is False
    assert lock.is_dir()


def test_a_stale_takeover_refuses_a_replaced_lock(tmp_path: Path) -> None:
    lock = _stale_lock(tmp_path, "demo")
    before = lock.stat()
    lock.rmdir()
    lock.mkdir()
    os.utime(lock, (time.time(), time.time()))

    assert locking._take_stale_lock(lock, "demo", 1.0, before) is False
    assert lock.is_dir()


def test_a_stale_takeover_refuses_a_lock_that_is_not_stale(tmp_path: Path) -> None:
    lock = tmp_path / ".demo.lock"
    lock.mkdir()
    before = lock.stat()

    assert locking._take_stale_lock(lock, "demo", 3600.0, before) is False
    assert lock.is_dir()


def test_a_stale_takeover_refuses_when_the_rename_fails(tmp_path: Path, monkeypatch) -> None:
    lock = _stale_lock(tmp_path, "demo")
    before = lock.stat()

    def _deny(*_args, **_kwargs):
        raise OSError("busy")

    monkeypatch.setattr(locking.os, "rename", _deny)
    assert locking._take_stale_lock(lock, "demo", 1.0, before) is False
    assert lock.is_dir()


def test_install_lock_retries_when_the_lock_vanishes_before_stat(tmp_path: Path, monkeypatch) -> None:
    calls = {"n": 0}
    original = locking._take_lock

    def _take(lock: Path) -> bool:
        calls["n"] += 1
        return False if calls["n"] == 1 else original(lock)

    monkeypatch.setattr(locking, "_take_lock", _take)
    with install_lock(tmp_path, "demo"):
        assert (tmp_path / ".demo.lock").is_dir()

    assert calls["n"] == 2


def test_install_lock_refuses_when_the_lock_stat_fails(tmp_path: Path, monkeypatch) -> None:
    lock = tmp_path / ".demo.lock"
    original = Path.stat
    failing = {"on": True}

    def _stat(self, *args, **kwargs):
        if failing["on"] and self == lock:
            raise PermissionError("denied")
        return original(self, *args, **kwargs)

    monkeypatch.setattr(locking, "_take_lock", lambda _lock: False)
    monkeypatch.setattr(Path, "stat", _stat)
    with pytest.raises(InstallLockError, match="already running"):
        with install_lock(tmp_path, "demo"):
            pytest.fail("entered the critical section")
    failing["on"] = False


def test_a_stale_takeover_removes_its_guard_anchor(tmp_path: Path) -> None:
    lock = _stale_lock(tmp_path, "demo")
    guard = tmp_path / ".demo.lock.takeover"
    guard.write_text("leftover from an older build", encoding="utf-8")

    with install_lock(tmp_path, "demo", stale_s=1.0):
        assert lock.is_dir()

    assert not lock.exists()
    assert not guard.exists()


def test_install_lock_removes_created_dirs_when_the_guard_fails_after_creation(tmp_path: Path) -> None:
    root = tmp_path / "project" / ".agents" / "skills"
    calls = {"n": 0}

    def _guard() -> None:
        calls["n"] += 1
        if calls["n"] == 2:
            raise RuntimeError("swapped after creation")

    with pytest.raises(RuntimeError, match="swapped after creation"):
        with install_lock(root, "demo", guard=_guard):
            pytest.fail("entered the critical section")

    assert calls["n"] == 2
    assert not (tmp_path / "project").exists()


def test_install_lock_removes_created_dirs_when_the_guard_fails_after_the_lock(tmp_path: Path) -> None:
    root = tmp_path / "pool"
    calls = {"n": 0}

    def _guard() -> None:
        calls["n"] += 1
        if calls["n"] == 3:
            raise RuntimeError("swapped under the lock")

    with pytest.raises(RuntimeError, match="swapped under the lock"):
        with install_lock(root, "demo", guard=_guard):
            pytest.fail("entered the critical section")

    assert calls["n"] == 3
    assert not root.exists()


def test_ensure_pool_dir_skips_a_directory_created_by_a_racing_taker(tmp_path: Path, monkeypatch) -> None:
    root = tmp_path / "pool"
    original = Path.mkdir

    def _race(self, *args, **kwargs):
        result = original(self, *args, **kwargs)
        if self == root:
            raise FileExistsError("another taker created the pool first")
        return result

    monkeypatch.setattr(Path, "mkdir", _race)

    assert locking._ensure_pool_dir(root) == []
    assert root.is_dir()


def test_remove_created_dirs_leaves_a_non_empty_directory(tmp_path: Path) -> None:
    root = tmp_path / "pool"
    root.mkdir()
    (root / "keep").write_text("user data", encoding="utf-8")

    locking._remove_created_dirs([root])

    assert (root / "keep").read_text(encoding="utf-8") == "user data"
