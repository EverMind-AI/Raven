"""Where a session's Task Board is kept: one SQLite database in the session's directory.

The board is rows, so a write touches only the groups it changed, and a reader in
another process sees a consistent snapshot without blocking that write. A legacy
``task_board.json`` is imported on the first write and kept on disk as the
pre-migration snapshot; a reader with no database reads that JSON instead. The
schema and that import commit in one transaction, so a reader sees either the JSON
or the complete board, never a half-made one, and two first writers wait for each
other instead of colliding. A JSON file that does not parse reads as an empty board
rather than taking the conversation down with it, and is set aside first, under a
name of its own: the next write would otherwise replace the only copy of it. One
that cannot be opened at all may have nothing wrong with it, so it is left where it
is and the first write is refused rather than shadowing it with an empty board.

Windows refuses to remove a file another handle holds open, so removing the database
and its sidecars goes through the files helper's retry; the database itself does not
need the replace dance a whole-file write did.
"""

from __future__ import annotations

import json
import os
import shutil
import sqlite3
import time
from collections.abc import Iterator
from contextlib import ExitStack, closing, contextmanager
from dataclasses import dataclass
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Any
from uuid import uuid4

from loguru import logger

from raven.agent.task_board import files
from raven.agent.task_board.board import (
    Board,
    GroupRevision,
    Pending,
    ProgressStep,
    TaskGroup,
    TaskLink,
    board_from_dict,
)
from raven.agent.task_board.notes import NOTES_FILENAME

BOARD_DB_FILENAME = "task_board.sqlite"
LEGACY_BOARD_FILENAME = "task_board.json"
EMBEDDINGS_FILENAME = "task_board_embeddings.sqlite"
SCHEMA_VERSION = "1"

# One statement at a time, so the schema can be created inside the transaction
# that imports a legacy board; executescript would commit halfway through.
_SCHEMA_STATEMENTS: tuple[str, ...] = (
    "CREATE TABLE meta (k TEXT PRIMARY KEY, v TEXT NOT NULL)",
    """CREATE TABLE grp (
  id TEXT PRIMARY KEY, title TEXT NOT NULL, summary TEXT NOT NULL,
  status TEXT NOT NULL, created_at INTEGER NOT NULL, updated_at INTEGER NOT NULL
)""",
    """CREATE TABLE step (
  seq INTEGER PRIMARY KEY AUTOINCREMENT, id TEXT NOT NULL UNIQUE,
  group_id TEXT NOT NULL, turn_at TEXT NOT NULL, turn_id TEXT,
  title TEXT NOT NULL, summary TEXT NOT NULL, ord INTEGER NOT NULL
)""",
    """CREATE TABLE q (
  step_id TEXT NOT NULL, ord INTEGER NOT NULL, text TEXT NOT NULL,
  PRIMARY KEY (step_id, ord)
)""",
    """CREATE TABLE link (
  step_id TEXT NOT NULL, ord INTEGER NOT NULL, kind TEXT NOT NULL,
  id TEXT NOT NULL, summary TEXT NOT NULL, PRIMARY KEY (step_id, ord)
)""",
    """CREATE TABLE rev (
  seq INTEGER PRIMARY KEY AUTOINCREMENT, group_id TEXT NOT NULL,
  turn_at TEXT NOT NULL, before TEXT NOT NULL, after TEXT NOT NULL,
  questions TEXT NOT NULL
)""",
    """CREATE TABLE unassigned (
  seq INTEGER PRIMARY KEY AUTOINCREMENT, handle TEXT NOT NULL UNIQUE,
  summary TEXT NOT NULL, turn_at TEXT NOT NULL, turn_id TEXT
)""",
    "CREATE INDEX grp_status ON grp (status, updated_at DESC)",
    "CREATE INDEX step_group ON step (group_id, ord)",
    "CREATE INDEX link_step ON link (step_id, ord)",
    "CREATE INDEX rev_group ON rev (group_id, turn_at)",
)

_OPEN_ATTEMPTS = 5
_OPEN_PAUSE_S = 0.02


@dataclass(frozen=True)
class WriteResult:
    change_seq: int
    upserted: tuple[str, ...]
    removed: tuple[str, ...]
    unassigned_changed: bool
    board_epoch: str | None


@dataclass(frozen=True)
class ScanGroup:
    """One group's header for the page, its step count and the runs its steps placed."""

    id: str
    title: str
    summary: str
    status: str
    created_at: int
    updated_at: int
    events: int
    links: tuple[tuple[str, str], ...]


@dataclass(frozen=True)
class ScanBoard:
    """A session's group headers and the DAG runs they placed, without loading the board."""

    groups: tuple[ScanGroup, ...]
    dag_runs: tuple[str, ...]


class _Uninitialized:
    pass


_READER_STATUSES = ("completed", "idle")
_READ_ERRORS = (sqlite3.Error, ValueError, TypeError, KeyError, IndexError, AttributeError)
_UNINITIALIZED = _Uninitialized()

_SCHEMA_TABLES = frozenset({"meta", "grp", "step", "q", "link", "rev", "unassigned"})


class _UnsupportedSchemaVersionError(ValueError):
    """A ``schema_version`` this build does not know: the database may be a newer board."""


class _ForeignSchemaError(OSError):
    """Tables this build cannot complete: a partial schema, not one of its own."""


def _int_or(value: Any, default: int) -> int:
    try:
        return int(value)
    except (TypeError, ValueError):
        return default


def _aside_name(path: Path) -> Path:
    """A name of its own for a file set aside; two in one millisecond must not land on each other."""
    return path.with_name(f"{path.name}.unreadable-{int(time.time() * 1000)}-{uuid4().hex[:8]}")


