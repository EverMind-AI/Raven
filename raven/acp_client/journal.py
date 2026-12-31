"""Every frame of one ACP connection, in wire order, on disk.

The turn collector in :mod:`raven.acp_client.acp_agent` records the
notifications routed to one session. That is what a reader of a delegated run
wants, and it is not the same thing as what crossed the wire. Four classes of
traffic never reached it, each invisible in a different way:

- **The agent's own requests.** ``session/request_permission`` is answered
  automatically and unattended (see :mod:`raven.acp_client.permissions`), so
  nothing anywhere could say what raven approved on a sub-agent's behalf.
- **Raven's outbound frames.** Which session was resumed, whether a cancel was
  sent, what the prompt actually was.
- **Notifications for a session no longer attached.** The router drops them with
  a debug line; a late ``usage_update`` after a turn settles is the ordinary
  case, and there was no record it ever arrived.
- **stderr.** An adapter has been measured reporting a fatal provider error
  there while the protocol still answered ``stopReason: end_turn``.

A journal is per connection rather than per call because an ACP session is: one
process serves every session of one agent, and the ``initialize`` handshake that
opens it belongs to no single call. A call names the byte range it occupied
instead, so its own record still points at exactly its own traffic.

On disk rather than in memory because "complete" and "bounded" cannot both hold
for a list -- a connection lives as long as the raven process, and one turn's
frames can run to megabytes. Bounded here means a byte ceiling per connection,
and reaching it is written down (:data:`_TRUNCATED`) rather than left to look
like a connection that went quiet.

Nothing here may fail a run: every write is best-effort, and a journal that
cannot open its file downgrades to recording nothing rather than raising into
the read loop.
"""

from __future__ import annotations

import json
import os
import shutil
import time
from copy import deepcopy
from dataclasses import fields, is_dataclass, replace
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, TextIO

from loguru import logger

from raven.acp_client.acp_dialects.base import content_texts
from raven.mcp.transport import endpoint_label

_OFF = {"0", "false", "off", "no"}

MAX_BYTES = 64 * 1024 * 1024
"""Ceiling per connection. Generous because the file is the audit record and a
truncated one answers fewer questions than a large one; bounded because a
long-lived connection would otherwise grow without limit."""

KEEP_DAYS = 90
"""How many days of journals survive. The existing artifact store has no reclaim
policy at all and had grown to gigabytes on a developer machine, so this one
states a policy rather than inheriting that. Ninety days keeps a quarter of
history for replay at roughly ten megabytes a day; the wire journal is the only
record that can reconstruct what an external run actually saw, and a converted
step span cannot replace it."""

_TRUNCATED = "truncated"
_DIR_NAME = "acp-frames"
_FLUSH_BYTES = 16 * 1024
_FLUSH_INTERVAL_S = 0.25

FRAME = "acp_frame"
CALL = "acp_call"
MARKER = "acp_marker"
"""Record discriminators, in the shape a raven session transcript already uses.

The session log at ``sessions/<group>/<chat_id>.jsonl`` tags its header record
``_type: "metadata"`` and leaves message rows untagged, so a ``_type`` on every
frame record puts these files in the same grammar as the conversation they
belong to -- one reader, one time key -- without ever claiming a frame is a
message. It is not the same file: nothing feeds a frame log to
``SessionManager``, whose loader treats an unknown ``_type`` as a message rather
than skipping it."""


