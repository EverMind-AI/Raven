"""SQLite storage for the latest model-facing history window of a session."""

from __future__ import annotations

import json
import os
import sqlite3
import stat
from contextlib import closing, suppress
from pathlib import Path
from typing import TYPE_CHECKING, Any

from loguru import logger

if TYPE_CHECKING:
    from raven.contracts.context import SessionRevision

HISTORY_WINDOW_FILENAME = "history_window.sqlite"
_VERSION = 1
_TIMEOUT = 0.5
_SCHEMA = """CREATE TABLE IF NOT EXISTS history_window (
    session_key TEXT PRIMARY KEY,
    version INTEGER NOT NULL,
    scope TEXT NOT NULL,
    message_count INTEGER NOT NULL,
    payload TEXT NOT NULL
)"""
_COLUMNS = ("session_key", "version", "scope", "message_count", "payload")
_UNWRITABLE_CODES = frozenset(
    {
        getattr(sqlite3, "SQLITE_READONLY", 8),
        getattr(sqlite3, "SQLITE_FULL", 13),
        getattr(sqlite3, "SQLITE_PERM", 3),
        getattr(sqlite3, "SQLITE_CANTOPEN", 14),
    }
)


class _IncompleteLayoutError(Exception):
    """A readable file whose ``history_window`` table is narrower than this version writes."""


def _check_layout(connection: sqlite3.Connection) -> set[str]:
    """Refuse a table that is missing a column this version reads or writes.

    ``CREATE TABLE IF NOT EXISTS`` leaves an older, narrower table in place, so
    every upsert into it fails while the file itself stays readable. Reading the
    layout first lets both paths take the recovery an unreadable file already
    gets: clear the file and let the next save build the table again. Returns
    the columns found; an empty set means no table exists yet, which a save
    creates and a discard has no row to erase from.
    """
    columns = {row[1] for row in connection.execute("PRAGMA table_info(history_window)")}
    if columns and not set(_COLUMNS) <= columns:
        missing = sorted(set(_COLUMNS) - columns)
        raise _IncompleteLayoutError(f"history_window is missing {missing}")
    return columns


def load(directory: Path, session_key: str, revision: SessionRevision, message_count: int) -> dict[str, Any] | None:
    """Read the window at or under ``message_count`` for this session, if one is stored.

    A file that is not a database, whose table is narrower than this version
    writes, or that no open can reach again is cleared, and the next save
    builds a new one. The file is shared by the conversations of one chat id,
    so clearing it drops every other key's window in that chat; the window is
    a cache, so the cost is a rebuild, never a turn.
    """
    path = directory / HISTORY_WINDOW_FILENAME
    if not path.is_file():
        return None
    uri = path.absolute().as_uri()
    if uri.startswith("file://") and not uri.startswith("file:///"):
        uri = "file:////" + uri[len("file://") :]
    try:
        with closing(sqlite3.connect(f"{uri}?mode=ro", uri=True, timeout=_TIMEOUT)) as connection:
            _check_layout(connection)
            row = connection.execute(
                """SELECT payload FROM history_window
                   WHERE session_key = ? AND version = ? AND scope = ? AND message_count <= ?""",
                (session_key, _VERSION, revision.scope, message_count),
            ).fetchone()
        if row is not None:
            payload = json.loads(row[0])
            return payload if isinstance(payload, dict) else None
    except _IncompleteLayoutError:
        _remove_cache_file(path)
        logger.warning("Could not read the history window layout for {}", session_key)
    except sqlite3.DatabaseError as error:
        if type(error) is sqlite3.DatabaseError or _permanently_unwritable(error):
            # Not a database SQLite can read, or a file no open can reach again:
            # every load and every save would fail on it. Clearing it lets the
            # next save start a new one; the window is a cache, never the only
            # copy of anything.
            _remove_cache_file(path)
        logger.warning("Could not load the history window for {}", session_key)
    except (OSError, sqlite3.Error, TypeError, ValueError, RecursionError):
        # The handler spans the whole block, decoding included, so a programming
        # TypeError degrades to one warning and a cache miss instead of failing
        # the caller. That is deliberate: the window is a cache, and a load must
        # never cost the turn it only accelerates.
        logger.warning("Could not load the history window for {}", session_key)
    return None