def is_foreign_database(exc: BaseException) -> bool:
    """Whether ``exc`` names a database this build must not replace.

    One it cannot open may have nothing wrong with it, and one whose ``schema_version``
    it does not know may be a newer board: neither is this build's to unlink.
    """
    cause = exc.__cause__ if isinstance(exc, OSError) and exc.__cause__ is not None else exc
    return isinstance(cause, (_UnsupportedSchemaVersionError, sqlite3.OperationalError))


def load_board(session_dir: Path) -> Board:
    return load_board_with_seq(session_dir)[0]


def load_board_with_seq(session_dir: Path) -> tuple[Board, int]:
    board, change_seq, _ = load_board_snapshot(session_dir)
    return board, change_seq


def load_board_snapshot(session_dir: Path) -> tuple[Board, int, str | None]:
    """Read the board and its sequence and database identity from one snapshot."""
    directory = Path(session_dir)
    path = directory / BOARD_DB_FILENAME
    if path.is_file():
        try:
            loaded = _read_board(path)
        except _READ_ERRORS as exc:
            raise OSError(f"task board database could not be read: {exc}") from exc
        if not isinstance(loaded, _Uninitialized):
            return loaded
    return _load_legacy(directory), 0, None


def _read_database_stamp(path: Path) -> tuple[str, int] | None:
    """Read the database identity and sequence, or None before initialization."""
    try:
        with _read_connection(path) as connection:
            connection.execute("BEGIN")
            if not _has_schema(connection):
                return None
            epoch = _board_epoch(connection)
            return (f"db:{epoch}" if epoch else "db", _change_seq(connection))
    except (OSError, sqlite3.Error, ValueError, TypeError) as exc:
        logger.warning("Task board {} could not be stamped; reading it as unchanged: {}", path, exc)
        return "db", 0


def read_change_seq(session_dir: Path) -> int:
    path = Path(session_dir) / BOARD_DB_FILENAME
    if not path.is_file():
        return 0
    stamp = _read_database_stamp(path)
    return stamp[1] if stamp is not None else 0


def save_board(session_dir: Path, board: Board, *, previous: Board | None = None, start_seq: int = 0) -> WriteResult:
    """Write the board; ``start_seq`` is where ``change_seq`` begins in a database
    this call creates.

    A caller replacing a damaged database can carry over its last readable sequence.
    The new database identity lets clients recognize the replacement either way.
    """
    directory = Path(session_dir)
    try:
        # Only a caller recreating a database names where the counter starts, so
        # the ordinary write keeps the two-argument call it has always made.
        connection = _open_writer(directory, start_seq=start_seq) if start_seq else _open_writer(directory)
    except (sqlite3.Error, ValueError, TypeError) as exc:
        raise OSError(f"task board database could not be opened: {exc}") from exc
    try:
        try:
            connection.execute("BEGIN IMMEDIATE")
            try:
                # The opener imports legacy data before this transaction. A
                # competing writer may have committed since we loaded previous.
                stored_ids = tuple(row["id"] for row in connection.execute("SELECT id FROM grp ORDER BY rowid"))
                # A previous that no longer names what the database holds was read before
                # another writer committed: writing its delta would leave the database
                # and the announced change disagreeing.
                stale = previous is not None and {group.id for group in previous.groups} != set(stored_ids)
                if (
                    previous is None
                    or stale
                    or connection.execute("SELECT 1 FROM meta WHERE k = 'board_version'").fetchone() is None
                ):
                    _write_all(connection, board)
                    upserted = tuple(group.id for group in board.groups)
                    current = {group.id for group in board.groups}
                    removed = tuple(group_id for group_id in stored_ids if group_id not in current)
                    unassigned_changed = previous is None or stale or board.unassigned != previous.unassigned
                else:
                    upserted, removed, unassigned_changed = _write_changed(connection, board, previous)
                change_seq = _bump(connection)
                epoch = _board_epoch(connection)
                connection.commit()
            except BaseException:
                connection.rollback()
                raise
        except (sqlite3.Error, ValueError, TypeError) as exc:
            raise OSError(f"task board database could not be written: {exc}") from exc
    finally:
        connection.close()
    return WriteResult(change_seq, upserted, removed, unassigned_changed, epoch)


def ignore_question_with_group(
    session_dir: Path, group_id: str, step_id: str, question: str, *, now_ms: int
) -> tuple[WriteResult, TaskGroup | None]:
    """Set one question aside in one transaction and return the updated group when changed."""
    directory = Path(session_dir)
    try:
        connection = _open_writer(directory)
    except (sqlite3.Error, ValueError, TypeError) as exc:
        raise OSError(f"task board database could not be opened: {exc}") from exc
    try:
        try:
            connection.execute("BEGIN IMMEDIATE")
            try:
                group = connection.execute("SELECT status FROM grp WHERE id = ?", (group_id,)).fetchone()
                if group is None:
                    raise KeyError(group_id)
                step = connection.execute(
                    "SELECT 1 FROM step WHERE id = ? AND group_id = ?", (step_id, group_id)
                ).fetchone()
                if step is None:
                    raise KeyError(step_id)
                questions = [
                    row["text"]
                    for row in connection.execute("SELECT text FROM q WHERE step_id = ? ORDER BY ord", (step_id,))
                ]
                if question not in questions:
                    change_seq = _change_seq(connection)
                    epoch = _board_epoch(connection)
                    connection.rollback()
                    return WriteResult(change_seq, (), (), False, epoch), None
                kept = list(questions)
                del kept[kept.index(question)]
                connection.execute("DELETE FROM q WHERE step_id = ?", (step_id,))
                connection.executemany(
                    "INSERT INTO q (step_id, ord, text) VALUES (?, ?, ?)",
                    [(step_id, position, text) for position, text in enumerate(kept)],
                )
                latest = connection.execute(
                    "SELECT id FROM step WHERE group_id = ? ORDER BY ord DESC LIMIT 1", (group_id,)
                ).fetchone()
                still_asking = (
                    latest is not None
                    and connection.execute("SELECT 1 FROM q WHERE step_id = ? LIMIT 1", (latest["id"],)).fetchone()
                    is not None
                )
                if group["status"] == "needs_you" and not still_asking:
                    connection.execute(
                        "UPDATE grp SET status = 'idle', updated_at = ? WHERE id = ?", (now_ms, group_id)
                    )
                else:
                    connection.execute("UPDATE grp SET updated_at = ? WHERE id = ?", (now_ms, group_id))
                change_seq = _bump(connection)
                epoch = _board_epoch(connection)
                try:
                    updated = _read_group_on(connection, group_id)
                except _READ_ERRORS as exc:
                    raise OSError(f"task board database could not be read: {exc}") from exc
                connection.commit()
            except BaseException:
                connection.rollback()
                raise
        except (sqlite3.Error, ValueError, TypeError) as exc:
            raise OSError(f"task board database could not be written: {exc}") from exc
    finally:
        connection.close()
    return WriteResult(change_seq, (group_id,), (), False, epoch), updated


