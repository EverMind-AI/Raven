"""One host process's way to a session's Task Board: a lock per session, and the announcement after each write.

Two locks per session. The update queue holds a post-turn update across its
model call, so the next turn's update is built on this one's result. The write
lock is held only to read, change and write the file, by every writer -- the
post-turn update's last step, the reader's two actions, clear and undo -- so
none of those waits on a model call. A clear or an undo also leaves a mark
(the generation, the dropped turns) that an update still on its way checks
before it writes. Every write is announced as a ``tasks.board_updated`` event;
an announcement that cannot be delivered costs the client a refresh, never the
write.
"""

from __future__ import annotations

import asyncio
import time
from collections.abc import Awaitable, Callable, Coroutine
from pathlib import Path
from typing import TYPE_CHECKING, Any

from loguru import logger

from raven.agent.task_board import files
from raven.agent.task_board.board import (
    Board,
    TaskGroup,
    UpdateRejectedError,
    board_to_dict,
    drop_turns,
)
from raven.agent.task_board.lineage import board_lineage
from raven.agent.task_board.notes import Note, add_move_on, add_note, load_notes, note_line, save_notes
from raven.agent.task_board.store import (
    BOARD_DB_FILENAME,
    LEGACY_BOARD_FILENAME,
    WriteResult,
    ignore_question_with_group,
    is_foreign_database,
    load_board,
    read_change_seq,
    remove_embeddings,
    reset_board,
    save_board,
    set_aside_unusable,
    set_group_status_with_group,
)

if TYPE_CHECKING:
    from raven.session.manager import SessionManager

READER_STATUSES = ("completed", "idle")

Sink = Callable[[str, dict[str, Any]], Awaitable[None]]


def _wall_ms() -> int:
    return int(time.time() * 1000)


async def _finish_write[T](operation: Coroutine[Any, Any, T]) -> T:
    # A cancelled await cannot stop a SQLite worker. Keep its caller's lock until
    # the transaction and its announcement have both finished.
    pending = asyncio.create_task(operation)
    try:
        return await asyncio.shield(pending)
    except asyncio.CancelledError:
        while not pending.done():
            try:
                await asyncio.shield(pending)
            except asyncio.CancelledError:
                continue
            except Exception:
                break
        if not pending.cancelled() and (error := pending.exception()) is not None:
            logger.opt(exception=error).warning("Task board write failed after cancellation")
        raise


def _reader_delta(session_key: str, result: WriteResult, group: TaskGroup | None) -> dict[str, Any]:
    payload = {
        "session_key": session_key,
        "change_seq": result.change_seq,
        "upserted_groups": board_to_dict(Board([group], []))["groups"] if group is not None else [],
        "removed_groups": list(result.removed),
    }
    if result.board_epoch is not None:
        payload["board_epoch"] = result.board_epoch
    return payload


