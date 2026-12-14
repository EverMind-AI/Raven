"""One sub-agent instance's own conversation, kept for the whole conversation.

A call record answers "what was this one dispatch", and an instance outlives it:
a stateful agent resumed under the same handle spans many calls, and those calls
arrive through three different lanes -- ``spawn``, a DAG node, and a direct chat
-- each of which writes its own record directory. So an instance's conversation
was only ever readable by walking three directory shapes and stitching them
together in the right order, which nothing did.

This module gives an instance one home per conversation, beside the rest of that
conversation's sub-agent history:

``<session_dir>/subagents/instances/<agent>/<handle>.jsonl``
    The instance's conversation, in the *same format* as the session log at
    ``sessions/<group>/<chat_id>.jsonl`` -- a ``_type: "metadata"`` header, then
    untagged message rows, plus a ``_type: "repair"`` marker when an append
    terminates a trailing line that does not parse. A complete record that only
    lost its newline, and a tail that is only whitespace, are closed without
    that marker. A repair cut short -- the separator without its marker, or a
    marker that does not finish -- is completed on the next append. The
    handover gate treats the marker as damage and does not hand the log over
    as complete history.
    Anything that can read a raven session can read a sub-agent instance's
    session.

The wire frames behind those turns are deliberately *not* copied here. They are
already written, in full and in order, by :mod:`raven.acp_client.journal`, and a
per-instance copy was measured to hold no record the journal did not: 47 records
against 47, for 78x the transcript's bytes. What such a copy would have added is
reach -- the journal lives in the audit store, outside any workspace a sub-agent
can read -- and nothing asks for that today. A call's record still names the
journal and the byte range it occupied, so the frames remain findable.

Local file I/O rather than the DAG core's file backend, even on the DAG lane:
this is a session-level artifact outside any run directory, written the way
``SpawnRecord`` and ``DirectChatRecord`` beside it already write, and the only
backend that exists is the local one.

Nothing here may fail a run. Every write is best-effort and every failure is a
log line.
"""

from __future__ import annotations

import json
import os
from datetime import datetime
from pathlib import Path
from typing import Any

from loguru import logger

from raven.agent.subagent.instance_paths import stored_instance_path
from raven.session.transcript import parse_transcript_record
from raven.utils.paths import safe_path_segment
from raven.utils.portable_lock import file_lock

_INSTANCES_DIRNAME = "instances"
_REPAIR_RECORD = json.dumps({"_type": "repair"}).encode("utf-8")


def instance_root(session_dir: Path, agent: str) -> Path:
    """Where one agent's instance logs live in a conversation. Not created here."""
    return Path(session_dir) / "subagents" / _INSTANCES_DIRNAME / safe_path_segment(agent)


def transcript_path(session_dir: Path, agent: str, handle: str) -> Path:
    """The instance's conversation, in the session log's own format.

    Former names share the most recently written log, so a continued turn lands
    beside the latest history instead of opening a second instance log.
    """
    filename = f"{safe_path_segment(handle)}.jsonl"
    return stored_instance_path(Path(session_dir) / "subagents" / _INSTANCES_DIRNAME, agent, filename)


def _header(*, session_key: str, agent: str, handle: str, kind: str, title: str = "") -> dict[str, Any]:
    """The opening record, in the shape a session log opens with.

    ``key`` names the instance rather than the conversation, so two instances of
    one agent in one conversation are not two files claiming the same key.
    ``opened_by`` is the lane that created the file and not a claim about the
    rest of it: an instance is reached through several, which is the reason this
    file exists.

    ``title`` is what this instance is for -- a node's ``node_summary``, a
    spawn's ``task_summary``, or, for an instance the reader started themselves
    and so has no dispatch behind it, the first line of the message that opened
    it, by the rule a conversation with no title is named by. It belongs on the
    header rather than on the turn because it describes the instance, and it
    lives here rather than in the instance registry because this file is already
    addressed by ``(agent, handle)``: a reader that has a registry row has the
    key to this file, while the registry would have to carry a copy that every
    status write could drop. Omitted only when there was nothing to name it
    from -- the reader then falls back to the handle rather than showing an
    empty line.
    """
    now = datetime.now().isoformat()
    meta: dict[str, Any] = {
        "session_key": session_key,
        "agent": agent,
        "handle": handle,
        "opened_by": kind,
    }
    if title:
        meta["title"] = title
    return {
        "_type": "metadata",
        "key": f"{session_key}#{agent}/{handle}",
        "created_at": now,
        "updated_at": now,
        "metadata": meta,
    }