def ignore_question(session_dir: Path, group_id: str, step_id: str, question: str, *, now_ms: int) -> WriteResult:
    """Set one question aside the way ``board.ignore_question`` does, as a targeted write.

    ``KeyError`` for a group or step the board does not hold. A question the step no longer
    lists is not a write: the rows stay and ``change_seq`` does not move.
    """
    return ignore_question_with_group(session_dir, group_id, step_id, question, now_ms=now_ms)[0]


def set_group_status_with_group(
    session_dir: Path, group_id: str, status: str, *, now_ms: int
) -> tuple[WriteResult, TaskGroup, str]:
    """Set one group's status in one transaction and return ``(result, updated_group, prior_status)``."""
    if status not in _READER_STATUSES:
        raise ValueError(f"a group can only be marked completed or reopened, not {status!r}")
    directory = Path(session_dir)
    try:
        connection = _open_writer(directory)
    except (sqlite3.Error, ValueError, TypeError) as exc:
        raise OSError(f"task board database could not be opened: {exc}") from exc
    try:
        try:
            connection.execute("BEGIN IMMEDIATE")
            try:
                row = connection.execute("SELECT status FROM grp WHERE id = ?", (group_id,)).fetchone()
                if row is None:
                    raise KeyError(group_id)
                prior_status = str(row["status"])
                connection.execute("UPDATE grp SET status = ?, updated_at = ? WHERE id = ?", (status, now_ms, group_id))
                change_seq = _bump(connection)
                epoch = _board_epoch(connection)
                try:
                    updated = _read_group_on(connection, group_id)
                except _READ_ERRORS as exc:
                    raise OSError(f"task board database could not be read: {exc}") from exc
                if updated is None:
                    raise KeyError(group_id)
                connection.commit()
            except BaseException:
                connection.rollback()
                raise
        except (sqlite3.Error, ValueError, TypeError) as exc:
            raise OSError(f"task board database could not be written: {exc}") from exc
    finally:
        connection.close()
    return WriteResult(change_seq, (group_id,), (), False, epoch), updated, prior_status


def set_group_status(session_dir: Path, group_id: str, status: str, *, now_ms: int) -> WriteResult:
    """Set one group's status as the reader can, completed or idle; ``KeyError`` for an unknown group."""
    return set_group_status_with_group(session_dir, group_id, status, now_ms=now_ms)[0]


def load_group(session_dir: Path, group_id: str) -> TaskGroup | None:
    """One group of the board, read in place; ``None`` for a group the board does not hold."""
    directory = Path(session_dir)
    path = directory / BOARD_DB_FILENAME
    if path.is_file():
        try:
            loaded = _read_group(path, group_id)
        except _READ_ERRORS as exc:
            raise OSError(f"task board database could not be read: {exc}") from exc
        if not isinstance(loaded, _Uninitialized):
            return loaded
    return next((group for group in _load_legacy(directory).groups if group.id == group_id), None)


def scan_board(session_dir: Path) -> ScanBoard | None:
    """Every group's header and links, and the DAG runs they placed; ``None`` for an empty board."""
    directory = Path(session_dir)
    path = directory / BOARD_DB_FILENAME
    if path.is_file():
        try:
            loaded = _read_scan(path)
        except _READ_ERRORS as exc:
            raise OSError(f"task board database could not be read: {exc}") from exc
        if not isinstance(loaded, _Uninitialized):
            return loaded
    return _board_scan(_load_legacy(directory))


def board_stamp(session_dir: Path) -> tuple[str, int]:
    """The database's identity and sequence, or the legacy JSON's mtime.

    It never creates a board: ``("none", 0)`` when there is neither.
    """
    directory = Path(session_dir)
    path = directory / BOARD_DB_FILENAME
    if path.is_file():
        stamp = _read_database_stamp(path)
        if stamp is not None:
            return stamp
    try:
        return "json", (directory / LEGACY_BOARD_FILENAME).stat().st_mtime_ns
    except OSError:
        return "none", 0


def _readonly_uri(uri: str) -> str:
    """Move a UNC authority into the path, where SQLite reads it as a Windows share."""
    if uri.startswith("file://") and not uri.startswith("file:///"):
        return "file:////" + uri[len("file://") :]
    return uri


def _connect_ro(path: Path) -> sqlite3.Connection:
    uri = _readonly_uri(Path(path).resolve().as_uri())
    connection = sqlite3.connect(f"{uri}?mode=ro", uri=True, timeout=5.0)
    connection.row_factory = sqlite3.Row
    return connection


