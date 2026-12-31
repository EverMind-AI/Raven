"""The quote note's marker and bounds are one contract across the two runtimes.

The WebUI writes a quoted answer note and reads it back, while the session
layer strips an accepted note from user previews, titles and search excerpts.
Each side spells the marker and the selection and excerpt bounds as a literal,
so an edit on one side would silently leave the other reading ordinary text.
This test reads both sources and holds the values equal without running either
runtime.
"""

from __future__ import annotations

import re
from pathlib import Path

from raven.session import quote_note

REPO = Path(__file__).resolve().parents[1]
QUOTE_TS = REPO / "ui-web" / "src" / "lib" / "quote.ts"


def _source() -> str:
    body = QUOTE_TS.read_text(encoding="utf-8")
    assert body, "the WebUI quote module moved or is empty"
    return body


def _literal(name: str) -> str:
    match = re.search(rf"^const {name} = '([^']*)'$", _source(), re.MULTILINE)
    assert match, f"{name} is no longer a string literal in quote.ts"
    return match.group(1)


def _number(name: str) -> int:
    match = re.search(rf"^export const {name} = (\d+)$", _source(), re.MULTILINE)
    assert match, f"{name} is no longer an exported number in quote.ts"
    return int(match.group(1))


def test_the_quote_marker_matches_between_the_webui_and_the_session_layer() -> None:
    assert _literal("HEAD") == quote_note.QUOTE_HEAD


def test_the_quote_bounds_match_between_the_webui_and_the_session_layer() -> None:
    assert _number("SELECTION_LIMIT") == quote_note.QUOTE_SELECTION_LIMIT
    assert _number("EXCERPT_LIMIT") == quote_note.QUOTE_EXCERPT_LIMIT