def _append(path: Path, records: list[dict[str, Any]], *, header: dict[str, Any]) -> None:
    """Append ``records``, writing ``header`` first if the file is new.

    Called with no records to write the header alone, which is how an instance
    gets a name before it has said anything. On a file that already exists that
    call is a no-op: the header is written once, by whichever lane opened the
    instance.
    """
    lines = [json.dumps(r, ensure_ascii=False, default=str) + "\n" for r in records]
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        # The header-only-on-a-new-file check must sit inside the cross-process
        # lock, or two first writers both prepend a header. Same sidecar
        # convention as atomic_io's helpers.
        with file_lock(path.parent / ".lock" / (path.name + ".lock")):
            has_content = path.exists() and path.stat().st_size > 0
            if has_content and not lines:
                return
            # A crash can leave the last record unterminated. Close it before
            # the next turn. A tail that does not parse gets a repair marker;
            # a complete record that only lost its newline, or a whitespace-only
            # tail, does not, because the handover gate treats the marker as damage.
            prefix = _trailing_repair(path) if has_content else ""
            # Write LF on every platform; the tail repair also accepts CRLF from earlier writers.
            with path.open("a", encoding="utf-8", newline="\n") as handle:
                if prefix:
                    handle.write(prefix)
                if not has_content:
                    handle.write(json.dumps(header, ensure_ascii=False) + "\n")
                handle.writelines(lines)
                handle.flush()
                os.fsync(handle.fileno())
    except OSError as exc:
        logger.warning("Subagent instance log {} could not be appended: {}", path, exc)


def _newline_offsets(fh, size: int, limit: int) -> list[int]:
    """Offsets of the last ``limit`` newlines, oldest first."""
    found: list[int] = []
    pos = size
    while pos > 0 and len(found) < limit:
        chunk_start = max(0, pos - 4096)
        fh.seek(chunk_start)
        chunk = fh.read(pos - chunk_start)
        search_end = len(chunk)
        while len(found) < limit:
            newline = chunk.rfind(b"\n", 0, search_end)
            if newline == -1:
                break
            found.append(chunk_start + newline)
            search_end = newline
        pos = chunk_start
    found.reverse()
    return found


def _read_tail(fh, size: int) -> tuple[bytes | None, bytes, bool, bool]:
    """``(previous, last, ends_with_newline, previous_is_first)``.

    ``previous`` is ``None`` when ``last`` is the first line. Neither line
    includes its terminating newline; a ``\\r`` before it stays on the line.
    """
    offsets = _newline_offsets(fh, size, 3)
    ends = bool(offsets) and offsets[-1] == size - 1
    if ends:
        start = offsets[-2] + 1 if len(offsets) >= 2 else 0
        last_end = offsets[-1]
        prev_start = offsets[-3] + 1 if len(offsets) >= 3 else 0
    else:
        start = offsets[-1] + 1 if offsets else 0
        last_end = size
        prev_start = offsets[-2] + 1 if len(offsets) >= 2 else 0
    fh.seek(start)
    last = fh.read(last_end - start)
    if start == 0:
        return None, last, ends, False
    fh.seek(prev_start)
    previous = fh.read(start - 1 - prev_start)
    return previous, last, ends, prev_start == 0


def _record_parses(line: bytes, *, first: bool) -> bool:
    try:
        parse_transcript_record(line, first=first)
    except (UnicodeDecodeError, json.JSONDecodeError):
        return False
    return True