def _file_stamp(path: Path) -> tuple[int, int, int, int, int] | None:
    try:
        info = path.stat()
    except FileNotFoundError:
        return None
    return info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns


@contextmanager
def _read_connection(path: Path) -> Iterator[sqlite3.Connection]:
    path = path.resolve()
    with ExitStack() as stack:
        try:
            connection = stack.enter_context(closing(_connect_ro(path)))
            connection.execute("PRAGMA schema_version").fetchone()
        except sqlite3.Error as exc:
            code = getattr(exc, "sqlite_errorcode", None)
            if code not in (sqlite3.SQLITE_READONLY_DIRECTORY, sqlite3.SQLITE_READONLY_CANTLOCK) and not (
                code in (sqlite3.SQLITE_READONLY, sqlite3.SQLITE_CANTOPEN) and not os.access(path.parent, os.W_OK)
            ):
                raise
        else:
            yield connection
            return

    # Read-only archives may have no WAL index. Rebuild it on a private copy,
    # retaining any WAL frames and rejecting a source that moved during copying.
    wal = path.with_name(f"{path.name}-wal")
    before = _file_stamp(path), _file_stamp(wal)
    with TemporaryDirectory(prefix="raven-task-board-") as tmp:
        copy = Path(tmp) / path.name
        shutil.copyfile(path, copy)
        if before[1] is not None:
            shutil.copyfile(wal, copy.with_name(wal.name))
        if before != (_file_stamp(path), _file_stamp(wal)):
            raise OSError(f"task board database changed while copying {path}")
        with closing(_connect_ro(copy)) as connection:
            yield connection


def _unusable_as_a_database(exc: BaseException) -> bool:
    """Whether SQLite read the file as no database at all, rather than could not read it.

    ``file is not a database`` and ``database disk image is malformed`` name the
    content, so there is nothing to lose by setting the file aside. A file the
    process may not open -- permissions, a directory in its place -- reports
    ``OperationalError`` and may have nothing wrong with it, so it is left alone.
    """
    if isinstance(exc, sqlite3.OperationalError):
        return False
    if not isinstance(exc, sqlite3.DatabaseError):
        return False
    message = str(exc).lower()
    return "not a database" in message or "malformed" in message


def _set_aside(directory: Path) -> bool:
    """Move a database SQLite reads as none under a name of its own, and say whether it went.

    ``False`` when the database itself stays where it is: a read-only filesystem,
    a handle another program holds, a scanner between us and the file. The write
    is refused then, as a legacy board that cannot be opened is, rather than
    opening the same file again.
    """
    path = directory / BOARD_DB_FILENAME
    aside = _aside_name(path)
    try:
        files.move(path, aside)
    except OSError as exc:
        logger.warning("Task board {} could not be set aside: {}", path, exc)
        return False
    for suffix in ("-wal", "-shm"):
        sidecar = directory / f"{BOARD_DB_FILENAME}{suffix}"
        if sidecar.is_file():
            try:
                files.move(sidecar, aside.with_name(f"{aside.name}{suffix}"))
            except OSError as exc:
                logger.warning("Task board {} could not be set aside: {}", sidecar, exc)
    return True


def set_aside_unusable(session_dir: Path, exc: BaseException) -> bool:
    """Set aside ``task_board.sqlite`` when ``exc`` shows SQLite could not read it as a database."""
    cause = exc.__cause__ if isinstance(exc, OSError) and exc.__cause__ is not None else exc
    if not _unusable_as_a_database(cause):
        return False
    return _set_aside(Path(session_dir))


def _open_writer(session_dir: Path, *, start_seq: int = 0, import_legacy: bool = True) -> sqlite3.Connection:
    directory = Path(session_dir)
    directory.mkdir(parents=True, exist_ok=True)
    existed = (directory / BOARD_DB_FILENAME).is_file()
    for attempt in range(_OPEN_ATTEMPTS):
        connection = sqlite3.connect(directory / BOARD_DB_FILENAME, timeout=5.0, isolation_level=None)
        connection.row_factory = sqlite3.Row
        try:
            # The schema is created once per open, so where the counter starts is
            # named only by a caller recreating the database.
            if start_seq or not import_legacy:
                _prepare_writer(connection, directory, start_seq=start_seq, import_legacy=import_legacy)
            else:
                _prepare_writer(connection, directory)
            return connection
        except sqlite3.OperationalError as exc:
            connection.close()
            # Two first openers race the WAL switch; the loser waits out the
            # winner's transaction and starts again.
            locked = "locked" in str(exc).lower() or "busy" in str(exc).lower()
            if not locked or attempt == _OPEN_ATTEMPTS - 1:
                raise
            time.sleep(_OPEN_PAUSE_S)
        except BaseException as exc:
            connection.close()
            # A failed initialization leaves no committed schema. A retry can
            # use the file, and another writer may already be initializing it.
            if existed and (_unusable_as_a_database(exc) or isinstance(exc, _ForeignSchemaError)):
                # A file SQLite reads as no database has nothing to lose by being
                # set aside, and a board that could never be written again is
                # worse than one that starts over with the file kept by hand.
                # One that will not move is left where it is and the write is
                # refused: opening it again would meet the same file.
                if not _set_aside(directory):
                    raise
                logger.warning("Task board {} is no database ({}); set aside and starting over", directory, exc)
                # Skip the stale legacy snapshot on rebuild so save_board writes
                # the caller's full board instead of delta-merging against it.
                return _open_writer(session_dir, start_seq=start_seq, import_legacy=False)
            raise
    raise AssertionError("unreachable")


