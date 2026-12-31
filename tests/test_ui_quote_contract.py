"""The quote note's marker, bounds and tail grammar are one contract across the two runtimes.

The WebUI writes a quoted answer note and reads it back, while the session
layer strips an accepted note from user previews, titles and search excerpts.
Each side spells the marker, the selection and excerpt bounds and the tail
grammar as literals, so an edit on one side would silently leave the other
reading ordinary text. This test holds the literals equal and runs the shared
fixture cases through the server reader; the WebUI test runs the same fixture
through `previewBody`.
"""

from __future__ import annotations

import json
import re
from pathlib import Path

import pytest

from raven.session import quote_note

REPO = Path(__file__).resolve().parents[1]
QUOTE_TS = REPO / "ui-web" / "src" / "lib" / "quote.ts"
TAIL_FIXTURE = REPO / "tests" / "fixtures" / "quote_tail_cases.json"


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


def _regex(name: str) -> str:
    match = re.search(rf"^const {name} = /(.+)/$", _source(), re.MULTILINE)
    assert match, f"{name} is no longer a regex literal in quote.ts"
    return match.group(1)


def _tail_cases() -> list[dict[str, object]]:
    return json.loads(TAIL_FIXTURE.read_text(encoding="utf-8"))["cases"]


def test_the_quote_marker_matches_between_the_webui_and_the_session_layer() -> None:
    assert _literal("HEAD") == quote_note.QUOTE_HEAD


def test_the_quote_bounds_match_between_the_webui_and_the_session_layer() -> None:
    assert _number("SELECTION_LIMIT") == quote_note.QUOTE_SELECTION_LIMIT
    assert _number("EXCERPT_LIMIT") == quote_note.QUOTE_EXCERPT_LIMIT


def test_the_quote_tail_grammar_matches_between_the_webui_and_the_session_layer() -> None:
    assert _regex("RUNTIME_NOTE") == quote_note._RUNTIME_NOTE.pattern
    assert _regex("IMAGE_PART") == quote_note._LEADING_IMAGE_PLACEHOLDERS.pattern


@pytest.mark.parametrize("case", _tail_cases(), ids=lambda case: str(case["name"]))
def test_the_quote_tail_contract_cases_match_the_server_reader(case: dict[str, object]) -> None:
    body = str(case.get("body", "follow up"))
    note = quote_note.QUOTE_HEAD + '{"answer":1,"text":"x"}' + str(case["after"])
    raw = f"{body}\n\n{note}" if body else note
    if case.get("placeholder"):
        raw = "[image] " + raw
    accepted = case["accepted"]
    assert quote_note.user_body(raw) == (body if accepted else raw)