def _trailing_repair(path: Path) -> str:
    """Text to write before the next records when the tail is not a closed record.

    A complete record that only lost its newline is terminated and left
    unmarked. A whitespace-only tail is closed the same way: it is not
    damage. A tail that does not parse is terminated and followed by a
    repair marker, which is what lets a strict reader skip that line. A
    repair that was cut short is finished instead of started again: a
    separator without its marker gets the marker, and a partial marker
    that ends the file without its newline is completed in place when the
    line before it does not parse, so the torn line stays immediately
    followed by one marker. A newline-terminated partial marker after an
    unparseable line is rewritten to the whole marker in place, so that
    line's next non-empty record is the marker too. A partial marker after
    a parseable line is not completed in place; a whole marker follows it
    on the next line. CRLF line endings are matched like LF, including a
    partial marker cut between ``\\r`` and ``\\n``. When the tail cannot be
    read, a newline and repair marker are written so strict readers can still
    skip an unobserved torn line. ``""`` when the file already ends on a
    closed record.
    """
    try:
        with path.open("rb") as fh:
            size = fh.seek(0, os.SEEK_END)
            if not size:
                return ""
            previous, last, ends, previous_first = _read_tail(fh, size)
    except OSError:
        return "\n" + _REPAIR_RECORD.decode("ascii") + "\n"
    marker = _REPAIR_RECORD.decode("ascii")
    if not last.strip():
        return "" if ends else "\n"
    line = last[:-1] if last.endswith(b"\r") else last
    if line == _REPAIR_RECORD:
        return "" if ends else "\n"
    # A partial marker sits on its own line only after the torn record. Completing
    # it in place keeps that torn line's next non-empty record the marker. A torn
    # record that merely shares the marker's first bytes is left for the branch
    # below: its previous line still parses.
    if (
        previous is not None
        and 0 < len(line) < len(_REPAIR_RECORD)
        and _REPAIR_RECORD.startswith(line)
        and not _record_parses(previous, first=previous_first)
    ):
        suffix = _REPAIR_RECORD[len(line) :].decode("ascii") + "\n"
        if not ends:
            if len(line) == len(last):
                return suffix
            try:
                with path.open("r+b") as fh:
                    fh.truncate(size - 1)
            except OSError:
                return marker + "\n"
            return suffix
        try:
            with path.open("r+b") as fh:
                line_ending = 2 if last.endswith(b"\r") else 1
                fh.truncate(size - line_ending - len(line))
        except OSError:
            return marker + "\n"
        return marker + "\n"
    if _record_parses(line, first=previous is None):
        return "" if ends else "\n"
    if ends:
        return marker + "\n"
    return "\n" + marker + "\n"


def build_turn(
    *,
    prompt: str | None = None,
    messages: list[dict[str, Any]] | None = None,
    answer: str | None = None,
    error: str | None = None,
) -> list[dict[str, Any]]:
    """One finished turn as message rows: what was asked, what the run did on
    the way where the transport could see it, and what came back.

    Separate from :func:`append_turn` because a second caller needs the same
    rows without writing them: a sub-agent the host extracts memories *for*
    hands this turn to everos. Sharing the recipe is the point -- if the two
    drifted, the extracted memory would describe a conversation that no log on
    disk agrees with, and nothing would notice.
    """
    turn: list[dict[str, Any]] = []
    if prompt is not None:
        turn.append({"role": "user", "content": prompt, "timestamp": datetime.now().isoformat()})
    turn.extend(m for m in (messages or []) if isinstance(m, dict))
    if answer is not None:
        turn.append({"role": "assistant", "content": answer, "timestamp": datetime.now().isoformat()})
    if error is not None:
        turn.append({"role": "assistant", "content": f"[failed] {error}", "timestamp": datetime.now().isoformat()})
    return turn