def _prepare_writer(
    connection: sqlite3.Connection, directory: Path, *, start_seq: int = 0, import_legacy: bool = True
) -> None:
    connection.execute("PRAGMA journal_mode=WAL")
    connection.execute("PRAGMA synchronous=NORMAL")
    connection.execute("PRAGMA busy_timeout=5000")
    if _ready(connection, directory):
        _restart_an_unreadable_counter(connection)
        return
    # The schema and the legacy import commit together: a reader during them
    # sees no database (and reads the JSON), never an empty one at seq 0, and a
    # second opener waits here rather than failing on a table that already exists.
    connection.execute("BEGIN IMMEDIATE")
    try:
        if not _has_schema(connection):
            if connection.execute("SELECT 1 FROM sqlite_master WHERE type = 'table' LIMIT 1").fetchone():
                # Created by something that did not finish, or by a build whose tables
                # this one cannot complete: adopting it would write into a schema it
                # does not know.
                raise _ForeignSchemaError("task board database holds a schema this build cannot complete")
            for statement in _SCHEMA_STATEMENTS:
                connection.execute(statement)
            _set_meta(connection, "schema_version", SCHEMA_VERSION)
            _set_meta(connection, "change_seq", str(start_seq))
            _set_meta(connection, "board_epoch", uuid4().hex)
        if import_legacy:
            _import_legacy_once(connection, directory)
        elif (directory / LEGACY_BOARD_FILENAME).is_file():
            _set_meta(connection, "imported", "1")
        connection.commit()
    except BaseException:
        connection.rollback()
        raise


def _ready(connection: sqlite3.Connection, directory: Path) -> bool:
    """Whether the database is already complete: no schema or import to add."""
    if not _has_schema(connection):
        return False
    legacy = Path(directory) / LEGACY_BOARD_FILENAME
    if not legacy.is_file():
        return True
    if connection.execute("SELECT 1 FROM meta WHERE k = 'imported'").fetchone() is not None:
        return True
    return connection.execute("SELECT 1 FROM grp LIMIT 1").fetchone() is not None


def _has_schema(connection: sqlite3.Connection) -> bool:
    table = connection.execute("SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'meta'").fetchone()
    if table is None:
        return False
    row = connection.execute("SELECT v FROM meta WHERE k = 'schema_version'").fetchone()
    if row is None:
        return False
    if row["v"] != SCHEMA_VERSION:
        raise _UnsupportedSchemaVersionError(f"unsupported task board schema_version: {row['v']!r}")
    return _SCHEMA_TABLES <= {
        row["name"] for row in connection.execute("SELECT name FROM sqlite_master WHERE type = 'table'")
    }


def _dedupe_legacy(board: Board) -> Board:
    """Keep the first occurrence of duplicate group ids, step ids, and pending handles."""
    seen_groups: set[str] = set()
    seen_steps: set[str] = set()
    groups: list[TaskGroup] = []
    for group in board.groups:
        if group.id in seen_groups:
            continue
        seen_groups.add(group.id)
        steps: list[ProgressStep] = []
        for step in group.steps:
            if step.id in seen_steps:
                continue
            seen_steps.add(step.id)
            steps.append(step)
        groups.append(
            TaskGroup(
                group.id,
                group.title,
                group.summary,
                group.status,
                group.created_at,
                group.updated_at,
                steps,
                group.revisions,
            )
        )
    seen_handles: set[str] = set()
    unassigned: list[Pending] = []
    for pending in board.unassigned:
        if pending.handle in seen_handles:
            continue
        seen_handles.add(pending.handle)
        unassigned.append(pending)
    return Board(groups, unassigned, version=board.version)


def _import_legacy_once(connection: sqlite3.Connection, session_dir: Path) -> None:
    """Import the legacy board inside the caller's write transaction, or refuse.

    A file that cannot be opened is left where it is and the write is refused:
    importing an empty board over it would shadow it for every later read.
    """
    legacy = Path(session_dir) / LEGACY_BOARD_FILENAME
    if not legacy.is_file():
        return
    if connection.execute("SELECT 1 FROM meta WHERE k = 'imported'").fetchone() is not None:
        return
    if connection.execute("SELECT 1 FROM grp LIMIT 1").fetchone() is not None:
        return
    board = _read_legacy(session_dir)
    if board is None:
        if legacy.is_file():
            raise OSError(f"legacy task board {legacy} could not be read; the board is left untouched")
        return
    _insert_board(connection, _dedupe_legacy(board))
    _set_meta(connection, "imported", "1")


def _write_all(connection: sqlite3.Connection, board: Board) -> None:
    for table in ("q", "link", "step", "rev", "grp", "unassigned"):
        connection.execute(f"DELETE FROM {table}")
    _insert_board(connection, board)


def _insert_board(connection: sqlite3.Connection, board: Board) -> None:
    for group in board.groups:
        _insert_group(connection, group)
    connection.executemany(
        "INSERT INTO unassigned (handle, summary, turn_at, turn_id) VALUES (?, ?, ?, ?)",
        [(pending.handle, pending.summary, pending.turn_at, pending.turn_id) for pending in board.unassigned],
    )
    _set_meta(connection, "board_version", str(board.version))


