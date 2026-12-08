"""The Task Board service's in-flight update count and the event it announces."""

from __future__ import annotations

import asyncio
import json
import sqlite3

import pytest

from raven.agent.task_board.board import Board, TaskGroup, board_to_dict
from raven.agent.task_board.service import TaskBoardService
from raven.agent.task_board.store import BOARD_DB_FILENAME, LEGACY_BOARD_FILENAME, load_board_snapshot, read_change_seq
from raven.session.manager import SessionManager

KEY = "web:alpha"


def _service(tmp_path) -> TaskBoardService:
    return TaskBoardService(SessionManager(tmp_path), now_ms=lambda: 1)


async def test_the_first_begin_and_the_last_end_announce(tmp_path):
    service = _service(tmp_path)
    heard: list[tuple[str, dict]] = []

    async def sink(conversation: str, event: dict) -> None:
        heard.append((conversation, event))

    service.set_sink(sink)

    await service.begin_update(KEY)
    await service.begin_update(KEY)
    assert service.updating(KEY)
    assert [e["payload"]["updating"] for _, e in heard] == [True]

    await service.end_update(KEY)
    assert service.updating(KEY)
    assert [e["payload"]["updating"] for _, e in heard] == [True]

    await service.end_update(KEY)
    assert not service.updating(KEY)
    assert [e["payload"]["updating"] for _, e in heard] == [True, False]
    assert all(c == KEY for c, _ in heard)
    assert heard[0][1]["type"] == "tasks.board_updating"


async def test_an_end_without_a_begin_announces_nothing(tmp_path):
    service = _service(tmp_path)
    heard: list[dict] = []

    async def sink(_conversation: str, event: dict) -> None:
        heard.append(event)

    service.set_sink(sink)
    await service.end_update(KEY)
    assert not service.updating(KEY)
    assert heard == []


async def test_a_sink_that_raises_never_fails_the_update(tmp_path):
    service = _service(tmp_path)

    async def sink(_conversation: str, _event: dict) -> None:
        raise RuntimeError("down")

    service.set_sink(sink)
    await service.begin_update(KEY)
    await service.end_update(KEY)
    assert not service.updating(KEY)


async def test_no_sink_is_not_a_failure(tmp_path):
    service = _service(tmp_path)
    await service.begin_update(KEY)
    await service.end_update(KEY)
    assert not service.updating(KEY)


async def test_reset_recovers_from_a_corrupt_database(tmp_path):
    service = _service(tmp_path)
    session_dir = service.session_dir(KEY)
    written = await service.write(KEY, Board([TaskGroup("g_1", "t", "s", "idle", 1, 2)], []))
    (session_dir / BOARD_DB_FILENAME).write_bytes(b"corrupt")
    heard: list[dict] = []

    async def sink(_conversation: str, event: dict) -> None:
        heard.append(event)

    service.set_sink(sink)
    await service.reset(KEY)

    assert [p.read_bytes() for p in session_dir.glob(f"{BOARD_DB_FILENAME}.unreadable-*")] == [b"corrupt"]
    board, change_seq, epoch = load_board_snapshot(session_dir)
    assert board == Board([], [])
    assert change_seq == 1
    assert epoch and epoch != written["board_epoch"]
    assert len(heard) == 1
    assert heard[0]["type"] == "tasks.board_updated"
    assert heard[0]["payload"]["upserted_groups"] == []
    assert heard[0]["payload"]["board_epoch"] == epoch


async def test_cancelled_reset_removes_the_legacy_snapshot(tmp_path):
    service = _service(tmp_path)
    directory = service.session_dir(KEY)
    directory.mkdir(parents=True)
    legacy = directory / LEGACY_BOARD_FILENAME
    board = Board([TaskGroup("g_1", "t", "s", "idle", 1, 2)], [])
    legacy.write_text(json.dumps(board_to_dict(board)), encoding="utf-8")
    await service.write(KEY, board)
    announcing = asyncio.Event()
    release = asyncio.Event()

    async def sink(_key, _event):
        announcing.set()
        await release.wait()

    service.set_sink(sink)
    reset = asyncio.create_task(service.reset(KEY))
    try:
        await asyncio.wait_for(announcing.wait(), timeout=5)
        reset.cancel()
        await asyncio.sleep(0)
    finally:
        release.set()
    with pytest.raises(asyncio.CancelledError):
        await reset

    assert load_board_snapshot(directory)[0] == Board([], [])
    assert not legacy.exists()


async def test_reset_empties_a_damaged_but_readable_board_in_place(tmp_path):
    service = _service(tmp_path)
    session_dir = service.session_dir(KEY)
    for _ in range(3):
        await service.write(KEY, Board([TaskGroup("g_1", "t", "s", "idle", 1, 2)], []))
    _, seq_before, old_epoch = load_board_snapshot(session_dir)
    assert seq_before == 3

    # A row the board cannot use is left out now, so the clear empties the database
    # it stands in rather than replacing it.
    with sqlite3.connect(session_dir / BOARD_DB_FILENAME) as connection:
        connection.execute("UPDATE meta SET v = 'x' WHERE k = 'board_version'")
    assert read_change_seq(session_dir) == 3

    await service.reset(KEY)

    assert list(session_dir.glob(f"{BOARD_DB_FILENAME}.unreadable-*")) == []
    board, seq_after, epoch = load_board_snapshot(session_dir)
    assert board == Board([], [])
    assert seq_after == 4
    assert epoch == old_epoch


async def test_reset_refuses_a_database_of_another_schema(tmp_path):
    """A schema_version this build does not know may be a newer board: the clear is
    refused rather than unlinking the only copy of it."""
    service = _service(tmp_path)
    session_dir = service.session_dir(KEY)
    await service.write(KEY, Board([TaskGroup("g_1", "t", "s", "idle", 1, 2)], []))
    db = session_dir / BOARD_DB_FILENAME
    with sqlite3.connect(db) as connection:
        connection.execute("UPDATE meta SET v = '99' WHERE k = 'schema_version'")
    before = db.read_bytes()

    with pytest.raises(OSError, match="schema_version"):
        await service.reset(KEY)

    assert db.read_bytes() == before
    assert list(session_dir.glob(f"{BOARD_DB_FILENAME}.unreadable-*")) == []
