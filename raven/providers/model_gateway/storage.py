"""Private, installation-scoped storage for public gateway metadata."""

from __future__ import annotations

import hashlib
import json
import logging
import os
import sqlite3
import stat
from pathlib import Path

from raven.utils.model_gateway import ContractError, Device, DispatchStatus, Grant, GrantReceipt, GrantTarget, Refusal

_LOG = logging.getLogger(__name__)
_STORAGE_ERRORS = (OSError, sqlite3.Error, OverflowError)


def private_database(path: Path) -> sqlite3.Connection:
    try:
        path.touch(mode=0o600, exist_ok=False)
    except FileExistsError:
        info = path.lstat()
        if info.st_mode != stat.S_IFREG | 0o600 or info.st_uid != os.getuid() or info.st_nlink != 1:
            raise PermissionError
    return sqlite3.connect(path, check_same_thread=False, timeout=0.25)


class GrantJournal:
    """Only one worker can own a device. Credentials and their fingerprints never enter this journal."""

    def __init__(self, directory: Path, device: Device):
        import fcntl

        scope = json.dumps([device.authority_id, device.installation_id]).encode()
        self.directory = directory / hashlib.sha256(scope).hexdigest()
        self._lock: int | None = None
        try:
            directory.mkdir(mode=0o700, parents=True, exist_ok=True)
            parent = directory.lstat()
            if not stat.S_ISDIR(parent.st_mode) or parent.st_uid != os.getuid() or parent.st_mode & 0o022:
                raise PermissionError
            self.directory.mkdir(mode=0o700, exist_ok=True)
            info = self.directory.lstat()
            if info.st_mode != stat.S_IFDIR | 0o700 or info.st_uid != os.getuid():
                raise PermissionError
            self._lock = os.open(self.directory, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
            fcntl.flock(self._lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            self._db = private_database(self.directory / "grants.sqlite3")
            self._recover(device)
        except BaseException as exc:
            self.close()
            if isinstance(exc, _STORAGE_ERRORS):
                raise ContractError(Refusal.GATEWAY_UNAVAILABLE) from None
            raise

    def _recover(self, device: Device) -> None:
        db = self._db
        db.executescript("""
            CREATE TABLE IF NOT EXISTS owner (id INTEGER PRIMARY KEY, device TEXT NOT NULL);
            CREATE TABLE IF NOT EXISTS grants (
                dispatch_id TEXT PRIMARY KEY, grant_id TEXT NOT NULL UNIQUE, task TEXT NOT NULL UNIQUE,
                key_id TEXT NOT NULL, key_version INTEGER NOT NULL, revision INTEGER NOT NULL, status TEXT NOT NULL
            );
            CREATE INDEX IF NOT EXISTS versions ON grants(key_id, key_version);
            CREATE INDEX IF NOT EXISTS revisions ON grants(revision);
        """)
        with db:
            identity = json.dumps(device.to_wire())
            db.execute("INSERT OR IGNORE INTO owner VALUES (1, ?)", (identity,))
            if db.execute("SELECT device FROM owner WHERE id=1").fetchone()[0] != identity:
                raise ContractError(Refusal.DEVICE_MISMATCH)
            db.execute("UPDATE grants SET status='interrupted' WHERE status IN ('pending', 'accepted')")

    def previous(self, target: GrantTarget) -> tuple[DispatchStatus, GrantReceipt] | None:
        try:
            row = self._db.execute(
                "SELECT grant_id, task, key_version, status FROM grants WHERE dispatch_id=?", (target.dispatch_id,)
            ).fetchone()
            if row is None:
                if self._db.execute("SELECT 1 FROM grants WHERE grant_id=?", (target.grant_id,)).fetchone():
                    raise ContractError(Refusal.GRANT_CONFLICT)
                return None
            grant_id, task, version, status = row
            if grant_id != target.grant_id:
                raise ContractError(Refusal.DISPATCH_CONFLICT)
            return DispatchStatus(target, task, status, "released"), GrantReceipt(task, grant_id, version, "released")
        except _STORAGE_ERRORS:
            raise ContractError(Refusal.GATEWAY_UNAVAILABLE) from None

    def install(self, grant: Grant) -> None:
        db = self._db
        try:
            if self.previous(grant.target):
                raise ContractError(Refusal.GRANT_CLOSED)
            if db.execute("SELECT 1 FROM grants WHERE task=?", (grant.task,)).fetchone():
                raise ContractError(Refusal.DISPATCH_CONFLICT)
            version, revision = db.execute(
                """SELECT (SELECT MAX(key_version) FROM grants WHERE key_id=?), (SELECT MAX(revision) FROM grants)""",
                (grant.key_id,),
            ).fetchone()
            if (version or 0) > grant.key_version or (revision or 0) > grant.plan.revision:
                raise ContractError(Refusal.STALE_REVISION)
            with db:
                db.execute(
                    "INSERT INTO grants VALUES (?, ?, ?, ?, ?, ?, 'pending')",
                    (
                        grant.dispatch_id,
                        grant.grant_id,
                        grant.task,
                        grant.key_id,
                        grant.key_version,
                        grant.plan.revision,
                    ),
                )
        except _STORAGE_ERRORS:
            raise ContractError(Refusal.GATEWAY_UNAVAILABLE) from None

    def update(self, grant: Grant, status: str) -> None:
        try:
            with self._db:
                self._db.execute("UPDATE grants SET status=? WHERE dispatch_id=?", (status, grant.dispatch_id))
        except _STORAGE_ERRORS:
            # Never keep a key live because recording its release failed.
            _LOG.warning("Model gateway grant status could not be saved. Recovery may report interruption.")

    def close(self) -> None:
        if self._lock is not None:
            try:
                if hasattr(self, "_db"):
                    self._db.close()
            finally:
                os.close(self._lock)
                self._lock = None