class TaskBoardService:
    def __init__(self, sessions: SessionManager, *, now_ms: Callable[[], int] = _wall_ms) -> None:
        self._sessions = sessions
        self._locks: dict[str, asyncio.Lock] = {}
        self._queues: dict[str, asyncio.Lock] = {}
        self._generation: dict[str, int] = {}
        self._dropped: dict[str, set[str]] = {}
        self._shown: dict[str, list[Note]] = {}
        self._updating: dict[str, int] = {}
        self._sink: Sink | None = None
        self.now_ms = now_ms

    def session_dir(self, session_key: str) -> Path:
        return self._sessions.session_dir(session_key)

    def messages(self, session_key: str) -> list[dict[str, Any]]:
        session = self._sessions.peek(session_key)
        return list(session.messages) if session is not None else []

    def lock(self, session_key: str) -> asyncio.Lock:
        """The write lock: held only to read, change and write the board."""
        return self._locks.setdefault(session_key, asyncio.Lock())

    def queue(self, session_key: str) -> asyncio.Lock:
        """One post-turn update at a time per session, held across its model call."""
        return self._queues.setdefault(session_key, asyncio.Lock())

    def generation(self, session_key: str) -> int:
        """Moves on every clear; an update started under an older one is stale."""
        return self._generation.get(session_key, 0)

    def was_dropped(self, session_key: str, turn_at: str) -> bool:
        """Whether an undo has removed this turn since its update started."""
        return turn_at in self._dropped.get(session_key, ())

    def set_sink(self, sink: Sink | None) -> None:
        self._sink = sink

    def load(self, session_key: str) -> Board:
        return load_board(self.session_dir(session_key))

    def lineage(self, session_key: str, board: Board) -> dict[str, str]:
        return board_lineage(self.session_dir(session_key), board)

    async def write(
        self, session_key: str, board: Board, *, previous: Board | None = None, start_seq: int = 0
    ) -> dict[str, Any]:
        return await _finish_write(self._write(session_key, board, previous=previous, start_seq=start_seq))

    async def _write(
        self, session_key: str, board: Board, *, previous: Board | None, start_seq: int = 0
    ) -> dict[str, Any]:
        result = await asyncio.to_thread(
            save_board, self.session_dir(session_key), board, previous=previous, start_seq=start_seq
        )
        upserted = set(result.upserted)
        payload: dict[str, Any] = {
            "session_key": session_key,
            "change_seq": result.change_seq,
            "upserted_groups": board_to_dict(Board([g for g in board.groups if g.id in upserted], []))["groups"],
            "removed_groups": list(result.removed),
        }
        if result.unassigned_changed:
            payload["unassigned"] = board_to_dict(Board([], board.unassigned))["unassigned"]
        if result.board_epoch is not None:
            payload["board_epoch"] = result.board_epoch
        payload["lineage"] = self.lineage(session_key, board)
        await self._announce_board(payload)
        return payload

    async def _announce_board(self, payload: dict[str, Any]) -> None:
        sink = self._sink
        if sink is None:
            return
        session_key = payload["session_key"]
        try:
            await sink(session_key, {"type": "tasks.board_updated", "payload": payload})
        except Exception:
            logger.opt(exception=True).warning("Task board update for {} could not be announced", session_key)

    def updating(self, session_key: str) -> bool:
        """Whether a post-turn update for this conversation is queued or running."""
        return self._updating.get(session_key, 0) > 0

    async def begin_update(self, session_key: str) -> None:
        """Count an update in, announcing the first; the count moves before the await so a
        cancelled announcement still leaves an ``end_update`` to balance it."""
        count = self._updating.get(session_key, 0)
        self._updating[session_key] = count + 1
        if count == 0:
            await self._announce_updating(session_key, True)

    async def end_update(self, session_key: str) -> None:
        """Count an update out, announcing the end only when the last one leaves; an end
        with no matching begin is ignored."""
        count = self._updating.get(session_key, 0)
        if count == 0:
            return
        if count > 1:
            self._updating[session_key] = count - 1
            return
        self._updating.pop(session_key)
        await self._announce_updating(session_key, False)

    async def _announce_updating(self, session_key: str, updating: bool) -> None:
        sink = self._sink
        if sink is None:
            return
        payload = {"session_key": session_key, "updating": updating}
        try:
            await sink(session_key, {"type": "tasks.board_updating", "payload": payload})
        except Exception:
            logger.opt(exception=True).warning("Task board updating state for {} could not be announced", session_key)

    async def reset(self, session_key: str) -> None:
        """Empty the board and its derived recall cache, as clearing the conversation does."""
        async with self.lock(session_key):
            self._generation[session_key] = self.generation(session_key) + 1
            self._shown.pop(session_key, None)
            await _finish_write(self._reset(session_key))

    async def _reset(self, session_key: str) -> None:
        session_dir = self.session_dir(session_key)
        save_notes(session_dir, [])
        remove_embeddings(session_dir)
        try:
            previous = self.load(session_key)
            await self._write(session_key, Board([], []), previous=previous)
        except OSError as exc:
            if not (session_dir / BOARD_DB_FILENAME).is_file():
                raise
            if is_foreign_database(exc):
                # A database this build cannot open, or one whose schema it does not
                # know, may be a newer board: the clear is refused, not unlinked.
                raise
            logger.warning("Task board database for {} could not be reset in place; recreating: {}", session_key, exc)
            # The epoch lets clients discard their old snapshot even if the sequence restarts.
            start_seq = read_change_seq(session_dir)
            set_aside_unusable(session_dir, exc)
            reset_board(session_dir)
            await self._write(session_key, Board([], []), previous=None, start_seq=start_seq)
        files.remove(session_dir / LEGACY_BOARD_FILENAME)

    def on_session_deleted(self, session_key: str, removed: bool, *, session_dir: Path | None = None) -> None:
        """The session store's delete observer: the board and its notes go with the
        conversation, so one that later takes the same key starts with none.
        The delete handlers hold the write lock while the store calls this observer.
        The generation change turns away a post-turn update still in its model call.

        The store calls it with the outcome of every delete it is asked for. One the disk
        refused leaves the transcript, and the conversation with it, so its board stays;
        one with no transcript to remove -- never saved, or gone already -- still takes
        an orphaned board along. ``session_dir`` is where the store found the session
        before the transcript went: asked now, it would name this process's own group
        for one another process filed under its project's slug."""
        if not removed and self._sessions.exists(session_key):
            return
        self._generation[session_key] = self.generation(session_key) + 1
        self._shown.pop(session_key, None)
        reset_board(session_dir if session_dir is not None else self.session_dir(session_key))

    async def drop_turns(self, session_key: str, removed: set[str]) -> Board:
        """Drop what the board recorded for the turns an undo removed.

        An update still running for an undone turn finds the turn marked and
        writes nothing.
        """
        async with self.lock(session_key):
            self._dropped.setdefault(session_key, set()).update(removed)
            board = self.load(session_key)
            kept = drop_turns(board, removed)
            if board_to_dict(kept, revisions=True) != board_to_dict(board, revisions=True):
                await self.write(session_key, kept, previous=board)
        return kept

    async def ignore_question(self, session_key: str, group_id: str, step_id: str, question: str) -> dict[str, Any]:
        """The reader sets one question aside; nothing is written when the step no longer lists it."""
        async with self.lock(session_key):
            session_dir = self.session_dir(session_key)
            now_ms = self.now_ms()

            def change() -> tuple[WriteResult, TaskGroup | None, str | None]:
                result, group = ignore_question_with_group(session_dir, group_id, step_id, question, now_ms=now_ms)
                return result, group, group.title if group is not None else None

            return await _finish_write(self._apply_reader_change(session_key, session_dir, change, question))

    async def set_status(self, session_key: str, group_id: str, status: str) -> dict[str, Any]:
        """The reader's two actions: mark a group completed, or reopen it."""
        if status not in READER_STATUSES:
            raise UpdateRejectedError(f"a group can only be marked completed or reopened, not {status!r}")
        async with self.lock(session_key):
            session_dir = self.session_dir(session_key)
            now_ms = self.now_ms()

            def change() -> tuple[WriteResult, TaskGroup | None, str | None]:
                result, group, prior_status = set_group_status_with_group(session_dir, group_id, status, now_ms=now_ms)
                # Ignore on a waiting group with no question sets the whole group aside.
                title = group.title if prior_status == "needs_you" and status == "idle" else None
                return result, group, title

            return await _finish_write(self._apply_reader_change(session_key, session_dir, change))

    async def _apply_reader_change(
        self,
        session_key: str,
        session_dir: Path,
        change: Callable[[], tuple[WriteResult, TaskGroup | None, str | None]],
        question: str | None = None,
    ) -> dict[str, Any]:
        result, group, title = await asyncio.to_thread(change)
        payload = _reader_delta(session_key, result, group)
        if result.upserted:
            await self._announce_board(payload)
        if title is not None:
            await asyncio.to_thread(add_note, session_dir, title, question)
        return payload

    async def move_on(self, session_key: str, group_id: str) -> None:
        """The reader's next message moves this group on; ``KeyError`` for a group the board lacks."""
        async with self.lock(session_key):
            group = next((g for g in self.load(session_key).groups if g.id == group_id), None)
            if group is None:
                raise KeyError(group_id)
            add_move_on(self.session_dir(session_key), group.id, group.title, group.summary)

    def turn_notes(self, session_key: str) -> list[str]:
        """The reader's notes -- set-asides and a move-on -- the turn being assembled is
        told of, remembered as shown until that turn acknowledges them; read again
        within it, they stay."""
        notes = load_notes(self.session_dir(session_key))
        self._shown[session_key] = notes
        return [note_line(n) for n in notes]

    async def ack_turn_notes(self, session_key: str) -> list[Note]:
        """A turn that showed the notes has run: drop those, keep any made since, and
        return them as the turn was shown them -- a Move on made meanwhile replaces its
        note, but the turn that ran was about the group it was told of. The turn awaits
        this after its reply, so a write the disk refuses is logged, not raised: the
        notes stay, and the next turn is shown them again."""
        shown = self._shown.pop(session_key, [])
        if not shown:
            return []
        last = max(n.seq for n in shown)
        async with self.lock(session_key):
            directory = self.session_dir(session_key)
            try:
                save_notes(directory, [n for n in load_notes(directory) if n.seq > last])
            except OSError as exc:
                logger.warning("Task board notes for {} were not acknowledged: {}", session_key, exc)
        return shown