def save(
    directory: Path, session_key: str, revision: SessionRevision, message_count: int, payload: dict[str, Any]
) -> None:
    """Write this session's window, replacing an unusable file first.

    A file that is not a database, whose table is narrower than this version
    writes, or that no write can reach again is cleared and built again here,
    because a builder that already holds its window never loads again to notice.
    The file is shared by the conversations of one chat id, so clearing it drops
    every other key's window in that chat too; the window is a cache, so that
    costs a rebuild, never a turn.
    """
    path = directory / HISTORY_WINDOW_FILENAME
    try:
        encoded = json.dumps(payload, separators=(",", ":"))
        directory.mkdir(parents=True, exist_ok=True)
        try:
            _write(path, session_key, revision, message_count, encoded)
        except sqlite3.DatabaseError as error:
            if type(error) is not sqlite3.DatabaseError and not _permanently_unwritable(error):
                raise
            # Not a database SQLite can read, or a file no write can reach again:
            # this save and every later one would fail on it. Clearing it starts
            # a new one here, because a builder that already holds its window
            # never loads again to notice.
            _remove_cache_file(path)
            _write(path, session_key, revision, message_count, encoded)
    except (OSError, sqlite3.Error, TypeError, ValueError, RecursionError, _IncompleteLayoutError):
        logger.warning("Could not save the history window for {}", session_key)


def _create_private_file(path: Path) -> None:
    """Create the cache file owner-only if it is absent, leaving an existing file alone."""
    with suppress(FileExistsError):
        os.close(os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600))


def _write(path: Path, session_key: str, revision: SessionRevision, message_count: int, encoded: str) -> None:
    _create_private_file(path)
    try:
        _write_rows(path, session_key, revision, message_count, encoded)
    except _IncompleteLayoutError:
        # A readable file whose table is narrower than this version writes: every
        # upsert would fail on it, and a builder that already holds its window
        # never loads again to notice, so clear it and build the table here.
        _remove_cache_file(path)
        _create_private_file(path)
        _write_rows(path, session_key, revision, message_count, encoded)


def _write_rows(path: Path, session_key: str, revision: SessionRevision, message_count: int, encoded: str) -> None:
    with closing(sqlite3.connect(path, timeout=_TIMEOUT)) as connection, connection:
        connection.execute("PRAGMA secure_delete = ON")
        connection.execute("BEGIN IMMEDIATE")
        _check_layout(connection)
        connection.execute(_SCHEMA)
        connection.execute(
            """INSERT INTO history_window (session_key, version, scope, message_count, payload)
               VALUES (?, ?, ?, ?, ?)
               ON CONFLICT (session_key) DO UPDATE SET version = excluded.version,
                   scope = excluded.scope, message_count = excluded.message_count, payload = excluded.payload
               WHERE history_window.version <= excluded.version
                 AND (history_window.scope != excluded.scope
                      OR history_window.message_count <= excluded.message_count)""",
            (session_key, _VERSION, revision.scope, message_count, encoded),
        )


def _remove_cache_file(path: Path) -> bool:
    """Remove a disposable cache file, clearing a read-only mode that blocks unlink.

    Windows refuses to unlink a file whose read-only attribute is set
    (WinError 5); an ACL grant does not change that, because the attribute is
    checked separately from the file's permissions. POSIX usually unlinks a
    read-only file from a writable directory, so the chmod below only runs when
    the first unlink failed for another reason; it is a harmless last attempt
    before reporting the file as stuck. A file another handle still holds open
    fails again, as it should: that is a lock, not a permanently unwritable
    cache.
    """
    try:
        path.unlink(missing_ok=True)
        return True
    except OSError:
        pass
    with suppress(OSError):
        os.chmod(path, stat.S_IWRITE | stat.S_IREAD)
    try:
        path.unlink(missing_ok=True)
        return True
    except OSError:
        return False


def _clear_unreadable(path: Path) -> bool:
    """Remove a cache file no reader can use; True only if it is gone."""
    return _remove_cache_file(path)


