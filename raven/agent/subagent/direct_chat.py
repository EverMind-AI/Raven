"""One direct chat's on-disk record, and the handoff it owes the main agent.

A direct-chat turn is deliberately absent from the session transcript (the
whole point is to keep those exchanges out of the main agent's context), so
this directory is the only evidence it happened:

    <session_dir>/subagents/direct/<agent>/<handle>/
    |-- messages.json         resume state (raven/agent/subagent/instance_state.py)
    `-- <call_id>/            one turn: prompt.md, out.md, meta.json

A directory per turn, which the delegation surfaces no longer keep: their
artifacts are flat under ``nodes/``, keyed by an id the model chose. A direct
chat has no such id -- nobody names a turn to reference it later -- so the
minted ``call_id`` still does the addressing here, and ``make_call_id`` exists
for this tree alone.

A file name is never derived from a sub-agent's output, only from ids raven
mints itself -- the same invariant ``raven/agent/subagent/history.py`` states.
The handoff block relies on it: the block is prepended to user text, and it is
safe to leave unwrapped only because every byte in it is raven's own.
"""

from __future__ import annotations

import json
import os
import time
from collections.abc import Callable, Sequence
from pathlib import Path
from typing import Any, NamedTuple

from loguru import logger

from raven.agent.subagent.activity import persisted_output
from raven.agent.subagent.history import add_turn_to_instance_log, make_call_id, open_instance_log_for
from raven.agent.subagent.instance_paths import MESSAGES_FILENAME, stored_instance_path
from raven.utils.atomic_io import atomic_replace
from raven.utils.paths import safe_path_segment

_DIRECT_DIRNAME = "direct"


def direct_root(session_dir: Path, agent: str, handle: str) -> Path:
    """Where one instance's direct chat lives. Not created here.

    Former names share the latest saved messages, or the latest chat directory
    when none holds messages yet. No existing history is moved.
    """
    base = Path(session_dir) / "subagents" / _DIRECT_DIRNAME
    return stored_instance_path(base, agent, safe_path_segment(handle), state_file=MESSAGES_FILENAME)


class DirectTurnMeta(NamedTuple):
    """One direct turn, as the handoff block needs to describe it."""

    agent: str
    handle: str
    call_id: str
    directory: Path
    started_at_ms: int
    ended_at_ms: int | None
    status: str


class DirectChatCreation(NamedTuple):
    """One instance the user made by hand, as the handoff block describes it.

    Carries no directory: nothing is written for a creation but the registry
    row, because the record directories are made per turn and no turn has run
    (see ``SubagentManager.create_instance``).
    """

    agent: str
    handle: str
    created_at_ms: int


class NotAddressableError(RuntimeError):
    """A direct chat refused because of what the agent IS, not because of a fault.

    Distinct from every other failure on this path because it is the only one a
    caller can act on: the agent is switched off, or it is stateless and the
    task belongs in a spawn. Both sentences are written for the person who
    asked, and a surface that hands them a generic failure instead has thrown
    away the only useful thing it had.

    A type rather than a message match, because the surface has to make that
    distinction and ``raven.agent`` cannot import ``raven.rpc`` to make it
    itself (the "inner layers know no surface" contract). Subclasses
    ``RuntimeError`` so the callers that already catch that are unchanged --
    this narrows what a raise MEANS without narrowing what it is.
    """


class DirectChatError(RuntimeError):
    """A failed direct-chat turn, carrying that turn's ``DirectTurnMeta``.

    The per-session handoff list (what tells the main agent a direct chat
    happened) only ever learns about a turn from ``SubagentManager.chat``'s
    return value. A bare-raised backend exception would strand a failed
    turn's meta with nothing able to reach it, so the handoff would silently
    omit it forever. Raised chained (``from exc``) so the original
    exception's traceback still survives as ``__cause__``.
    """

    def __init__(self, meta: DirectTurnMeta) -> None:
        super().__init__(f"Direct chat turn {meta.call_id} failed (record at {meta.directory})")
        self.meta = meta