class ConnectorRedactor:
    """Remove exact private provider values from diagnostics before clipping or persistence."""

    def __init__(self, env: dict[str, str] | None = None):
        values = {
            value
            for key, value in (env or {}).items()
            if value and (key == "RAVEN_CONNECTOR_API_KEY" or key.startswith("RAVEN_CONNECTOR_HEADER_"))
        }
        self._values = sorted(values, key=len, reverse=True)
        self._tails: dict[int, dict[str, str]] = {}

    def __bool__(self) -> bool:
        return bool(self._values)

    def text(self, text: str) -> str:
        for value in self._values:
            text = text.replace(value, "<redacted>")
        return text

    def payload(self, value: Any) -> Any:
        if not self._values:
            return value
        if isinstance(value, str):
            return self.text(value)
        if isinstance(value, dict):
            return {self.payload(key): self.payload(item) for key, item in value.items()}
        if isinstance(value, list):
            return [self.payload(item) for item in value]
        if isinstance(value, tuple):
            return tuple(self.payload(item) for item in value)
        if is_dataclass(value) and not isinstance(value, type):
            return replace(value, **{f.name: self.payload(getattr(value, f.name)) for f in fields(value)})
        return value

    def before_update(self, prompt: int, update: dict[str, Any]) -> dict[str, str]:
        """Finish a speaker's pending text before a steer or reply can start a new message."""
        tails = self._tails.get(prompt)
        if not tails:
            return {}
        kind = update.get("sessionUpdate")
        if kind in ("agent_message_chunk", "agent_thought_chunk"):
            if "user_message_chunk" in tails:
                return self.finish(prompt)
        elif kind == "user_message_chunk":
            previous = tails.get(kind)
            if previous is None or not self._continues(previous, update.get("content")):
                return self.finish(prompt)
        elif kind in ("tool_call", "plan") or (
            kind == "tool_call_update" and update.get("status") not in ("pending", "in_progress")
        ):
            return self.finish(prompt)
        return {}

    def _continues(self, previous: str, content: Any) -> bool:
        current = "".join(content_texts(content))
        for secret in self._values:
            start = previous.find(secret[0], max(0, len(previous) - len(secret) + 1))
            while start >= 0:
                candidate = previous[start:] + current[: len(secret)]
                if candidate.startswith(secret) or secret.startswith(candidate):
                    return True
                start = previous.find(secret[0], start + 1)
        return False

    def update(self, update: dict[str, Any], prompt: int | None) -> None:
        """Sanitize the display fields only. The router still needs the original protocol IDs."""
        kind = update.get("sessionUpdate")
        if prompt is not None and kind in ("agent_message_chunk", "agent_thought_chunk", "user_message_chunk"):
            tails = self._tails.setdefault(prompt, {})
            content = self._content(update.get("content"), kind, tails)
            if kind == "user_message_chunk" and kind in tails:
                # Echo detection compares the entire user frame with the original prompt.
                tails[kind] = "".join(content_texts(content)) + tails[kind]
                content = {"type": "text", "text": ""}
            update["content"] = content
        for field in ("content", "title", "entries", "rawInput", "rawOutput", "locations"):
            if field in update:
                update[field] = self.payload(update[field])

    def _content(self, content: Any, kind: str, tails: dict[str, str]) -> Any:
        if isinstance(content, list):
            return [self._content(item, kind, tails) for item in content]
        if isinstance(content, dict):
            key = "text" if isinstance(content.get("text"), str) else "content"
            if key in content:
                content[key] = self._content(content[key], kind, tails)
            return content
        if not isinstance(content, str):
            return content
        text = self.text(tails.pop(kind, "") + content)
        # A credential may straddle notifications. Hold only a possible prefix until the next delta.
        end = len(text)
        for secret in self._values:
            start = text.find(secret[0], max(0, len(text) - len(secret) + 1), end)
            while start >= 0:
                if secret.startswith(text[start:]):
                    end = start
                    break
                start = text.find(secret[0], start + 1, end)
        if end < len(text):
            tails[kind] = text[end:]
        return text[:end]

    def finish(self, request_id: int) -> dict[str, str]:
        """Return any safe trailing fragments before the prompt's response closes its collector."""
        return self._tails.pop(request_id, {})


def redact_acp_frame(frame: dict[str, Any]) -> dict[str, Any]:
    """Return a journal-safe copy of a session frame carrying MCP secrets."""
    if frame.get("method") not in ("session/new", "session/load", "session/resume"):
        return frame
    copied = deepcopy(frame)
    params = copied.get("params")
    servers = params.get("mcpServers") if isinstance(params, dict) else None
    if not isinstance(servers, list):
        return copied
    for server in servers:
        if not isinstance(server, dict):
            continue
        args = server.get("args")
        if isinstance(args, list):
            server["args"] = [
                endpoint_label(arg) + "/<redacted>"
                if isinstance(arg, str) and arg.startswith("tcp://127.0.0.1:")
                else arg
                for arg in args
            ]
        for field in ("env", "headers"):
            entries = server.get(field)
            if not isinstance(entries, list):
                continue
            for entry in entries:
                if isinstance(entry, dict) and "value" in entry:
                    entry["value"] = "<redacted>"
    return copied