def _write_changed(
    connection: sqlite3.Connection, board: Board, previous: Board
) -> tuple[tuple[str, ...], tuple[str, ...], bool]:
    before = {group.id: group for group in previous.groups}
    current = {group.id for group in board.groups}
    dirty = [group for group in board.groups if group.id not in before or _dirty(group, before[group.id])]
    removed = tuple(group.id for group in previous.groups if group.id not in current)
    rowids = {row["id"]: row["rowid"] for row in connection.execute("SELECT rowid, id FROM grp")}
    for group_id in removed:
        _delete_group(connection, group_id)
    for group in dirty:
        _delete_group(connection, group.id)
    for group in dirty:
        _insert_group(connection, group, rowid=rowids.get(group.id))
    unassigned_changed = board.unassigned != previous.unassigned
    if unassigned_changed:
        connection.execute("DELETE FROM unassigned")
        connection.executemany(
            "INSERT INTO unassigned (handle, summary, turn_at, turn_id) VALUES (?, ?, ?, ?)",
            [(pending.handle, pending.summary, pending.turn_at, pending.turn_id) for pending in board.unassigned],
        )
    if board.version != previous.version:
        _set_meta(connection, "board_version", str(board.version))
    return tuple(group.id for group in dirty), removed, unassigned_changed


def _dirty(group: TaskGroup, previous: TaskGroup) -> bool:
    """Whether the group differs from what the board holds, field for field.

    The dataclasses compare by value, so the two lists cover their elements'
    every field; a field these do not compare is a field whose change stays off disk.
    """
    return not (
        group.id == previous.id
        and group.title == previous.title
        and group.summary == previous.summary
        and group.status == previous.status
        and group.created_at == previous.created_at
        and group.updated_at == previous.updated_at
        and group.steps == previous.steps
        and group.revisions == previous.revisions
    )


def _insert_group(connection: sqlite3.Connection, group: TaskGroup, *, rowid: int | None = None) -> None:
    if rowid is None:
        connection.execute(
            "INSERT INTO grp (id, title, summary, status, created_at, updated_at) VALUES (?, ?, ?, ?, ?, ?)",
            (group.id, group.title, group.summary, group.status, group.created_at, group.updated_at),
        )
    else:
        connection.execute(
            "INSERT INTO grp (rowid, id, title, summary, status, created_at, updated_at) VALUES (?, ?, ?, ?, ?, ?, ?)",
            (rowid, group.id, group.title, group.summary, group.status, group.created_at, group.updated_at),
        )
    for position, step in enumerate(group.steps):
        connection.execute(
            "INSERT INTO step (id, group_id, turn_at, turn_id, title, summary, ord) VALUES (?, ?, ?, ?, ?, ?, ?)",
            (step.id, group.id, step.turn_at, step.turn_id, step.title, step.summary, position),
        )
        connection.executemany(
            "INSERT INTO q (step_id, ord, text) VALUES (?, ?, ?)",
            [(step.id, index, question) for index, question in enumerate(step.questions)],
        )
        connection.executemany(
            "INSERT INTO link (step_id, ord, kind, id, summary) VALUES (?, ?, ?, ?, ?)",
            [(step.id, index, task.kind, task.id, task.summary) for index, task in enumerate(step.tasks)],
        )
    for revision in group.revisions:
        connection.execute(
            "INSERT INTO rev (group_id, turn_at, before, after, questions) VALUES (?, ?, ?, ?, ?)",
            (
                group.id,
                revision.turn_at,
                json.dumps(revision.before, ensure_ascii=False),
                json.dumps(revision.after, ensure_ascii=False),
                json.dumps(
                    {step_id: [list(was), list(now)] for step_id, (was, now) in revision.questions.items()},
                    ensure_ascii=False,
                ),
            ),
        )


def _delete_group(connection: sqlite3.Connection, group_id: str) -> None:
    connection.execute("DELETE FROM q WHERE step_id IN (SELECT id FROM step WHERE group_id = ?)", (group_id,))
    connection.execute("DELETE FROM link WHERE step_id IN (SELECT id FROM step WHERE group_id = ?)", (group_id,))
    connection.execute("DELETE FROM step WHERE group_id = ?", (group_id,))
    connection.execute("DELETE FROM rev WHERE group_id = ?", (group_id,))
    connection.execute("DELETE FROM grp WHERE id = ?", (group_id,))


def _set_meta(connection: sqlite3.Connection, key: str, value: str) -> None:
    connection.execute("INSERT OR REPLACE INTO meta (k, v) VALUES (?, ?)", (key, value))


def _change_seq(connection: sqlite3.Connection) -> int:
    row = connection.execute("SELECT v FROM meta WHERE k = 'change_seq'").fetchone()
    return _int_or(row["v"], 0) if row is not None else 0


def _restart_an_unreadable_counter(connection: sqlite3.Connection) -> None:
    """A change_seq that is not a number, or is missing, starts over under a new
    identity, so a client that read the old sequence resyncs instead of ignoring
    every later delta."""
    row = connection.execute("SELECT v FROM meta WHERE k = 'change_seq'").fetchone()
    if row is not None and _int_or(row["v"], -1) >= 0:
        return
    connection.execute("BEGIN IMMEDIATE")
    try:
        _set_meta(connection, "change_seq", "0")
        _set_meta(connection, "board_epoch", uuid4().hex)
        connection.commit()
    except BaseException:
        connection.rollback()
        raise


def _board_epoch(connection: sqlite3.Connection) -> str | None:
    row = connection.execute("SELECT v FROM meta WHERE k = 'board_epoch'").fetchone()
    return row["v"] if row is not None else None


def _bump(connection: sqlite3.Connection) -> int:
    change_seq = _change_seq(connection) + 1
    _set_meta(connection, "change_seq", str(change_seq))
    return change_seq