class DirectChatRecord:
    """One direct turn's record directory.

    ``open`` writes the prompt before the sub-agent is dispatched, so a turn the
    user abandons with Esc -- or one killed by a gateway restart -- still leaves
    what was asked. ``finish`` records the outcome, failures included.

    Every method swallows its own I/O errors, for the same reason
    ``SpawnRecord`` does: this is an audit trail, and losing it must never take
    down the turn it describes.
    """

    def __init__(
        self,
        directory: Path,
        *,
        agent: str,
        handle: str,
        started_at_ms: int,
        session_dir: Path | None = None,
        task: str | None = None,
    ) -> None:
        self.dir = directory
        self.agent = agent
        self.handle = handle
        self.started_at_ms = started_at_ms
        # Kept for the instance log: a direct turn is one turn of the same
        # conversation a spawn call started, and it lands in the same file.
        self.session_dir = session_dir
        self.task = task
        # What `finish` logged, for a caller that also has to hand this call's
        # conversation to everos. Empty until `finish` runs, and stays empty if
        # it returns early -- there is nothing to prime with in that case either.
        self.turn: list[dict[str, Any]] = []

    @classmethod
    def open(
        cls,
        session_dir: Path,
        *,
        agent: str,
        handle: str,
        task_id: str,
        task: str,
    ) -> "DirectChatRecord":
        started = int(time.time() * 1000)
        record = cls(
            direct_root(session_dir, agent, handle) / make_call_id(task_id),
            agent=agent,
            handle=handle,
            started_at_ms=started,
            session_dir=Path(session_dir),
            task=task,
        )
        try:
            record.dir.mkdir(parents=True, exist_ok=True)
            (record.dir / "prompt.md").write_text(task, encoding="utf-8")
            record._write_meta(
                {
                    "call_id": record.dir.name,
                    "agent": agent,
                    "handle": handle,
                    "status": "running",
                    "started_at_ms": started,
                }
            )
        except OSError as exc:
            logger.warning("Direct chat [{}] history could not be opened at {}: {}", task_id, record.dir, exc)
        # An instance the reader started themselves has no dispatch to take a
        # name from, so it is named by its opening message -- and named now, not
        # when the first turn ends, because the panel a reader is watching is the
        # one whose turn is still running. Outside the try above, which guards the
        # record directory: the instance log is a separate file with its own
        # failure handling.
        #
        # From the identity in hand, not re-read from the meta this call just
        # wrote. The two subtrees fail independently -- a file where
        # `subagents/direct` wants a directory takes the record down while the
        # sibling instance log stays perfectly writable -- and reading the identity
        # back through the failed one made the log's fate depend on the record's,
        # which is the separation the paragraph above exists to keep.
        open_instance_log_for(
            record.session_dir,
            meta={"agent": agent, "handle": handle},
            kind="direct",
            prompt=task,
        )
        return record

    def finish(
        self,
        *,
        status: str,
        output: str | None = None,
        error: str | None = None,
        activity: Any = None,
        ending: Any = None,
        require_saved: bool = False,
    ) -> None:
        """Record the turn's outcome; ``ending`` is its Run Ending, kept beside ``status``."""
        try:
            if not self.dir.is_dir():
                if require_saved:
                    raise FileNotFoundError(self.dir)
                return
            # The whole answer rather than the capped value handed back, for the
            # reason ``SpawnRecord.finish`` writes it that way: this directory is
            # the only evidence a direct turn happened.
            if (whole := persisted_output(activity, output)) is not None:
                (self.dir / "out.md").write_text(whole, encoding="utf-8")
            if error is not None:
                (self.dir / "error.md").write_text(error, encoding="utf-8")
            meta = self._read_meta()
            if require_saved and not meta:
                raise OSError("The original task metadata is unavailable.")
            meta.update(status=status, ended_at_ms=int(time.time() * 1000))
            if ending is not None:
                meta["ending"] = ending.as_meta()
            if activity is not None:
                meta.update(getattr(activity, "as_meta", dict)() or {})
                transcript = getattr(activity, "transcript", None)
                if isinstance(transcript, list) and transcript:
                    (self.dir / "transcript.jsonl").write_text(
                        "".join(json.dumps(m, ensure_ascii=False) + "\n" for m in transcript),
                        encoding="utf-8",
                    )
            self._write_meta(meta)
        except OSError as exc:
            if require_saved:
                raise
            logger.warning("Direct chat history at {} could not be finished: {}", self.dir, exc)
        self.turn = add_turn_to_instance_log(
            self.session_dir,
            meta={**self._read_meta(), "agent": self.agent, "handle": self.handle},
            prompt=self.task,
            output=output,
            error=error,
            activity=activity,
            kind="direct",
        )

    def meta(self) -> DirectTurnMeta:
        """This turn as the handoff describes it, read back from disk."""
        raw = self._read_meta()
        return DirectTurnMeta(
            agent=self.agent,
            handle=self.handle,
            call_id=self.dir.name,
            directory=self.dir,
            started_at_ms=int(raw.get("started_at_ms") or self.started_at_ms),
            ended_at_ms=raw.get("ended_at_ms"),
            status=str(raw.get("status") or "running"),
        )

    def _read_meta(self) -> dict[str, Any]:
        try:
            return json.loads((self.dir / "meta.json").read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            return {}

    def _write_meta(self, meta: dict[str, Any]) -> None:
        # Same reason SpawnRecord._write_meta locks: the panel polls this file
        # while `open` and `finish` each rewrite it.
        atomic_replace(self.dir / "meta.json", json.dumps(meta, ensure_ascii=False, indent=2))


# "activity" rather than "chats": the block also reports an instance the user
# created and has not spoken to, which under the narrower wording reads as a
# contradiction to the model acting on it.
_HANDOFF_HEADER = "[subagent direct chat activity since your last turn]"


def _utc(ms: int) -> str:
    """Epoch ms as UTC ISO-8601. The block is read by a model, which cannot map
    an epoch integer onto the user's sense of "just now"."""
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(ms / 1000))


