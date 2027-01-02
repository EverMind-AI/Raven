"""Full-text search over the stored conversation transcripts.

The rail's search used to match a session's title and its last-message preview
only, because that is all `session.list` hands a page. This module reads the
transcripts themselves, so a term can be found in any stored user or assistant
message.

The scan is what a resume reads: metadata and `turn_meta` records are not
messages, every other dict carrying a role is one wire message, and a hit's
``message_index`` is that message's position in the list `session.resume`
returns. A file's parsed rows are cached under ``(st_mtime_ns, st_size)`` so a
picker polling `session.search` does not re-read an unchanged transcript.
An append changes the size. The session manager explicitly drops entries for
transcripts it rewrites or deletes, since a replacement can keep both fields.
"""

from __future__ import annotations

import bisect
import threading
from collections import OrderedDict
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path

from raven.session.quote_note import user_body
from raven.session.transcript import transcript_records

_MAX_CACHE_FILES = 256
_SNIPPET_BEFORE = 24
_SNIPPET_AFTER = 64
_CUT = "..."


@dataclass(frozen=True)
class Hit:
    session_id: str
    message_index: int
    role: str
    at: str | None
    text: str


# One searchable row: wire message index, role, timestamp, flattened text.
Entry = tuple[int, str, str | None, str]


def _flatten(content: object, *, user: bool = False) -> str:
    blocks = isinstance(content, list)
    if blocks:
        content = " ".join(
            str(block.get("text", ""))
            for block in content
            if isinstance(block, dict) and block.get("type") in (None, "text")
        )
    if user and isinstance(content, str):
        content = user_body(content, flattened=blocks)
    return " ".join(str(content or "").split())


def _stamp(value: object) -> str | None:
    if isinstance(value, str) and value:
        return value
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        return str(value)
    return None


def _searchable(role: str, row: dict) -> bool:
    if role == "user":
        return row.get("origin") is None and row.get("delegated") is None
    if role == "assistant":
        return row.get("turn_ended") is None and row.get("notice") is None and row.get("silent") is not True
    return False


def _parse_file(path: Path) -> tuple[Entry, ...]:
    rows: list[Entry] = []
    index = 0
    try:
        # The shared reader drops an unterminated crash tail, so a transcript a
        # resume can open stays searchable. A terminated undecodable line is
        # skipped only when the next non-empty line starts with
        # {"_type": "repair"}; otherwise it still fails the file, as it does
        # for the listing.
        with path.open("rb") as fh:
            for row in transcript_records(path, fh):
                if not isinstance(row, dict) or row.get("_type"):
                    continue
                role = row.get("role")
                if not isinstance(role, str):
                    continue
                current = index
                index += 1
                if not _searchable(role, row):
                    continue
                text = _flatten(row.get("content"), user=role == "user")
                if text:
                    rows.append((current, role, _stamp(row.get("timestamp")), text))
    except (OSError, UnicodeDecodeError):
        return ()
    return tuple(rows)


# A pending read has no rows until it publishes its result.
_cache: OrderedDict[Path, tuple[int, int, tuple[Entry, ...] | None]] = OrderedDict()
_lock = threading.Lock()


def _entries_for(path: Path) -> tuple[Entry, ...]:
    try:
        stat = path.stat()
    except OSError:
        return ()
    stamp = (stat.st_mtime_ns, stat.st_size)
    with _lock:
        cached = _cache.get(path)
        if cached is None or cached[:2] != stamp:
            cached = (*stamp, None)
            _cache[path] = cached
        _cache.move_to_end(path)
        while len(_cache) > _MAX_CACHE_FILES:
            _cache.popitem(last=False)
        if cached[2] is not None:
            return cached[2]

    rows = _parse_file(path)
    with _lock:
        # A rewrite, eviction, or newer read may have replaced this entry
        # while the file was being parsed.
        if _cache.get(path) is cached:
            _cache[path] = (*stamp, rows)
    return rows


def forget_cached_transcript(path: Path) -> None:
    """Drop cached rows and pending reads for a replaced transcript."""
    with _lock:
        _cache.pop(path, None)


def _snippet(text: str, needle: str) -> str:
    lowered = text.lower()
    at = lowered.find(needle)
    if at < 0:
        return text[: _SNIPPET_BEFORE + _SNIPPET_AFTER]
    bounds = [0]
    for char in text:
        bounds.append(bounds[-1] + len(char.lower()))
    start_at = bisect.bisect_right(bounds, at) - 1
    end_at = bisect.bisect_left(bounds, at + len(needle))
    start = max(0, start_at - _SNIPPET_BEFORE)
    end = min(len(text), end_at + _SNIPPET_AFTER)
    return (_CUT if start > 0 else "") + text[start:end] + (_CUT if end < len(text) else "")


def search_sessions(
    entries: Sequence[Mapping[str, object]],
    query: str,
    *,
    per_session: int = 5,
    total: int = 20,
) -> tuple[list[Hit], bool, int]:
    """Matches of ``query`` in the transcripts named by ``entries``.

    ``entries`` are `SessionManager.list_sessions` rows (or the equivalent for
    an Imported Session), already in the order the caller wants them searched
    (the newest conversation first). A hit's ``text`` is a snippet around the
    first match in that message. At most ``per_session`` hits come from one
    conversation and ``total`` from the call; ``truncated`` says the total cap
    ended the scan (there may or may not be more matches), and ``scanned`` is
    how many sessions were read before it stopped.
    """
    needle = query.strip().lower()
    hits: list[Hit] = []
    if not needle or per_session < 1 or total < 1:
        return hits, False, 0
    scanned = 0
    for entry in entries:
        session_id = entry.get("key")
        raw_path = entry.get("path")
        if not isinstance(session_id, str) or not isinstance(raw_path, str):
            continue
        scanned += 1
        found = 0
        for index, role, at, text in reversed(_entries_for(Path(raw_path))):
            if needle not in text.lower():
                continue
            hits.append(Hit(session_id, index, role, at, _snippet(text, needle)))
            found += 1
            if len(hits) >= total:
                return hits, True, scanned
            if found >= per_session:
                break
    return hits, False, scanned


def _reset_cache_for_tests() -> None:
    with _lock:
        _cache.clear()


__all__ = ["Entry", "Hit", "forget_cached_transcript", "search_sessions"]
