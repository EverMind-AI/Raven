"""``tasks.board`` / ``tasks.set_group_status``, the board event, and the history edits that move the board."""

from __future__ import annotations

import asyncio
import json
import sqlite3
from pathlib import Path

import pytest
from loguru import logger

import raven.home as raven_home_module
from raven.agent.subagent.dag_store import DagRunStore, ensure_node_claimed, index_guard
from raven.agent.subagent.history import SpawnRecord, dag_root, nodes_root, session_history_root
from raven.agent.subagent.prompt_backend import LocalFileBackend
from raven.agent.task_board import files as board_files
from raven.agent.task_board import store as board_store
from raven.agent.task_board.board import Board, Dispatch, apply_update, board_to_dict, set_group_status
from raven.agent.task_board.service import TaskBoardService
from raven.agent.task_board.store import (
    BOARD_DB_FILENAME,
    LEGACY_BOARD_FILENAME,
    load_board,
    read_change_seq,
    save_board,
)
from raven.agent.task_board.tool import TaskBoardTool
from raven.rpc import connection
from raven.rpc.errors import InvalidParamsError
from raven.rpc.methods.session import session_branch, session_clear, session_delete, session_undo
from raven.rpc.methods.system import system_hello
from raven.rpc.methods.tasks import (
    legacy_task_board,
    tasks_board,
    tasks_boards,
    tasks_ignore_question,
    tasks_list,
    tasks_set_group_status,
)
from raven.rpc.models import (
    TasksBoardResult,
    TasksBoardsResult,
    TasksBoardUpdatedEvent,
    TasksIgnoreQuestionResult,
    TasksSetGroupStatusResult,
)
from raven.rpc.subscriptions import SubscriptionEmitter
from raven.session.manager import SessionManager

KEY = "web:alpha"
RUN = "20261029T100213Z-3eb3b470"


@pytest.fixture
def delta_connection():
    token = connection.bind_connection()
    connection.declare_task_board_delta(True)
    try:
        yield
    finally:
        connection.unbind_connection(token)


@pytest.fixture
def workspace(tmp_path: Path):
    import raven.config.loader as loader

    previous = raven_home_module._current_config_path
    ws = tmp_path / "ws"
    ws.mkdir()
    cfg = tmp_path / "config.json"
    cfg.write_text(json.dumps({"agents": {"defaults": {"workspace": str(ws)}}}))
    loader.set_config_path(cfg)
    yield ws
    raven_home_module._current_config_path = previous


