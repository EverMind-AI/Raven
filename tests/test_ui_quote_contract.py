"""The quote note's marker, bounds and tail grammar are one contract across the two runtimes.

The WebUI writes a quoted answer note and reads it back, while the session
layer strips an accepted note from user previews, titles and search excerpts.
The tail grammar regexes live in `attachments.ts` and `quote.ts` reuses them;
this test holds the three copies equal and runs the shared fixture cases
through the server reader. The WebUI test runs the same fixture through
`previewBody`.
"""

from __future__ import annotations

import json
import re
from pathlib import Path

import pytest

from raven.session import quote_note

REPO = Path(__file__).resolve().parents[1]
QUOTE_TS = REPO / "ui-web" / "src" / "lib" / "quote.ts"
ATTACHMENTS_TS = REPO / "ui-web" / "src" / "lib" / "attachments.ts"
TAIL_FIXTURE = REPO / "tests" / "fixtures" / "quote_tail_cases.json"


def _source() -> str:
    body = QUOTE_TS.read_text(encoding="utf-8")
    assert body, "the WebUI quote module moved or is empty"
    return body


def _attachments_source() -> str:
    body = ATTACHMENTS_TS.read_text(encoding="utf-8")
    assert body, "the WebUI attachments module moved or is empty"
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
    match = re.search(rf"^export const {name} = /(.+)/$", _attachments_source(), re.MULTILINE)
    assert match, f"{name} is no longer an exported regex literal in attachments.ts"
    return match.group(1)


def _tail_cases() -> list[dict[str, object]]:
    return json.loads(TAIL_FIXTURE.read_text(encoding="utf-8"))["cases"]


def test_the_quote_marker_matches_between_the_webui_and_the_session_layer() -> None:
    assert _literal("HEAD") == quote_note.QUOTE_HEAD


def test_the_quote_bounds_match_between_the_webui_and_the_session_layer() -> None:
    assert _number("SELECTION_LIMIT") == quote_note.QUOTE_SELECTION_LIMIT
    assert _number("EXCERPT_LIMIT") == quote_note.QUOTE_EXCERPT_LIMIT


def test_the_quote_tail_grammar_matches_between_the_webui_and_the_session_layer() -> None:
    assert _regex("FILE_NOTE") == quote_note._RUNTIME_NOTE.pattern
    assert _regex("IMAGE_PART") == quote_note._LEADING_IMAGE_PLACEHOLDERS.pattern


def test_the_webui_quote_module_reuses_the_attachment_grammar() -> None:
    match = re.search(r"import\s*\{([^}]*)\}\s*from\s*'\./attachments'", _source())
    assert match, "quote.ts no longer imports from attachments.ts"
    imported = {part.strip() for part in match.group(1).split(",")}
    assert {"FILE_NOTE", "IMAGE_PART", "hasInlinedImage"} <= imported
    for name in ("FILE_NOTE", "IMAGE_PART"):
        assert re.search(rf"^const {name}\b", _source(), re.MULTILINE) is None


def test_user_body_keeps_a_literal_image_prefix_unless_flattened() -> None:
    note = quote_note.QUOTE_HEAD + '{"answer":1,"text":"x"}'
    raw = f"[image] what does this mean?\n\n{note}"
    assert quote_note.user_body(raw) == "[image] what does this mean?"
    assert quote_note.user_body(raw, flattened=True) == "what does this mean?"


def test_user_body_keeps_a_literal_image_prefix_with_a_composer_note() -> None:
    note = quote_note.QUOTE_HEAD + '{"answer":1,"text":"x"}'
    raw = f"[image] what does this mean?\n\n{note}\n\n[attachments, saved in the workspace]\n- uploads/a.txt"
    assert quote_note.user_body(raw) == "[image] what does this mean?"


def test_user_body_strips_a_flattened_inline_image_placeholder() -> None:
    note = quote_note.QUOTE_HEAD + '{"answer":1,"text":"x"}'
    raw = (
        f"[image] what does this mean?\n\n{note}"
        "\n\n[attachments, saved in the workspace]\n- uploads/a.png"
        "\n\n[Image: a.png (path: /w/uploads/a.png) | 1x1px]"
    )
    assert quote_note.user_body(raw, flattened=True) == "what does this mean?"


@pytest.mark.parametrize("case", _tail_cases(), ids=lambda case: str(case["name"]))
def test_the_quote_tail_contract_cases_match_the_server_reader(case: dict[str, object]) -> None:
    body = str(case.get("body", "follow up"))
    note = quote_note.QUOTE_HEAD + '{"answer":1,"text":"x"}' + str(case["after"])
    raw = f"{body}\n\n{note}" if body else note
    flattened = bool(case.get("placeholder"))
    prefix = str(case.get("prefix", "[image] " if flattened else ""))
    raw = prefix + raw
    accepted = case["accepted"]
    expected = (body if flattened else prefix + body) if accepted else raw
    assert quote_note.user_body(raw, flattened=flattened) == expected