def enabled() -> bool:
    """On unless ``RAVEN_ACP_JOURNAL`` says otherwise.

    Deliberately not tied to ``[tracing].enabled``: the frames answer what raven
    approved on a sub-agent's behalf, which is a safety record rather than a
    performance trace, and turning off tracing should not silently retire it.
    """
    env = os.environ.get("RAVEN_ACP_JOURNAL")
    return env.strip().lower() not in _OFF if env is not None else True


def _safe(value: str) -> str:
    keep = [c if c.isalnum() or c in "._-" else "-" for c in value.strip()]
    return ("".join(keep).strip("-") or "agent")[:60]


def journal_root() -> Path:
    """Where connection journals live: ``<tracing state>/logs/acp-frames``."""
    from raven.tracing import config

    return config.state_dir() / "logs" / _DIR_NAME


def prune(root: Path, keep_days: int = KEEP_DAYS) -> None:
    """Drop journal day-directories older than ``keep_days``. Best-effort."""
    cutoff = (datetime.now(timezone.utc) - timedelta(days=keep_days)).strftime("%Y-%m-%d")
    try:
        days = [d for d in root.iterdir() if d.is_dir()]
    except OSError:
        return
    for day in days:
        if day.name < cutoff:
            try:
                shutil.rmtree(day, ignore_errors=True)
            except OSError as exc:  # pragma: no cover - rmtree already swallows
                logger.debug("acp journal: could not prune {}: {}", day, exc)


def _stamp() -> str:
    return datetime.now().astimezone().isoformat()