def remove_unheard(
    service: TaskBoardService | None, session_key: str, session_dir: Path, *, transcript_kept: bool
) -> None:
    """Take a deleted conversation's board and notes along where no board service heard the
    delete -- no host in this process, or the board off -- the way the service's observer
    takes them where one did. ``session_dir`` is the directory resolved before the transcript
    went; a transcript the disk kept is a conversation still there, and its board stays.

    The transcript is gone by then, so a board that cannot be removed is logged, not raised."""
    if service is not None or transcript_kept:
        return
    try:
        reset_board(session_dir)
    except OSError as exc:
        logger.warning("session delete: the task board of {} stays in {}: {}", session_key, session_dir, exc)


async def reset_for(service: TaskBoardService | None, session_key: str, session_dir: Path) -> None:
    """Empty a conversation's board and notes, as every clear of it does -- `/new` and
    ``session.clear`` alike. Through the host's service when one runs here, since the clear
    it records turns away an update still on its way; on disk when none does.

    The messages are gone by the time this runs, so a board that cannot be emptied is
    logged rather than raised: an error would report a clear that happened as failed."""
    try:
        if service is not None:
            await service.reset(session_key)
        else:
            reset_board(session_dir)
    except OSError as exc:
        logger.warning("Task board for {} could not be emptied with its conversation: {}", session_key, exc)