def _read_board(path: Path) -> tuple[Board, int, str | None] | _Uninitialized:
    with _read_connection(path) as connection:
        # One read transaction, so every table and change_seq come from one commit;
        # without it each SELECT gets its own snapshot and a write in between shows.
        connection.execute("BEGIN")
        if not _has_schema(connection):
            return _UNINITIALIZED
        meta = {row["k"]: row["v"] for row in connection.execute("SELECT k, v FROM meta")}
        change_seq = _int_or(meta.get("change_seq"), 0)
        groups = [
            TaskGroup(
                row["id"],
                row["title"],
                row["summary"],
                row["status"],
                row["created_at"],
                row["updated_at"],
            )
            for row in connection.execute(
                "SELECT id, title, summary, status, created_at, updated_at FROM grp ORDER BY rowid"
            )
        ]
        steps = list(
            connection.execute("SELECT id, group_id, turn_at, turn_id, title, summary FROM step ORDER BY group_id, ord")
        )
        questions: dict[str, list[str]] = {}
        for row in connection.execute("SELECT step_id, text FROM q ORDER BY step_id, ord"):
            questions.setdefault(row["step_id"], []).append(row["text"])
        tasks: dict[str, list[TaskLink]] = {}
        for row in connection.execute("SELECT step_id, kind, id, summary FROM link ORDER BY step_id, ord"):
            tasks.setdefault(row["step_id"], []).append(TaskLink(row["kind"], row["id"], row["summary"]))
        revisions: dict[str, list[GroupRevision]] = {}
        for row in connection.execute("SELECT group_id, turn_at, before, after, questions FROM rev ORDER BY seq"):
            revision = _revision_or_none(row)
            if revision is not None:
                revisions.setdefault(row["group_id"], []).append(revision)
        by_id = {group.id: group for group in groups}
        for row in steps:
            group = by_id.get(row["group_id"])
            if group is None:
                # A step of no group is left out, as its questions and links already are.
                logger.warning("Task board {} holds step {} of no group; left out", path, row["id"])
                continue
            group.steps.append(
                ProgressStep(
                    row["id"],
                    row["turn_at"],
                    row["turn_id"],
                    row["title"],
                    row["summary"],
                    tasks.get(row["id"], []),
                    questions.get(row["id"], []),
                )
            )
        for group in groups:
            group.revisions = revisions.get(group.id, [])
        unassigned = [
            Pending(row["handle"], row["summary"], row["turn_at"], row["turn_id"])
            for row in connection.execute("SELECT handle, summary, turn_at, turn_id FROM unassigned ORDER BY seq")
        ]
    return Board(groups, unassigned, version=_int_or(meta.get("board_version"), 1)), change_seq, meta.get("board_epoch")


def _revision_or_none(row: sqlite3.Row) -> GroupRevision | None:
    """The revision this row holds, or None for one that does not parse: the board stays
    readable and the damaged row is left out."""
    try:
        return _revision(row)
    except (ValueError, TypeError, KeyError, IndexError, AttributeError) as exc:
        logger.warning("Task board holds a revision of {} that does not parse ({}); left out", row["turn_at"], exc)
        return None


def _revision(row: sqlite3.Row) -> GroupRevision:
    return GroupRevision(
        row["turn_at"],
        json.loads(row["before"]),
        json.loads(row["after"]),
        {str(step_id): (list(change[0]), list(change[1])) for step_id, change in json.loads(row["questions"]).items()},
    )


def _read_group_on(connection: sqlite3.Connection, group_id: str) -> TaskGroup | None:
    row = connection.execute(
        "SELECT id, title, summary, status, created_at, updated_at FROM grp WHERE id = ?", (group_id,)
    ).fetchone()
    if row is None:
        return None
    group = TaskGroup(row["id"], row["title"], row["summary"], row["status"], row["created_at"], row["updated_at"])
    questions: dict[str, list[str]] = {}
    for question in connection.execute(
        "SELECT q.step_id, q.text FROM q JOIN step ON step.id = q.step_id"
        " WHERE step.group_id = ? ORDER BY q.step_id, q.ord",
        (group_id,),
    ):
        questions.setdefault(question["step_id"], []).append(question["text"])
    tasks: dict[str, list[TaskLink]] = {}
    for link in connection.execute(
        "SELECT link.step_id, link.kind, link.id, link.summary FROM link JOIN step ON step.id = link.step_id"
        " WHERE step.group_id = ? ORDER BY link.step_id, link.ord",
        (group_id,),
    ):
        tasks.setdefault(link["step_id"], []).append(TaskLink(link["kind"], link["id"], link["summary"]))
    for step in connection.execute(
        "SELECT id, turn_at, turn_id, title, summary FROM step WHERE group_id = ? ORDER BY ord", (group_id,)
    ):
        group.steps.append(
            ProgressStep(
                step["id"],
                step["turn_at"],
                step["turn_id"],
                step["title"],
                step["summary"],
                tasks.get(step["id"], []),
                questions.get(step["id"], []),
            )
        )
    group.revisions = [
        parsed
        for parsed in (
            _revision_or_none(revision)
            for revision in connection.execute(
                "SELECT turn_at, before, after, questions FROM rev WHERE group_id = ? ORDER BY seq", (group_id,)
            )
        )
        if parsed is not None
    ]
    return group


def _read_group(path: Path, group_id: str) -> TaskGroup | None | _Uninitialized:
    with _read_connection(path) as connection:
        # One read transaction: a group, its steps and its revisions come from one commit.
        connection.execute("BEGIN")
        if not _has_schema(connection):
            return _UNINITIALIZED
        return _read_group_on(connection, group_id)


