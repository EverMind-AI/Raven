"""SQLite storage for the latest model-facing history window of a session."""

from __future__ import annotations

import json
import os
import sqlite3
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


class _IncompleteLayout(Exception):
    """A readable file whose ``history_window`` table is narrower than this version writes."""


def _check_layout(connection: sqlite3.Connection) -> None:
    """Refuse a table that is missing a column this version reads or writes.

    ``CREATE TABLE IF NOT EXISTS`` leaves an older, narrower table in place, so
    every upsert into it fails while the file itself stays readable. Reading the
    layout first lets both paths take the recovery an unreadable file already
    gets: clear the file and let the next save build the table again.
    """
    columns = {row[1] for row in connection.execute("PRAGMA table_info(history_window)")}
    if columns and not set(_COLUMNS) <= columns:
        missing = sorted(set(_COLUMNS) - columns)
        raise _IncompleteLayout(f"history_window is missing {missing}")


def load(directory: Path, session_key: str, revision: SessionRevision, message_count: int) -> dict[str, Any] | None:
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
    except _IncompleteLayout:
        with suppress(OSError):
            path.unlink()
        logger.warning("Could not read the history window layout for {}", session_key)
    except sqlite3.DatabaseError as error:
        if type(error) is sqlite3.DatabaseError:
            # Not a database SQLite can read at all -- a torn or foreign file --
            # so every load and every save would fail on it. Clearing it lets
            # the next save start a new one; the window is a cache, never the
            # only copy of anything.
            with suppress(OSError):
                path.unlink()
        logger.warning("Could not load the history window for {}", session_key)
    except (OSError, sqlite3.Error, ValueError, RecursionError):
        logger.warning("Could not load the history window for {}", session_key)
    return None


def save(
    directory: Path, session_key: str, revision: SessionRevision, message_count: int, payload: dict[str, Any]
) -> None:
    path = directory / HISTORY_WINDOW_FILENAME
    try:
        encoded = json.dumps(payload, separators=(",", ":"))
        directory.mkdir(parents=True, exist_ok=True)
        try:
            _write(path, session_key, revision, message_count, encoded)
        except sqlite3.DatabaseError as error:
            if type(error) is not sqlite3.DatabaseError:
                raise
            # Not a database SQLite can read at all, so this save and every
            # later one would fail on it. Clearing it starts a new one here,
            # because a builder that already holds its window never loads
            # again to notice.
            with suppress(OSError):
                path.unlink()
            _write(path, session_key, revision, message_count, encoded)
    except (OSError, sqlite3.Error, TypeError, ValueError, RecursionError, _IncompleteLayout):
        logger.warning("Could not save the history window for {}", session_key)


def _write(path: Path, session_key: str, revision: SessionRevision, message_count: int, encoded: str) -> None:
    with suppress(FileExistsError):
        os.close(os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600))
    try:
        _write_rows(path, session_key, revision, message_count, encoded)
    except _IncompleteLayout:
        # A readable file whose table is narrower than this version writes: every
        # upsert would fail on it, and a builder that already holds its window
        # never loads again to notice, so clear it and build the table here.
        with suppress(OSError):
            path.unlink()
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


def _clear_unreadable(path: Path) -> bool:
    """Remove a cache file no reader can use; True only if it is gone."""
    try:
        path.unlink(missing_ok=True)
    except OSError:
        return False
    return True


def discard(directory: Path, session_key: str) -> bool:
    """Delete this session's row, leaving other sessions' rows in the file.

    Returns False when the row cannot be removed (a lock or an I/O error), so
    the caller can report the residue instead of claiming it is gone. The file
    is shared by the conversations of one chat id, so a readable file is never
    unlinked here: a reader of another key may still hold a row in it. A file
    that is not a database at all, or whose table is narrower than this version
    writes, holds no reachable row for any key, so it is cleared the way
    ``load`` and ``save`` already clear it; otherwise a corrupt cache would
    make deletion fail forever.
    """
    path = directory / HISTORY_WINDOW_FILENAME
    if not path.is_file():
        return True
    try:
        with closing(sqlite3.connect(path, timeout=_TIMEOUT)) as connection, connection:
            connection.execute("PRAGMA secure_delete = ON")
            _check_layout(connection)
            connection.execute("DELETE FROM history_window WHERE session_key = ?", (session_key,))
    except _IncompleteLayout:
        logger.warning("Could not discard the incomplete history window for {}", session_key)
        return _clear_unreadable(path)
    except sqlite3.DatabaseError as error:
        if type(error) is not sqlite3.DatabaseError:
            # A lock or another transient failure: the row may still be there,
            # so the session must be kept for a retry.
            logger.warning("Could not discard the history window for {}", session_key)
            return False
        # Not a database SQLite can read at all, so every delete, load and save
        # would fail on it; clearing it is the recovery the other two paths take.
        logger.warning("Could not discard the history window for {}", session_key)
        return _clear_unreadable(path)
    except (OSError, sqlite3.Error):
        logger.warning("Could not discard the history window for {}", session_key)
        return False
    return True
