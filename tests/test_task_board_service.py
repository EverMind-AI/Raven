"""The Task Board service's in-flight update count and the event it announces."""

from __future__ import annotations

import sqlite3

from raven.agent.task_board.board import Board, TaskGroup
from raven.agent.task_board.service import TaskBoardService
from raven.agent.task_board.store import BOARD_DB_FILENAME, load_board, read_change_seq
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
    session_dir.mkdir(parents=True, exist_ok=True)
    (session_dir / BOARD_DB_FILENAME).write_bytes(b"corrupt")
    heard: list[dict] = []

    async def sink(_conversation: str, event: dict) -> None:
        heard.append(event)

    service.set_sink(sink)
    await service.reset(KEY)

    assert load_board(session_dir) == Board([], [])
    assert len(heard) == 1
    assert heard[0]["type"] == "tasks.board_updated"
    assert heard[0]["payload"]["upserted_groups"] == []


async def test_reset_keeps_the_change_seq_moving_when_it_recreates_the_database(tmp_path):
    """A recreated database starts where the damaged one stood, not at 0.

    A client that saw the board at seq N drops every read and every delta below
    N as stale, so a recreation that restarted the counter would leave its panel
    frozen on the board it held before the damage.
    """
    service = _service(tmp_path)
    session_dir = service.session_dir(KEY)
    for _ in range(3):
        await service.write(KEY, Board([TaskGroup("g_1", "t", "s", "idle", 1, 2)], []))
    assert read_change_seq(session_dir) == 3

    # Damage the rows while the file stays a readable database, so the seq the
    # board stood at is still there to be carried over.
    with sqlite3.connect(session_dir / BOARD_DB_FILENAME) as connection:
        connection.execute("UPDATE meta SET v = 'x' WHERE k = 'board_version'")
    assert read_change_seq(session_dir) == 3

    await service.reset(KEY)

    assert read_change_seq(session_dir) == 4
    assert load_board(session_dir) == Board([], [])