def _read_scan(path: Path) -> ScanBoard | None | _Uninitialized:
    with _read_connection(path) as connection:
        # One read transaction: the headers, their counts and their links come from one commit.
        connection.execute("BEGIN")
        if not _has_schema(connection):
            return _UNINITIALIZED
        headers = list(
            connection.execute("SELECT id, title, summary, status, created_at, updated_at FROM grp ORDER BY rowid")
        )
        if not headers:
            return None
        events = {
            row["group_id"]: row["n"]
            for row in connection.execute("SELECT group_id, COUNT(*) AS n FROM step GROUP BY group_id")
        }
        links: dict[str, list[tuple[str, str]]] = {}
        seen: dict[str, set[tuple[str, str]]] = {}
        for row in connection.execute(
            "SELECT step.group_id, link.kind, link.id FROM step JOIN link ON link.step_id = step.id"
            " ORDER BY step.group_id, step.ord, link.ord"
        ):
            pair = (row["kind"], row["id"])
            if pair not in seen.setdefault(row["group_id"], set()):
                seen[row["group_id"]].add(pair)
                links.setdefault(row["group_id"], []).append(pair)
        dag_runs = tuple(
            sorted(row["id"] for row in connection.execute("SELECT DISTINCT id FROM link WHERE kind = 'dag'"))
        )
        groups = tuple(
            ScanGroup(
                row["id"],
                row["title"],
                row["summary"],
                row["status"],
                row["created_at"],
                row["updated_at"],
                events.get(row["id"], 0),
                tuple(links.get(row["id"], ())),
            )
            for row in headers
        )
    return ScanBoard(groups, dag_runs)


def _board_scan(board: Board) -> ScanBoard | None:
    if not board.groups:
        return None
    groups = []
    dag_runs: set[str] = set()
    for group in board.groups:
        links: list[tuple[str, str]] = []
        for step in group.steps:
            for task in step.tasks:
                pair = (task.kind, task.id)
                if pair not in links:
                    links.append(pair)
                if task.kind == "dag":
                    dag_runs.add(task.id)
        groups.append(
            ScanGroup(
                group.id,
                group.title,
                group.summary,
                group.status,
                group.created_at,
                group.updated_at,
                len(group.steps),
                tuple(links),
            )
        )
    return ScanBoard(tuple(groups), tuple(sorted(dag_runs)))


def _read_legacy(session_dir: Path) -> Board | None:
    """The legacy board, or ``None`` when its file is missing or could not be opened.

    A file that does not parse is set aside and answers an empty board; one that
    cannot be opened at all may have nothing wrong with it, and is left for the
    caller to decide, so the two do not answer the same.
    """
    path = Path(session_dir) / LEGACY_BOARD_FILENAME
    try:
        data = json.loads(files.read_text(path))
        if not isinstance(data, dict):
            raise ValueError("not a JSON object")
        return board_from_dict(data)
    except FileNotFoundError:
        return None
    except OSError as exc:
        logger.warning("Task board {} could not be read: {}", path, exc)
        return None
    except (ValueError, TypeError, KeyError, AttributeError) as exc:
        aside = _aside_name(path)
        try:
            files.move(path, aside)
        except OSError as moving:
            logger.warning("Task board {} is unreadable ({}) and could not be set aside: {}", path, exc, moving)
        else:
            logger.warning(
                "Task board {} is unreadable ({}); set aside as {}, starting from an empty board", path, exc, aside.name
            )
        return Board([], [])


def _load_legacy(session_dir: Path) -> Board:
    # What a caller reads is what the schema can hold, so the write that follows
    # does not meet a duplicate the import dropped.
    return _dedupe_legacy(_read_legacy(session_dir) or Board([], []))


def _clear_vectors(path: Path) -> None:
    connection = sqlite3.connect(path, timeout=1.0)
    try:
        table = connection.execute("SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'vec'").fetchone()
        if table is not None:
            connection.execute("DELETE FROM vec")
            connection.commit()
    finally:
        connection.close()


def remove_embeddings(session_dir: Path) -> None:
    path = Path(session_dir) / EMBEDDINGS_FILENAME
    try:
        files.remove(path)
    except OSError as exc:
        # Windows refuses to unlink a file another handle holds open; clearing the rows
        # is what the next recall needs, and the file can go at the next clear.
        if not path.is_file():
            return
        try:
            _clear_vectors(path)
        except sqlite3.Error as clearing:
            logger.warning(
                "Task board recall cache {} stays with its rows: {}; clearing failed: {}", path, exc, clearing
            )


def reset_board(session_dir: Path) -> None:
    directory = Path(session_dir)
    for name in (
        BOARD_DB_FILENAME,
        f"{BOARD_DB_FILENAME}-wal",
        f"{BOARD_DB_FILENAME}-shm",
        LEGACY_BOARD_FILENAME,
        NOTES_FILENAME,
    ):
        files.remove(directory / name)
    remove_embeddings(session_dir)


def copy_board(src: Path, dst: Path) -> None:
    source, target = Path(src), Path(dst)
    source_db = source / BOARD_DB_FILENAME
    copied_db = False
    if source_db.is_file():
        try:
            with _read_connection(source_db) as connection:
                # A first writer creates the file before its schema and legacy import commit.
                if _has_schema(connection):
                    for name in (BOARD_DB_FILENAME, f"{BOARD_DB_FILENAME}-wal", f"{BOARD_DB_FILENAME}-shm"):
                        files.remove(target / name)
                    target.mkdir(parents=True, exist_ok=True)
                    with closing(sqlite3.connect(target / BOARD_DB_FILENAME)) as destination:
                        connection.backup(destination)
                    copied_db = True
        except (sqlite3.Error, ValueError, TypeError) as exc:
            raise OSError(f"task board database could not be copied: {exc}") from exc
    if not copied_db:
        legacy = source / LEGACY_BOARD_FILENAME
        if not legacy.is_file():
            return
        files.write_bytes(target / LEGACY_BOARD_FILENAME, files.read_bytes(legacy))
    if (notes := source / NOTES_FILENAME).is_file():
        files.write_bytes(target / NOTES_FILENAME, files.read_bytes(notes))