def open_instance_log(
    session_dir: Path | None,
    *,
    agent: str,
    handle: str,
    session_key: str,
    kind: str = "",
    title: str = "",
) -> None:
    """Name this instance now, before it has said anything.

    The header used to be written by the first ``append_turn``, and that lands
    when the dispatch *finishes*. Until then ``instance_title`` read a file that
    did not exist and answered ``""``, so every surface that heads a panel by
    what the instance was dispatched for fell back to the handle -- an id -- for
    exactly as long as the run was still going, which is when a reader is
    watching it.

    A no-op once the file exists. The first lane to open an instance names it;
    a later dispatch of the same handle joins that conversation rather than
    renaming it, which is the rule ``append_turn`` already followed.

    Typed loosely and failing silently for the reason the rest of this module
    is: an audit trail must never take down the run it describes.
    """
    if session_dir is None or not agent or not handle:
        return
    header = _header(session_key=session_key, agent=agent, handle=handle, kind=kind, title=title)
    _append(transcript_path(session_dir, agent, handle), [], header=header)


def append_turn(
    session_dir: Path | None,
    *,
    agent: str,
    handle: str,
    session_key: str,
    kind: str = "",
    title: str = "",
    prompt: str | None = None,
    messages: list[dict[str, Any]] | None = None,
    answer: str | None = None,
    error: str | None = None,
) -> list[dict[str, Any]]:
    """Add one finished turn to this instance's conversation, and return it.

    The transcript grows by the turn as a conversation does: what was asked, what
    the run did on the way where the transport could see it, and what came back.
    A failed turn is appended too, as the error it ended with -- the run whose
    record is worth having is the one that went wrong.

    Returns the turn it just logged (empty when nothing was written), so a
    caller that also has to hand this call's conversation to everos for
    extraction reads back exactly what landed on disk instead of building its
    own copy that could drift from it.
    """
    if session_dir is None or not agent or not handle:
        return []
    turn = build_turn(prompt=prompt, messages=messages, answer=answer, error=error)

    header = _header(session_key=session_key, agent=agent, handle=handle, kind=kind, title=title)
    _append(transcript_path(session_dir, agent, handle), turn, header=header)
    return turn


def instance_title(session_dir: Path, agent: str, handle: str) -> str:
    """What this instance was dispatched for, or ``""``.

    Only the header is read: it is the first line of the file, so this costs one
    small read however long the conversation got.
    """
    path = transcript_path(session_dir, agent, handle)
    try:
        # Binary, so that a torn record further down is not decoded with the header.
        with path.open("rb") as fh:
            first = fh.readline()
    except OSError:
        return ""
    try:
        row = json.loads(first.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError):
        return ""
    if not isinstance(row, dict) or row.get("_type") != "metadata":
        return ""
    meta = row.get("metadata")
    title = meta.get("title") if isinstance(meta, dict) else None
    return title if isinstance(title, str) else ""


def message_rows(session_dir: Path, agent: str, handle: str) -> list[dict[str, Any]]:
    """This instance's message rows, header skipped; empty when it has none.

    Rows rather than the file's existence, because the two differ: a crash
    between the header write and the first row leaves a file that exists without
    holding a conversation. Anything deciding whether this instance has a
    conversation on record has to ask that question, and asking it here is what
    keeps one answer to it.

    Tagged records (the header and any repair marker) are skipped; everything
    else is a message, which is what makes this the same grammar as a session
    log. A line that will not parse is skipped rather than fatal, for the reason
    ``_map_to_wire`` skips a malformed stored message: one bad line must not
    empty a conversation.

    The file is opened in binary and each line is decoded on its own. A line
    that is not valid UTF-8, including a tail cut inside a multi-byte
    character, is skipped, as is a line that is not valid JSON. Unlike
    ``transcript_records``, this reader does not re-raise
    ``UnicodeDecodeError`` when the next non-empty line is not a repair
    marker.
    """
    rows: list[dict[str, Any]] = []
    try:
        # Decoded line by line: a record cut inside a multibyte character
        # must cost that line only.
        with transcript_path(session_dir, agent, handle).open("rb") as fh:
            for line in fh:
                if not line.strip():
                    continue
                try:
                    row = json.loads(line.decode("utf-8"))
                except (UnicodeDecodeError, json.JSONDecodeError):
                    continue
                if isinstance(row, dict) and "_type" not in row and row.get("role"):
                    rows.append(row)
    except OSError:
        return []
    return rows


__all__ = [
    "append_turn",
    "build_turn",
    "instance_root",
    "message_rows",
    "transcript_path",
]