def _permanently_unwritable(error: sqlite3.Error) -> bool:
    """Whether a failed write cannot succeed again until an operator acts.

    A lock is the other side of this line: the holder is gone in a moment, so
    the row stays and a retry finds it. Read-only, out of space, no permission
    and a file that cannot be opened at all do not pass on their own, and
    treating them as transient leaves a session that can never be deleted.
    ``SQLITE_IOERR`` stays out: it covers failures of the medium itself, where
    the same file may open again on the next attempt, so the retry the caller
    keeps the session for is still meaningful.
    """
    code = getattr(error, "sqlite_errorcode", None)
    return isinstance(code, int) and (code & 0xFF) in _UNWRITABLE_CODES


def discard(directory: Path, session_key: str, *, timeout: float = _TIMEOUT) -> bool:
    """Delete this session's row, leaving other sessions' rows in the file.

    ``timeout`` bounds how long SQLite waits for a writer. A caller on the event
    loop passes zero so a cache lock cannot stall a turn; the row is safe under
    the old revision scope and the next save replaces it.
    Returns False when the row cannot be removed by a lock or an I/O error, so
    the caller can report the residue instead of claiming it is gone. The file
    is shared by the conversations of one chat id, so a readable file with rows
    in it is never unlinked here while it can still be written: a reader of
    another key may still hold one. A file that is not a database at all, that
    has no ``history_window`` table, or whose table is narrower than this
    version writes, holds no reachable row for any key, so it is cleared the
    way an unreadable file already is; otherwise such a cache would make
    deletion fail forever. A file a delete can never be written to -- read-only,
    out of space, no permission -- holds no row any later write can reach
    either, so it takes the same recovery instead of keeping the session alive
    forever.
    """
    path = directory / HISTORY_WINDOW_FILENAME
    if not path.is_file():
        return True
    clear = False
    try:
        with closing(sqlite3.connect(path, timeout=timeout)) as connection, connection:
            connection.execute("PRAGMA secure_delete = ON")
            if not _check_layout(connection):
                # No table means no row for any key -- what an interrupted first
                # write leaves behind. The delete has nothing to erase there, and
                # reporting it as a lock failure would repeat forever, so the file
                # takes an unreadable one's recovery. The unlink waits until this
                # connection closes, because Windows cannot remove an open file.
                clear = True
            else:
                connection.execute("DELETE FROM history_window WHERE session_key = ?", (session_key,))
    except _IncompleteLayoutError:
        # Reported after the unlink, like the tableless branch below: a narrower
        # table no write can extend is not a transient failure.
        if _clear_unreadable(path):
            logger.warning("The history window layout was incomplete for {}; cleared the file", session_key)
            return True
        logger.warning("Could not remove the incomplete history window file for {}", session_key)
        return False
    except sqlite3.DatabaseError as error:
        if type(error) is sqlite3.DatabaseError:
            # Not a database SQLite can read at all, so every delete, load and save
            # would fail on it; clearing it is the recovery the other two paths take.
            if _clear_unreadable(path):
                logger.warning("The history window was not a database for {}; cleared the file", session_key)
                return True
            logger.warning("Could not remove the unreadable history window file for {}", session_key)
            return False
        if not _permanently_unwritable(error):
            # A lock or another transient failure: the row may still be there,
            # so the session must be kept for a retry.
            logger.warning("Could not discard the history window for {}", session_key)
            return False
        # The file is readable but no write to it can land, so one session's
        # undeletable row would block every later delete of any key in it.
        # Reported after the unlink: saying "clearing" first claimed a removal
        # that could still fail, and a kept session has to be visible here.
        if _clear_unreadable(path):
            logger.warning("The history window was unwritable for {}; cleared the file", session_key)
            return True
        logger.warning("Could not remove the unwritable history window file for {}", session_key)
        return False
    except (OSError, sqlite3.Error):
        logger.warning("Could not discard the history window for {}", session_key)
        return False
    if clear:
        # Reported after the unlink: "clearing it" ahead of the attempt claimed a
        # removal that could still fail.
        if _clear_unreadable(path):
            logger.warning("The history window had no table for {}; cleared the file", session_key)
            return True
        logger.warning("Could not remove the tableless history window file for {}", session_key)
        return False
    return True