_Entry = DirectTurnMeta | DirectChatCreation


class DirectChatHandoff:
    """The direct-chat activity a session owes its main agent, and its block.

    Held by the runtime rather than the client: the runtime is what wrote the
    records, so it is what knows which ones the main agent has not been told
    about, and the list survives a client restart. A client reads only the
    count, to draw a hint.

    An entry is appended as each direct turn lands, not on mode exit -- the user
    may enter and leave an instance repeatedly, or go straight back to the main
    conversation without leaving at all.

    An instance the user creates is an entry in its own right, not merely a line
    on a turn that follows it: the case worth reporting is precisely the one
    where nothing has been said to it yet, which no turn would carry.

    The rendered block is prepended straight to the user's own text, with no
    ``wrap_untrusted`` around it (contrast sub-agent tool output elsewhere in
    this codebase). That is safe only because every byte here is raven-minted,
    never sub-agent output: agent names come from config, handles from the
    registry, call ids from ``make_call_id``, and path segments are sanitized
    through ``safe_path_segment``. A user-created instance keeps that true: its
    handle is minted by ``mint_handle``, never typed. A future field that echoes
    a sub-agent's own reply text -- or a user-supplied handle -- would break this
    invariant and must not be added here.
    """

    def __init__(self, live: "Callable[[str], Sequence[tuple[str, str, int]]] | None" = None) -> None:
        self._pending: dict[str, list[_Entry]] = {}
        # ``(agent, handle, started_at_ms)`` for the direct chats of a session
        # answering right now. The entries above are appended as turns land, so
        # a turn still running is invisible to them, and an instance five
        # minutes into answering the user was reported as "no turns yet" -- and
        # dispatched to (2026-09-08). Read at take time, so the block says what
        # is true at the moment the main agent reads it.
        self._live = live

    def record(self, session_key: str, meta: DirectTurnMeta) -> None:
        self._pending.setdefault(session_key, []).append(meta)

    def record_created(self, session_key: str, creation: DirectChatCreation) -> None:
        self._pending.setdefault(session_key, []).append(creation)

    def pending_count(self, session_key: str) -> int:
        return len(self._pending.get(session_key, ()))

    def take(self, session_key: str) -> str | None:
        """The rendered block, clearing the list. ``None`` when nothing is pending.

        Take-and-clear is what stops one segment being reported twice. The empty
        case returns before touching anything: this runs on every ordinary user
        turn, so it has to be free when there is nothing to say.
        """
        entries = self._pending.pop(session_key, None) or []
        live = list(self._live(session_key)) if self._live is not None else []
        if not entries and not live:
            return None
        return self._render(entries, live)

    def _render(self, entries: list["_Entry"], live: "Sequence[tuple[str, str, int]]" = ()) -> str:
        grouped: dict[tuple[str, str], list[_Entry]] = {}
        for entry in entries:
            grouped.setdefault((entry.agent, entry.handle), []).append(entry)
        answering = {(agent, handle): started for agent, handle, started in live}
        for key in answering:
            grouped.setdefault(key, [])

        lines = [_HANDOFF_HEADER]
        for (agent, handle), group in grouped.items():
            lines.append(f"{agent} / {handle}")
            turns = [e for e in group if isinstance(e, DirectTurnMeta)]
            started = answering.get((agent, handle))
            for creation in (e for e in group if isinstance(e, DirectChatCreation)):
                # Said explicitly, because an instance sitting unused is what the
                # main agent can act on and an absent turn line does not say it.
                # Unused and theirs: the user made it to speak to, so it takes a
                # task of the main agent's only on the user's word.
                unused = "" if turns or started is not None else ", no turns yet; theirs to speak to first"
                lines.append(f"  created by the user at {_utc(creation.created_at_ms)}{unused}")
            if started is not None:
                # The one line the pending entries cannot carry: the instance is
                # answering the user now. Dispatching to it would queue behind
                # that turn and re-label it on every surface as the new task's.
                lines.append(
                    f"  answering the user since {_utc(started)} -- still running; "
                    "it is the user's conversation, do not spawn onto it or reuse its handle until it has finished"
                )
            if not turns:
                # No turn has run, so no record directory exists to name. The
                # same reason the missing-record branch below exists.
                continue
            lines.append(f"  {self._span(turns)}")
            root = turns[0].directory.parent
            lines.append(f"  {root}{os.sep}")
            for turn in turns:
                if not turn.directory.is_dir():
                    # The record was never written (a full or read-only disk when
                    # the turn opened) -- naming prompt.md/out.md here would hand
                    # the main agent paths to files that don't exist.
                    lines.append(f"    {turn.call_id} (record unavailable)")
                    continue
                if turn.ended_at_ms is None:
                    # Still running: finish has not written an outcome yet.
                    files = "prompt.md"
                else:
                    # Name only the files finish wrote. out.md exists when the
                    # turn produced text; a failure writes error.md instead, and
                    # a cancellation writes neither. Naming a missing out.md
                    # sends the main agent into FileNotFoundError and leaves the
                    # reason in error.md unread.
                    present = [
                        name for name in ("prompt.md", "out.md", "error.md") if (turn.directory / name).is_file()
                    ]
                    if not present:
                        lines.append(f"    {turn.call_id} (record unavailable)")
                        continue
                    files = present[0] if len(present) == 1 else "{" + ",".join(present) + "}"
                lines.append(f"    {turn.call_id}/{files}")
        return "\n".join(lines)

    @staticmethod
    def _span(turns: list[DirectTurnMeta]) -> str:
        count = f"{len(turns)} turn{'s' if len(turns) != 1 else ''},"
        start = _utc(turns[0].started_at_ms)
        unlanded = [t for t in turns if t.ended_at_ms is None]
        last_end = max((t.ended_at_ms for t in turns if t.ended_at_ms is not None), default=None)
        if last_end is None:
            return f"{count} {start} (running at handoff time)"
        span = f"{count} {start} -> {_utc(last_end)}"
        return f"{span} ({len(unlanded)} running at handoff time)" if unlanded else span


__all__ = [
    "DirectChatCreation",
    "DirectChatError",
    "NotAddressableError",
    "DirectChatHandoff",
    "DirectChatRecord",
    "DirectTurnMeta",
    "direct_root",
]
