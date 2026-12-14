"""Tolerant record-level reading for the session transcript.

The session manager, the search scan, and the behavior extractor read the same
append-only JSONL transcript, so which crash damage they accept must be one
decision: an unterminated tail is dropped when it does not parse. A terminated
line that no longer decodes stays an error rather than a silent gap, unless
the next non-empty line is the repair marker record (``{"_type": "repair"}``).
That torn line is then skipped. Any other follower, or none, re-raises
``UnicodeDecodeError``.
"""

from __future__ import annotations

import json
from collections.abc import Iterator
from pathlib import Path
from typing import Any

from loguru import logger


def parse_transcript_record(line: bytes, *, first: bool) -> Any:
    """Parse one transcript record, taking a byte order mark only from the first.

    A Windows editor that saves UTF-8 with a BOM puts it in front of the
    metadata line; every later record is plain UTF-8, so a BOM in its middle
    is content rather than framing.
    """
    return json.loads(line.decode("utf-8-sig" if first else "utf-8").strip())


def transcript_records(path: Path, lines: Iterator[bytes]) -> Iterator[Any]:
    """Yield a transcript's records, dropping only the damage a crash can leave.

    Iteration stops at a line without its terminating newline: that is the
    tail of an append that never finished. Such a tail is dropped when it does
    not parse, but a complete last record written without its newline is still
    a record and is yielded. Damage before the tail is not expected. Invalid
    UTF-8 on a terminated line raises ``UnicodeDecodeError``, unless the next
    non-empty line parses as the repair marker record: then the torn line is
    skipped. Any other follower, or none, re-raises that error. A terminated
    line that does not parse as JSON is skipped (with a debug log unless it
    is blank).
    """
    pending_decode_error: UnicodeDecodeError | None = None
    for index, line in enumerate(lines):
        terminated = line.endswith(b"\n")
        if pending_decode_error is not None:
            stripped = line.strip()
            if stripped:
                try:
                    follower = parse_transcript_record(line, first=index == 0)
                except (UnicodeDecodeError, json.JSONDecodeError):
                    follower = None
                if not isinstance(follower, dict) or follower.get("_type") != "repair":
                    raise pending_decode_error
                logger.debug("Skipping repaired torn line in transcript {}", path)
                pending_decode_error = None
        try:
            data = parse_transcript_record(line, first=index == 0)
        except UnicodeDecodeError as exc:
            if terminated:
                pending_decode_error = exc
        except json.JSONDecodeError:
            if terminated and line.strip():
                logger.debug("Skipping unparseable line in transcript {}", path)
        else:
            yield data
        if not terminated:
            break
    if pending_decode_error is not None:
        raise pending_decode_error