@pytest.fixture(autouse=True)
def _isolated_instances(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Never read or write the real ``~/.raven/subagent_instances.json``."""
    from raven.agent.subagent import instances as instances_mod

    monkeypatch.setattr(instances_mod, "_registry", instances_mod.InstanceRegistry(path=tmp_path / "inst.json"))


class _Loop:
    def __init__(self, workspace: Path) -> None:
        self.sessions = SessionManager(workspace)
        self.task_board = TaskBoardService(self.sessions, now_ms=lambda: 7)
        self.heard: list[dict] = []

        async def sink(_conversation: str, event: dict) -> None:
            self.heard.append(event)

        self.task_board.set_sink(sink)


def _board(turn_at: str = "2026-10-29T10:02:13", title: str = "Fix bug A") -> Board:
    run = Dispatch(f"dag:{RUN}", "Review fixes")
    return apply_update(
        Board([], []),
        {
            "steps": [
                {
                    "new_title": title,
                    "new_summary": "Review of the login fix",
                    "title": "Started the review",
                    "summary": "Read the diff; two findings so far.",
                    "status": "idle",
                    "tasks": [run.handle],
                }
            ]
        },
        [run],
        turn_at=turn_at,
        turn_id=None,
        now_ms=1,
    )


def _asking_board() -> Board:
    first = _board()
    return apply_update(
        first,
        {
            "steps": [
                {
                    "group": first.groups[0].id,
                    "title": "Asked two things",
                    "summary": "Asked which fix and whether to clear the session.",
                    "status": "needs_you",
                    "questions": ["Which fix?", "Clear the session too?"],
                }
            ]
        },
        [],
        turn_at="2026-10-29T10:05:00",
        turn_id=None,
        now_ms=2,
    )


def _dir(workspace: Path, key: str = KEY) -> Path:
    return SessionManager(workspace).session_dir(key)


async def test_an_unknown_session_has_an_empty_board(workspace, delta_connection):
    for params in ({"session_key": ""}, {"session_key": "web:nobody"}):
        answer = await tasks_board(params)
        assert answer == {
            "board": {"version": 1, "groups": [], "unassigned": []},
            "change_seq": 0,
            "lineage": {},
            "updating": False,
        }


async def test_an_empty_conversation_answers_seq_zero(workspace, delta_connection):
    answer = await tasks_board({"session_key": "web:none"}, agent_loop_factory=lambda: _Loop(workspace))
    assert answer["change_seq"] == 0


async def test_tasks_board_answers_the_change_seq(workspace, delta_connection):
    written = save_board(_dir(workspace), _board())
    answer = await tasks_board({"session_key": KEY}, agent_loop_factory=lambda: _Loop(workspace))
    assert answer["change_seq"] == 1
    assert answer["board_epoch"] == written.board_epoch
    assert answer["board"]["groups"][0]["title"] == "Fix bug A"
    TasksBoardResult.model_validate(answer)


async def test_the_board_says_when_an_update_is_running(workspace):
    loop = _Loop(workspace)
    save_board(_dir(workspace), _board())
    await loop.task_board.begin_update(KEY)

    answer = await tasks_board({"session_key": KEY}, agent_loop_factory=lambda: loop)
    assert answer["updating"] is True
    TasksBoardResult.model_validate(answer)

    await loop.task_board.end_update(KEY)
    answer = await tasks_board({"session_key": KEY}, agent_loop_factory=lambda: loop)
    assert answer["updating"] is False


async def test_the_board_comes_with_its_lineage(workspace):
    save_board(_dir(workspace), _board())
    run_dir = dag_root(_dir(workspace)) / RUN
    run_dir.mkdir(parents=True)
    (run_dir / "graph.json").write_text(json.dumps({"replan": {"run_id": "20261029T110000Z-0badf00d"}}))

    answer = await tasks_board({"session_key": KEY})

    group = answer["board"]["groups"][0]
    assert (group["title"], group["summary"]) == ("Fix bug A", "Review of the login fix")
    assert group["steps"][0]["title"] == "Started the review"
    assert group["steps"][0]["summary"] == "Read the diff; two findings so far."
    assert answer["lineage"] == {"20261029T110000Z-0badf00d": RUN}
    TasksBoardResult.model_validate(answer)


async def test_a_step_s_questions_reach_the_page(workspace):
    asked = ["Which fix should I apply?"]
    first = _board()
    board = apply_update(
        first,
        {
            "steps": [
                {
                    "group": first.groups[0].id,
                    "title": "Proposed three fixes",
                    "summary": "Asked which fix to apply.",
                    "status": "needs_you",
                    "questions": asked,
                }
            ]
        },
        [],
        turn_at="2026-10-29T10:05:00",
        turn_id=None,
        now_ms=2,
    )
    save_board(_dir(workspace), board)

    answer = await tasks_board({"session_key": KEY})

    steps = answer["board"]["groups"][0]["steps"]
    assert [s["questions"] for s in steps] == [[], asked]
    TasksBoardResult.model_validate(answer)


async def test_an_ignore_answers_and_announces_the_same_delta(workspace):
    loop = _Loop(workspace)
    board = _asking_board()
    save_board(_dir(workspace), board)
    gid = board.groups[0].id
    sid = board.groups[0].steps[-1].id

    answer = await loop.task_board.ignore_question(KEY, gid, sid, "Which fix?")

    assert set(answer) == {"session_key", "change_seq", "board_epoch", "upserted_groups", "removed_groups"}
    assert answer["session_key"] == KEY and answer["change_seq"] == 2
    assert [g["id"] for g in answer["upserted_groups"]] == [gid]
    assert answer["removed_groups"] == []
    event = loop.heard[0]["payload"]
    assert event == answer
    assert "board" not in event
    assert event["upserted_groups"] == answer["upserted_groups"]
    assert load_board(_dir(workspace)).groups[0].steps[-1].questions == ["Clear the session too?"]


async def test_ignoring_a_question_the_step_no_longer_lists_announces_nothing(workspace):
    loop = _Loop(workspace)
    board = _asking_board()
    save_board(_dir(workspace), board)
    gid = board.groups[0].id
    sid = board.groups[0].steps[-1].id

    first = await loop.task_board.ignore_question(KEY, gid, sid, "Which fix?")
    again = await loop.task_board.ignore_question(KEY, gid, sid, "Which fix?")

    assert again == {
        "session_key": KEY,
        "change_seq": first["change_seq"],
        "board_epoch": first["board_epoch"],
        "upserted_groups": [],
        "removed_groups": [],
    }
    assert [e["type"] for e in loop.heard] == ["tasks.board_updated"]


async def test_set_status_answers_a_delta(workspace):
    loop = _Loop(workspace)
    board = _board()
    save_board(_dir(workspace), board)
    gid = board.groups[0].id

    answer = await loop.task_board.set_status(KEY, gid, "completed")

    assert set(answer) == {"session_key", "change_seq", "board_epoch", "upserted_groups", "removed_groups"}
    assert answer["session_key"] == KEY and answer["change_seq"] == 2
    assert [(g["id"], g["status"]) for g in answer["upserted_groups"]] == [(gid, "completed")]
    assert answer["removed_groups"] == []
    event = loop.heard[0]["payload"]
    assert event == answer
    assert "board" not in event
    assert event["upserted_groups"] == answer["upserted_groups"]
    assert load_board(_dir(workspace)).groups[0].status == "completed"


async def test_reset_keeps_the_change_seq_moving(workspace):
    loop = _Loop(workspace)
    board = _board()
    gid = board.groups[0].id
    written = await loop.task_board.write(KEY, board)

    await loop.task_board.reset(KEY)

    assert written["change_seq"] == 1
    event = loop.heard[-1]["payload"]
    assert event["change_seq"] == 2
    assert event["board_epoch"] == written["board_epoch"]
    assert event["upserted_groups"] == []
    assert event["removed_groups"] == [gid]
    assert "lineage" in event
    assert load_board(_dir(workspace)).groups == []
    assert (_dir(workspace) / BOARD_DB_FILENAME).is_file()


async def test_a_reader_action_does_not_load_the_whole_board(workspace, monkeypatch):
    import raven.agent.task_board.service as service_module

    loop = _Loop(workspace)
    board = _asking_board()
    save_board(_dir(workspace), board)
    gid, sid = board.groups[0].id, board.groups[0].steps[-1].id

    def boom(*_args, **_kwargs):
        raise AssertionError("a reader action read the whole board")

    monkeypatch.setattr(service_module, "load_board", boom)
    await loop.task_board.ignore_question(KEY, gid, sid, "Which fix?")


async def test_ignore_question_answers_the_delta(workspace, delta_connection):
    loop = _Loop(workspace)
    board = _asking_board()
    save_board(_dir(workspace), board)  # seq 1
    gid, sid = board.groups[0].id, board.groups[0].steps[-1].id

    answer = await tasks_ignore_question(
        {"session_key": KEY, "group_id": gid, "step_id": sid, "question": "Which fix?"},
        agent_loop_factory=lambda: loop,
    )

    assert answer["session_key"] == KEY
    assert answer["change_seq"] == 2
    assert answer["removed_groups"] == []
    (group,) = answer["upserted_groups"]
    assert group == board_to_dict(Board([load_board(_dir(workspace)).groups[0]], []))["groups"][0]
    assert (group["id"], group["status"]) == (gid, "needs_you")
    assert group["updated_at"] == board.groups[0].updated_at
    assert group["steps"][-1]["id"] == sid
    assert group["steps"][-1]["summary"] == "Asked which fix and whether to clear the session."
    assert group["steps"][-1]["questions"] == ["Clear the session too?"]
    assert loop.heard == [{"type": "tasks.board_updated", "payload": answer}]
    TasksIgnoreQuestionResult.model_validate(answer)


async def test_a_reader_write_does_not_block_the_loop_on_a_sqlite_lock(workspace, delta_connection):
    loop = _Loop(workspace)
    directory = _dir(workspace)
    board = _board()
    save_board(directory, board)
    gid = board.groups[0].id

    connection = sqlite3.connect(directory / BOARD_DB_FILENAME)
    try:
        connection.execute("BEGIN IMMEDIATE")
        write = asyncio.create_task(
            tasks_set_group_status(
                {"session_key": KEY, "group_id": gid, "status": "completed"}, agent_loop_factory=lambda: loop
            )
        )
        await asyncio.sleep(0)
        connection.rollback()
        result = await asyncio.wait_for(write, timeout=5)
    finally:
        connection.close()

    assert result["change_seq"] == 2
    assert load_board(directory).groups[0].status == "completed"


async def test_delete_waits_for_a_cancelled_reader_write_to_finish(workspace, monkeypatch):
    loop = _Loop(workspace)
    loop.sessions.set_delete_observers((loop.task_board,))
    session = loop.sessions.get_or_create(KEY)
    session.add_message("user", "hello")
    loop.sessions.save(session)
    directory = loop.sessions.session_dir(KEY)
    board = _board()
    save_board(directory, board)
    gid = board.groups[0].id

    started = asyncio.Event()
    event_loop = asyncio.get_running_loop()
    open_writer = board_store._open_writer

    def signal_writer_open(path):
        connection = open_writer(path)
        event_loop.call_soon_threadsafe(started.set)
        return connection

    monkeypatch.setattr(board_store, "_open_writer", signal_writer_open)
    connection = sqlite3.connect(directory / BOARD_DB_FILENAME)
    try:
        connection.execute("BEGIN IMMEDIATE")
        write = asyncio.create_task(loop.task_board.set_status(KEY, gid, "completed"))
        await asyncio.wait_for(started.wait(), timeout=5)
        write.cancel()
        delete = asyncio.create_task(session_delete({"session_id": KEY}, agent_loop_factory=lambda: loop))
        await asyncio.sleep(0)
        assert not write.done()
        assert not delete.done()
        connection.rollback()
        connection.close()
        with pytest.raises(asyncio.CancelledError):
            await write
        assert await delete == {"deleted": KEY, "still_on_disk": False}
    finally:
        connection.close()

    assert [event["payload"]["change_seq"] for event in loop.heard] == [2]
    assert not (directory / BOARD_DB_FILENAME).exists()


async def test_set_group_status_answers_the_delta(workspace, delta_connection):
    loop = _Loop(workspace)
    board = _board()
    save_board(_dir(workspace), board)  # seq 1
    gid = board.groups[0].id

    answer = await tasks_set_group_status(
        {"session_key": KEY, "group_id": gid, "status": "completed"}, agent_loop_factory=lambda: loop
    )

    assert answer["session_key"] == KEY
    assert answer["change_seq"] == 2
    assert answer["removed_groups"] == []
    (group,) = answer["upserted_groups"]
    assert group == board_to_dict(Board([load_board(_dir(workspace)).groups[0]], []))["groups"][0]
    assert (group["id"], group["status"]) == (gid, "completed")
    assert group["steps"][0]["summary"] == "Read the diff; two findings so far."
    assert group["steps"][0]["questions"] == []
    assert loop.heard == [{"type": "tasks.board_updated", "payload": answer}]
    TasksSetGroupStatusResult.model_validate(answer)


async def test_old_and_new_task_board_clients_get_their_own_wire_shapes(workspace):
    loop = _Loop(workspace)
    board = _asking_board()
    save_board(_dir(workspace), board)
    group = board.groups[0]
    params = {"session_key": KEY, "group_id": group.id, "status": "completed"}
    delivered: asyncio.Queue = asyncio.Queue()

    async def broadcast(_frame):
        pytest.fail("Task Board updates must go to their subscriber")

    async def send_old(frame):
        await delivered.put(("old", frame))

    async def send_new(frame):
        await delivered.put(("new", frame))

    emitter = SubscriptionEmitter(broadcast)
    emitter.legacy_task_board = lambda key: legacy_task_board(loop.task_board, key)
    loop.task_board.set_sink(emitter.emit)

    old_token = connection.bind_connection()
    try:
        connection.set_frame_sink(send_old)
        await system_hello({"client_version": "0.1.0"})
        old_sub = await emitter.register(KEY)
        new_token = connection.bind_connection()
        try:
            connection.set_frame_sink(send_new)
            hello = await system_hello(
                {
                    "client_version": "0.1.0",
                    "client_capabilities": [connection.TASK_BOARD_DELTA_CAPABILITY],
                }
            )
            assert connection.TASK_BOARD_DELTA_CAPABILITY in hello["server_capabilities"]
            new_sub = await emitter.register(KEY)
            delta = await tasks_set_group_status(params, agent_loop_factory=lambda: loop)
            messages = {}
            for _ in range(2):
                client, notification = await asyncio.wait_for(delivered.get(), timeout=5)
                frame = notification["params"]
                messages[client] = frame["event"]
                assert frame["subscription_id"] == {"old": old_sub, "new": new_sub}[client]
            assert messages["new"]["payload"] == delta
            assert "board" not in delta
            assert messages["old"]["payload"] == {
                "session_key": KEY,
                "board": board_to_dict(load_board(_dir(workspace))),
                "lineage": {},
            }
        finally:
            connection.unbind_connection(new_token)

        snapshot = await tasks_ignore_question(
            {"session_key": KEY, "group_id": group.id, "step_id": group.steps[-1].id, "question": "Which fix?"},
            agent_loop_factory=lambda: loop,
        )
        assert set(snapshot) == {"board", "lineage"}
        assert snapshot["board"]["groups"][0]["steps"][-1]["questions"] == ["Clear the session too?"]
        assert await tasks_board({"session_key": KEY}, agent_loop_factory=lambda: loop) == {
            **snapshot,
            "updating": False,
        }
        for event in messages.values():
            TasksBoardUpdatedEvent.model_validate(event)
        TasksIgnoreQuestionResult.model_validate(snapshot)
    finally:
        await emitter.close_session(KEY)
        connection.unbind_connection(old_token)


async def test_ignore_question_refuses_an_unknown_step_and_a_runtime_without_a_board(workspace):
    loop = _Loop(workspace)
    save_board(_dir(workspace), _board())
    gid = load_board(_dir(workspace)).groups[0].id

    with pytest.raises(InvalidParamsError):
        await tasks_ignore_question(
            {"session_key": KEY, "group_id": gid, "step_id": "s_x", "question": "Which fix?"},
            agent_loop_factory=lambda: loop,
        )
    with pytest.raises(InvalidParamsError):
        await tasks_ignore_question({"session_key": KEY, "group_id": gid, "step_id": "s_x", "question": "Q?"})


async def test_set_group_status_refuses_anything_but_completed_and_idle(workspace):
    loop = _Loop(workspace)
    save_board(_dir(workspace), _board())
    gid = load_board(_dir(workspace)).groups[0].id

    with pytest.raises(InvalidParamsError):
        await tasks_set_group_status(
            {"session_key": KEY, "group_id": gid, "status": "running"}, agent_loop_factory=lambda: loop
        )
    with pytest.raises(InvalidParamsError):
        await tasks_set_group_status(
            {"session_key": KEY, "group_id": "g_nope", "status": "completed"}, agent_loop_factory=lambda: loop
        )
    with pytest.raises(InvalidParamsError):
        await tasks_set_group_status({"session_key": KEY, "group_id": gid, "status": "completed"})


async def test_clear_empties_the_board(workspace):
    loop = _Loop(workspace)
    session = loop.sessions.get_or_create(KEY)
    session.add_message("user", "hi", timestamp="2026-10-29T10:02:13")
    loop.sessions.save(session)
    save_board(_dir(workspace), _board())

    await session_clear({"session_id": KEY}, agent_loop_factory=lambda: loop)

    assert load_board(_dir(workspace)).groups == []
    assert [e["type"] for e in loop.heard] == ["tasks.board_updated"]


async def test_clear_keeps_the_database_and_the_seq(workspace):
    """A clear empties the board in place: the database stays so its ``change_seq`` keeps
    past what an open page already applied, and the pre-migration JSON goes."""
    loop = _Loop(workspace)
    board = _board()
    board_dir = _dir(workspace)
    board_dir.mkdir(parents=True, exist_ok=True)
    legacy = board_dir / LEGACY_BOARD_FILENAME
    legacy.write_text(json.dumps(board_to_dict(board, revisions=True), ensure_ascii=False), encoding="utf-8")

    written = await loop.task_board.write(KEY, board)
    await loop.task_board.reset(KEY)

    assert written["change_seq"] == 1
    assert (board_dir / BOARD_DB_FILENAME).is_file()
    assert read_change_seq(board_dir) == 2
    assert not legacy.exists()
    assert load_board(board_dir).groups == []


async def test_clear_where_no_board_is_kept_still_removes_the_one_on_disk(workspace):
    """A board written while the feature was on outlives turning it off; a clear must
    not leave it behind for the day it is turned on again."""
    loop = _Loop(workspace)
    loop.task_board = None
    save_board(_dir(workspace), _board())

    await session_clear({"session_id": KEY}, agent_loop_factory=lambda: loop)

    assert load_board(_dir(workspace)).groups == []


@pytest.mark.parametrize("host", ["no host", "board off"])
async def test_delete_where_no_board_is_kept_still_removes_the_one_on_disk(workspace, host):
    """A channel's key comes back -- the next message from that chat takes it -- so a
    deleted conversation's board has to go even with no board service to hear the delete."""
    _host_session(workspace, KEY, _board())
    loop = _Loop(workspace)
    loop.task_board = None

    answer = await session_delete(
        {"session_id": KEY}, agent_loop_factory=(lambda: loop) if host == "board off" else None
    )

    assert answer["deleted"] == KEY
    assert not (_dir(workspace) / BOARD_DB_FILENAME).exists()


async def test_delete_the_disk_refused_keeps_the_board_where_no_board_is_kept(workspace, monkeypatch):
    """A transcript the disk would not unlink is a conversation still there to list, and its
    board stays with it."""
    import pathlib

    _host_session(workspace, KEY, _board())
    transcript = SessionManager(workspace).session_path(KEY)
    real_unlink = pathlib.Path.unlink

    def refuse(self, *args, **kwargs):
        if self == transcript:
            raise PermissionError(13, "Access is denied")
        return real_unlink(self, *args, **kwargs)

    monkeypatch.setattr(pathlib.Path, "unlink", refuse)
    answer = await session_delete({"session_id": KEY})
    monkeypatch.undo()

    assert answer == {"deleted": None, "still_on_disk": True}
    assert [g.title for g in load_board(_dir(workspace)).groups] == ["Fix bug A"]


async def test_delete_that_cannot_remove_the_board_still_reports_the_delete(workspace, monkeypatch, warned):
    """The transcript is gone by then; a board the disk keeps is no reason to report a failure."""
    _host_session(workspace, KEY, _board())
    _refuse_board_writes(monkeypatch)

    answer = await session_delete({"session_id": KEY})

    assert answer["deleted"] == KEY
    assert any("task board" in line and KEY in line for line in warned)


async def test_undo_drops_the_undone_turns_steps(workspace):
    loop = _Loop(workspace)
    session = loop.sessions.get_or_create(KEY)
    session.add_message("user", "first", timestamp="T1")
    session.add_message("assistant", "one", timestamp="T1a")
    session.add_message("user", "second", timestamp="T2")
    session.add_message("assistant", "two", timestamp="T2a")
    loop.sessions.save(session)
    kept, undone = _board(turn_at="T1", title="Kept"), _board(turn_at="T2", title="Undone")
    save_board(_dir(workspace), Board(kept.groups + undone.groups, []))

    answer = await session_undo({"session_id": KEY}, agent_loop_factory=lambda: loop)

    assert answer["removed"] == 2
    assert [g.title for g in load_board(_dir(workspace)).groups] == ["Kept"]


def _two_turns(workspace: Path) -> _Loop:
    loop = _Loop(workspace)
    session = loop.sessions.get_or_create(KEY)
    session.add_message("user", "first", timestamp="T1")
    session.add_message("assistant", "one", timestamp="T1a")
    session.add_message("user", "second", timestamp="T2")
    session.add_message("assistant", "two", timestamp="T2a")
    loop.sessions.save(session)
    return loop


async def test_undo_puts_back_a_group_the_undone_turn_left_waiting(workspace):
    """The undone turn asked the user and rewrote the summary; once it is gone, the
    group must not go on asking."""
    loop = _two_turns(workspace)
    first = _board(turn_at="T1")
    group_id = first.groups[0].id
    asked = {"title": "Asked", "summary": "Asked which fix.", "status": "needs_you", "questions": ["Which fix?"]}
    save_board(
        _dir(workspace),
        apply_update(
            first,
            {"steps": [{"group": group_id, **asked}], "groups": [{"group": group_id, "summary": "Which fix?"}]},
            [],
            turn_at="T2",
            turn_id=None,
            now_ms=2,
        ),
    )

    await session_undo({"session_id": KEY}, agent_loop_factory=lambda: loop)

    group = load_board(_dir(workspace)).groups[0]
    assert (group.status, group.summary, group.updated_at) == ("idle", "Review of the login fix", 1)
    assert ([s.turn_at for s in group.steps], group.revisions) == (["T1"], [])


async def test_undo_forgets_a_revision_even_when_it_puts_nothing_back(workspace):
    """The reader completed the group after the undone turn set it running: the
    status stays the reader's, and the undone turn's record still goes."""
    loop = _two_turns(workspace)
    first = _board(turn_at="T1")
    group_id = first.groups[0].id
    running = apply_update(
        first, {"groups": [{"group": group_id, "status": "running"}]}, [], turn_at="T2", turn_id=None, now_ms=2
    )
    save_board(_dir(workspace), set_group_status(running, group_id, "completed", now_ms=3))

    await session_undo({"session_id": KEY}, agent_loop_factory=lambda: loop)

    group = load_board(_dir(workspace)).groups[0]
    assert (group.status, group.updated_at, group.revisions) == ("completed", 3, [])


async def test_branch_copies_the_board_to_the_child(workspace):
    loop = _Loop(workspace)
    session = loop.sessions.get_or_create(KEY)
    session.add_message("user", "hi", timestamp="2026-10-29T10:02:13")
    loop.sessions.save(session)
    save_board(_dir(workspace), _board())

    answer = await session_branch({"session_id": KEY}, agent_loop_factory=lambda: loop)

    child = answer["session_id"]
    assert child and child != KEY
    assert load_board(_dir(workspace, child)).groups[0].title == "Fix bug A"


async def test_undo_keeps_the_steps_of_turns_consolidation_archived(workspace):
    """Consolidation moves old messages out of the session; an undo after it must
    drop only the turn it removed, not every step whose turn is no longer stored."""
    loop = _Loop(workspace)
    session = loop.sessions.get_or_create(KEY)
    session.add_message("user", "second", timestamp="T2")
    session.add_message("assistant", "two", timestamp="T2a")
    session.add_message("user", "third", timestamp="T3")
    session.add_message("assistant", "three", timestamp="T3a")
    loop.sessions.save(session)
    archived, kept, undone = (
        _board(turn_at="T1", title="Archived"),
        _board(turn_at="T2", title="Kept"),
        _board(turn_at="T3", title="Undone"),
    )
    save_board(_dir(workspace), Board(archived.groups + kept.groups + undone.groups, []))

    await session_undo({"session_id": KEY}, agent_loop_factory=lambda: loop)

    assert [g.title for g in load_board(_dir(workspace)).groups] == ["Archived", "Kept"]


def _stamped(workspace: Path, *entries: tuple[str, str]) -> _Loop:
    loop = _Loop(workspace)
    session = loop.sessions.get_or_create(KEY)
    for role, stamp in entries:
        session.add_message(role, f"{role} at {stamp}", timestamp=stamp)
    loop.sessions.save(session)
    return loop


async def test_undo_drops_a_turn_whose_question_shares_a_stamp_with_the_last_answer_kept(workspace):
    """A coarse clock can stamp the last answer kept and the undone turn's question alike;
    what the board recorded for the undone turn still goes."""
    loop = _stamped(workspace, ("user", "T1"), ("assistant", "T2"), ("user", "T2"), ("assistant", "T2a"))
    kept, undone = _board(turn_at="T1", title="Kept"), _board(turn_at="T2", title="Undone")
    save_board(_dir(workspace), Board(kept.groups + undone.groups, []))

    await session_undo({"session_id": KEY}, agent_loop_factory=lambda: loop)

    assert [g.title for g in load_board(_dir(workspace)).groups] == ["Kept"]


async def test_undo_keeps_a_turn_whose_question_shares_a_stamp_with_an_undone_answer(workspace):
    """A step is keyed by its turn's question; an undone answer stamped like a kept
    question names no turn of its own."""
    loop = _stamped(workspace, ("user", "T1"), ("assistant", "T1a"), ("user", "T2"), ("assistant", "T1"))
    kept, undone = _board(turn_at="T1", title="Kept"), _board(turn_at="T2", title="Undone")
    save_board(_dir(workspace), Board(kept.groups + undone.groups, []))

    await session_undo({"session_id": KEY}, agent_loop_factory=lambda: loop)

    assert [g.title for g in load_board(_dir(workspace)).groups] == ["Kept"]


async def test_undo_where_no_board_is_kept_writes_none_for_a_conversation_without_one(workspace):
    loop = _two_turns(workspace)
    loop.task_board = None

    await session_undo({"session_id": KEY}, agent_loop_factory=lambda: loop)

    assert not (_dir(workspace) / BOARD_DB_FILENAME).exists()


async def test_undo_without_a_loop_writes_only_the_undone_group(workspace, monkeypatch):
    """The fallback's write removes only the undone turn's group: a rename another
    writer made between this process's read and its write keeps its value."""
    loop = _two_turns(workspace)
    kept, undone = _board(turn_at="T1", title="Kept"), _board(turn_at="T2", title="Undone")
    board = Board(kept.groups + undone.groups, [])
    save_board(_dir(workspace), board)
    kept_id = kept.groups[0].id

    import raven.rpc.methods.session as session_module

    real_load_board = session_module.load_board

    def load_while_another_writer_renames(directory):
        loaded = real_load_board(directory)
        with sqlite3.connect(Path(directory) / BOARD_DB_FILENAME) as connection:
            connection.execute("UPDATE grp SET title = 'canary' WHERE id = ?", (kept_id,))
        return loaded

    monkeypatch.setattr(session_module, "load_board", load_while_another_writer_renames)

    answer = await session_undo({"session_id": KEY}, agent_loop_factory=None)

    assert answer["removed"] == 2
    groups = load_board(_dir(workspace)).groups
    assert [g.id for g in groups] == [kept_id]
    assert groups[0].title == "canary"


@pytest.fixture
def warned():
    lines: list[str] = []
    sink = logger.add(lambda m: lines.append(m.record["message"]), level="WARNING")
    yield lines
    logger.remove(sink)


def _refuse_board_writes(monkeypatch: pytest.MonkeyPatch) -> None:
    def refuse(*_args, **_kwargs):
        raise OSError(28, "No space left on device")

    for name in ("write_text", "write_bytes", "remove"):
        monkeypatch.setattr(board_files, name, refuse)
    monkeypatch.setattr(board_store, "_open_writer", refuse)


@pytest.mark.parametrize("host", [True, False], ids=["host", "no-host"])
async def test_undo_reports_what_it_removed_when_the_board_cannot_be_written(workspace, monkeypatch, warned, host):
    """The transcript lost the turn either way; an error would invite a retry that
    removes another."""
    loop = _two_turns(workspace)
    if not host:
        loop.task_board = None
    save_board(_dir(workspace), Board(_board(turn_at="T1").groups + _board(turn_at="T2").groups, []))
    _refuse_board_writes(monkeypatch)

    answer = await session_undo({"session_id": KEY}, agent_loop_factory=lambda: loop)

    assert answer == {"removed": 2}
    assert any("task board" in line.lower() for line in warned)


@pytest.mark.parametrize("host", [True, False], ids=["host", "no-host"])
async def test_clear_reports_the_clear_when_the_board_cannot_be_emptied(workspace, monkeypatch, warned, host):
    loop = _two_turns(workspace)
    if not host:
        loop.task_board = None
    save_board(_dir(workspace), _board())
    _refuse_board_writes(monkeypatch)

    answer = await session_clear({"session_id": KEY}, agent_loop_factory=lambda: loop)

    assert answer == {"session_id": KEY, "cleared": True}
    assert any("task board" in line.lower() for line in warned)


async def test_branch_returns_the_child_when_the_board_cannot_be_copied(workspace, monkeypatch, warned):
    loop = _two_turns(workspace)
    save_board(_dir(workspace), _board())
    _refuse_board_writes(monkeypatch)

    answer = await session_branch({"session_id": KEY}, agent_loop_factory=lambda: loop)

    assert answer["session_id"] not in (None, KEY)
    assert any("task board" in line.lower() for line in warned)


def _host_session(workspace: Path, key: str, board: Board) -> None:
    sessions = SessionManager(workspace)
    session = sessions.get_or_create(key)
    session.add_message("user", "hi", timestamp="2026-10-29T10:02:13")
    sessions.save(session)
    save_board(sessions.session_dir(key), board)


async def test_boards_lists_every_conversation_s_cards(workspace):
    _host_session(workspace, KEY, _board(title="Fix bug A"))
    _host_session(workspace, "web:beta", _board(title="Release notes"))

    answer = await tasks_boards({})

    assert sorted((c["session_key"], c["title"]) for c in answer["cards"]) == [
        ("web:alpha", "Fix bug A"),
        ("web:beta", "Release notes"),
    ]
    TasksBoardsResult.model_validate(answer)


async def test_boards_hides_completed_until_asked(workspace):
    board = _board()
    _host_session(workspace, KEY, set_group_status(board, board.groups[0].id, "completed", now_ms=2))

    hidden = await tasks_boards({})
    shown = await tasks_boards({"include_completed": True})

    assert (hidden["cards"], hidden["completed_count"]) == ([], 1)
    assert ([c["category"] for c in shown["cards"]], shown["completed_count"]) == (["completed"], 1)


_TWO_STEPS = {
    "task_summary": "two steps",
    "nodes": [
        {"id": "n1", "subagent": "Raven", "node_summary": "first", "prompt_template": "do 1", "depends_on": []},
        {"id": "n2", "subagent": "Raven", "node_summary": "second", "prompt_template": "do 2", "depends_on": ["n1"]},
    ],
}


async def _claimed_run(session_dir: Path, run_id: str = RUN) -> None:
    """A run as its start leaves it: the graph, and every node claimed ``running`` in the registry."""
    nodes_root(session_dir).mkdir(parents=True, exist_ok=True)
    store = DagRunStore(
        LocalFileBackend(),
        str(dag_root(session_dir)),
        run_id,
        nodes_root=str(nodes_root(session_dir)),
        registry_root=str(session_history_root(session_dir)),
    )
    async with index_guard(store.registry_root):
        await store.init(json.dumps(_TWO_STEPS), node_ids=["n1", "n2"])


async def _open_spawn(session_dir: Path, node_id: str = "helper_task") -> None:
    """A spawn as its start leaves it: claimed, and its record open with no outcome."""
    import time

    history_root = str(session_history_root(session_dir))
    async with index_guard(history_root):
        await ensure_node_claimed(
            LocalFileBackend(), history_root, node_id, kind="spawn", started_at_ms=int(time.time() * 1000)
        )
    SpawnRecord.open(
        session_dir,
        task_id=node_id,
        task="look into it",
        meta={"session_key": KEY, "agent": "Scribe", "instance": "review", "handle": "review", "task_summary": "Look"},
        node_id=node_id,
    )


def _spawn_board(node_id: str = "helper_task") -> Board:
    run = Dispatch(f"spawn:{node_id}", "Look into it")
    return apply_update(
        Board([], []),
        {
            "steps": [
                {
                    "new_title": "Look into it",
                    "new_summary": "Sent a helper",
                    "title": "Sent a helper",
                    "summary": "Asked a helper to look",
                    "status": "idle",
                    "tasks": [run.handle],
                }
            ]
        },
        [run],
        turn_at="2026-10-29T10:02:13",
        turn_id=None,
        now_ms=1,
    )


def _live(*, runs: frozenset = frozenset(), spawns: frozenset = frozenset()):
    """A loop that answers only the liveness questions ``tasks.list`` asks."""

    class _Manager:
        def live_handles(self, _session_key: str) -> set[tuple[str, str]]:
            return set(spawns)

    class _LiveLoop:
        subagents = _Manager()

        def active_dag_run_ids(self) -> set[str]:
            return set(runs)

    loop = _LiveLoop()
    return lambda: loop


async def test_boards_reads_a_dead_runs_claimed_nodes_as_not_running(workspace):
    """Every node of a run is claimed ``running`` at its start; a run this gateway no longer executes is not running,
    which is what the sidebar's ``tasks.list`` says of it too."""
    _host_session(workspace, KEY, _board())
    await _claimed_run(_dir(workspace))

    (card,) = (await tasks_boards({}))["cards"]
    (row,) = (await tasks_list({"session_key": KEY}))["tasks"]

    assert row["status"] == "interrupted"
    assert (card["category"], card["running_since_ms"], card["sub_agents"]) == ("idle", None, 2)


async def test_boards_reads_a_live_run_as_running_since_the_sidebar_says(workspace):
    from raven.agent.subagent.instances import get_registry

    _host_session(workspace, KEY, _board())
    await _claimed_run(_dir(workspace))
    await get_registry().upsert_dag_node(KEY, RUN, "n1", "Raven", "running")
    factory = _live(runs=frozenset({RUN}))

    (card,) = (await tasks_boards({}, agent_loop_factory=factory))["cards"]
    (row,) = (await tasks_list({"session_key": KEY}, agent_loop_factory=factory))["tasks"]

    assert row["status"] == "running"
    assert (card["category"], card["running_since_ms"]) == ("running", row["started_at"])


async def test_boards_reads_a_spawn_the_way_the_sidebar_does(workspace):
    _host_session(workspace, KEY, _spawn_board())
    await _open_spawn(_dir(workspace))

    (orphaned,) = (await tasks_boards({}))["cards"]
    live = _live(spawns=frozenset({("Scribe", "review")}))
    (running,) = (await tasks_boards({}, agent_loop_factory=live))["cards"]
    (row,) = (await tasks_list({"session_key": KEY}, agent_loop_factory=live))["tasks"]

    assert (orphaned["category"], orphaned["running_since_ms"], orphaned["sub_agents"]) == ("idle", None, 1)
    assert (running["category"], running["running_since_ms"]) == ("running", row["started_at"])


async def test_boards_reads_what_runs_on_the_loop_thread_and_files_off_it(workspace, monkeypatch):
    """The instance registry and the task index belong to the event loop; the page reads them there and builds the
    rows from files on a worker, never the other way round."""
    import threading

    from raven.agent.subagent.instances import get_registry

    _host_session(workspace, KEY, _board())
    _host_session(workspace, "web:beta", _spawn_board())
    await _claimed_run(_dir(workspace))
    await _open_spawn(_dir(workspace, "web:beta"))
    loop_thread = threading.current_thread()
    readers: list[tuple[str, bool]] = []
    registry = get_registry()
    real_list = registry.list_instances

    def recording_list(*args, **kwargs):
        readers.append(("instances", threading.current_thread() is loop_thread))
        return real_list(*args, **kwargs)

    monkeypatch.setattr(registry, "list_instances", recording_list)

    class _Manager:
        def live_handles(self, _session_key: str) -> set[tuple[str, str]]:
            readers.append(("spawns", threading.current_thread() is loop_thread))
            return set()

    class _LiveLoop:
        subagents = _Manager()

        def active_dag_run_ids(self) -> set[str]:
            readers.append(("runs", threading.current_thread() is loop_thread))
            return set()

    loop = _LiveLoop()
    cards = (await tasks_boards({}, agent_loop_factory=lambda: loop))["cards"]

    assert len(cards) == 2
    assert {what for what, _ in readers} == {"instances", "spawns", "runs"}
    assert all(on_loop for _, on_loop in readers), readers


async def _recalled(workspace: Path, loop: object) -> str:
    """The thread recall reads back for the conversation's one group, asking ``loop``
    what is still running the way ``tasks.list`` asks it."""
    service = TaskBoardService(SessionManager(workspace))
    tool = TaskBoardTool(service, loop=loop)
    tool.set_context("web", "alpha", KEY)
    return await tool.execute(action="recall", group_id=service.load(KEY).groups[0].id)


async def test_recall_reads_a_spawn_a_restart_cut_off_as_tasks_list_does(workspace):
    _host_session(workspace, KEY, _spawn_board())
    await _open_spawn(_dir(workspace))
    loop = _live()()

    (row,) = (await tasks_list({"session_key": KEY}, agent_loop_factory=lambda: loop))["tasks"]
    out = await _recalled(workspace, loop)

    assert row["status"] == "interrupted"
    assert f"spawn:helper_task (Look into it): {row['status']}" in out


async def test_recall_reads_a_live_graph_with_a_failed_node_as_tasks_list_does(workspace):
    from raven.agent.subagent.instances import get_registry

    _host_session(workspace, KEY, _board())
    await _claimed_run(_dir(workspace))
    await get_registry().upsert_dag_node(KEY, RUN, "n1", "Raven", "failed")
    await get_registry().upsert_dag_node(KEY, RUN, "n2", "Raven", "running")
    loop = _live(runs=frozenset({RUN}))()

    (row,) = (await tasks_list({"session_key": KEY}, agent_loop_factory=lambda: loop))["tasks"]
    out = await _recalled(workspace, loop)

    assert row["status"] == "failed"
    assert f"dag:{RUN} (Review fixes): {row['status']}" in out


async def test_recall_reads_a_live_graph_as_running_as_tasks_list_does(workspace):
    from raven.agent.subagent.instances import get_registry

    _host_session(workspace, KEY, _board())
    await _claimed_run(_dir(workspace))
    await get_registry().upsert_dag_node(KEY, RUN, "n1", "Raven", "running")
    loop = _live(runs=frozenset({RUN}))()

    (row,) = (await tasks_list({"session_key": KEY}, agent_loop_factory=lambda: loop))["tasks"]
    out = await _recalled(workspace, loop)

    assert row["status"] == "running"
    assert f"dag:{RUN} (Review fixes): running" in out


async def test_recall_names_a_task_no_row_answers_for_as_unknown(workspace):
    _host_session(workspace, KEY, _spawn_board("never_ran"))

    assert "spawn:never_ran (Look into it): unknown" in await _recalled(workspace, None)