class FrameJournal:
    """One connection's wire log. Append-only, newest last, never raises."""

    def __init__(self, path: Path, *, max_bytes: int = MAX_BYTES) -> None:
        self.path = path
        self._max_bytes = max_bytes
        self._marker = json.dumps({"_type": MARKER, _TRUNCATED: max_bytes}, ensure_ascii=False) + "\n"
        self._marker_bytes = len(self._marker.encode("utf-8"))
        self._offset = 0
        self._handle: TextIO | None = None
        self._closed = False
        self._full = False
        self._buffered_bytes = 0
        self._last_flush = time.monotonic()

    @property
    def offset(self) -> int:
        """Bytes written so far -- the cursor a call marks its range with."""
        if self._buffered_bytes > 0:
            self.flush()
        return self._offset

    def _open(self) -> TextIO | None:
        if self._handle is not None or self._closed:
            return self._handle
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            # 0600 before the first byte, not after: the frames carry the whole
            # prompt and every tool result, so the window where the file exists
            # world-readable must not exist at all.
            fd = os.open(self.path, os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600)
            # No newline translation: the offset a call stores is the file's own
            # byte position, and a reader seeks it. ``newline=None`` would write
            # CRLF on Windows while ``_offset`` counted LF, so every range came
            # up one byte per preceding line short.
            self._handle = os.fdopen(fd, "a", buffering=_FLUSH_BYTES, encoding="utf-8", newline="")
            self._last_flush = time.monotonic()
        except OSError as exc:
            logger.warning("acp journal: {} could not be opened ({}); frames go unrecorded", self.path, exc)
            self._closed = True
            return None
        return self._handle

    def note(
        self,
        direction: str,
        *,
        frame: dict[str, Any] | None = None,
        text: str | None = None,
        session: str | None = None,
    ) -> None:
        """Record one frame, one stderr line, or one unparseable line.

        Called from the connection's read loop and from whichever task is
        sending, so it is synchronous and short: one ``json.dumps`` and one
        buffered write. Inbound lines are batched until the byte threshold, an
        elapsed-interval check on a later write, or a flush point; outbound and
        ``err`` frames, ``CALL``/terminal frames, truncation, offset reads,
        explicit ``flush()``, and ``close()`` flush immediately. A quiet
        connection's last inbound lines stay buffered until the next write, an
        offset read, or ``close()``.
        """
        if self._closed or self._full:
            return
        # `timestamp`, local like the session log and `transcript.jsonl` beside
        # it, but with its offset: a backfill reads the journal later, possibly
        # in another zone, and a naive stamp read there lands its steps hours
        # outside their run. An ISO stamp with an offset parses with the same
        # call as a naive one, so a reader does not branch on the format.
        record: dict[str, Any] = {"_type": FRAME, "timestamp": _stamp(), "dir": direction}
        if session:
            record["session"] = session
        if frame is not None:
            record["frame"] = frame
        if text is not None:
            record["text"] = text
        self._write(record)

    def bind(self, identity: dict[str, Any]) -> None:
        """Name whose call the frames that follow belong to.

        ACP carries no room for raven's own identity: ``session/new`` takes a cwd
        and ``session/prompt`` a session id, and the session id is the agent's to
        mint. So the only thing tying a frame to a raven instance is what the
        dispatcher knew when it opened the session, and this is where it is
        written down. Without it a journal -- which is per connection, and
        therefore spans conversations and instances -- can only be read by
        joining its session ids against spans or every meta.json on the host,
        and for a stateless agent, which never registers an instance row, that
        join has no other side.
        """
        if self._closed or self._full:
            return
        if identity:
            self._write({"_type": CALL, "timestamp": _stamp(), **dict(identity)})

    def _write(self, record: dict[str, Any]) -> None:
        from raven.config.held_secrets import scrub_held_secrets

        try:
            line = json.dumps(record, ensure_ascii=False, default=str) + "\n"
        except (TypeError, ValueError) as exc:  # pragma: no cover - default=str covers the wire shapes
            logger.debug("acp journal: unserialisable record dropped ({})", exc)
            return
        if record.get("dir") == "out":
            line = scrub_held_secrets(line)
        size = len(line.encode("utf-8"))
        # The marker is budgeted before the frame is, so the file never exceeds
        # the ceiling it reports -- the same order the partial-reply notice uses,
        # and for the same reason: the one line saying the record stops here must
        # not be the part that does not fit.
        if self._offset + size > self._max_bytes - self._marker_bytes:
            self._full = True
            self._append(self._marker, self._marker_bytes, flush_now=True)
            logger.warning(
                "acp journal: {} reached {} bytes; later frames are not recorded", self.path, self._max_bytes
            )
            return
        frame = record.get("frame")
        flush_now = (
            record.get("_type") == CALL
            or record.get("dir") in ("out", "err")
            or (isinstance(frame, dict) and ("error" in frame or ("result" in frame and "id" in frame)))
        )
        self._append(line, size, flush_now=flush_now)

    def _append(self, line: str, size: int, *, flush_now: bool = False) -> None:
        handle = self._open()
        if handle is None:
            return
        try:
            handle.write(line)
            self._buffered_bytes += size
            now = time.monotonic()
            if flush_now or self._buffered_bytes >= _FLUSH_BYTES or (now - self._last_flush) >= _FLUSH_INTERVAL_S:
                handle.flush()
                self._buffered_bytes = 0
                self._last_flush = now
        except OSError as exc:
            logger.warning("acp journal: write to {} failed ({}); frames go unrecorded", self.path, exc)
            self._closed = True
            return
        self._offset += size

    def flush(self) -> None:
        """Flush any buffered lines to disk."""
        handle = self._handle
        if handle is None or self._closed or self._buffered_bytes == 0:
            return
        try:
            handle.flush()
            self._buffered_bytes = 0
            self._last_flush = time.monotonic()
        except OSError as exc:
            logger.warning("acp journal: flush to {} failed ({}); frames go unrecorded", self.path, exc)
            self._closed = True

    def close(self) -> None:
        """Close the file. Idempotent; the offset stays readable afterwards."""
        self.flush()
        self._closed = True
        handle, self._handle = self._handle, None
        if handle is not None:
            try:
                handle.close()
            except OSError:
                pass


def open_journal(agent: str, *, root: Path | None = None) -> FrameJournal | None:
    """A journal for one connection of ``agent``, or ``None`` when disabled.

    The file is named for the agent and the wall clock rather than the pid: a
    pid is recycled, and two connections of one agent in a single day are told
    apart by the time they were opened.
    """
    if not enabled():
        return None
    base = root if root is not None else journal_root()
    day = datetime.now(timezone.utc).strftime("%Y-%m-%d")
    prune(base)
    stamp = datetime.now(timezone.utc).strftime("%H%M%S") + f"{time.monotonic_ns() % 1000000:06d}"
    return FrameJournal(base / day / f"{_safe(agent)}-{stamp}.jsonl")


__all__ = [
    "CALL",
    "FRAME",
    "MARKER",
    "KEEP_DAYS",
    "MAX_BYTES",
    "FrameJournal",
    "enabled",
    "journal_root",
    "open_journal",
    "prune",
    "redact_acp_frame",
]
