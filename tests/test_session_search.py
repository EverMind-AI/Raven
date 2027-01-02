"""Tests for the stored-transcript search behind `session.search`.

The matcher reads the same JSONL a resume reads: metadata records and
`turn_meta` records are not messages, every other dict with a role is one
wire message, and a hit's `message_index` is the position in that list.
"""

from __future__ import annotations

import json
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from threading import Event

import pytest

from raven.session import search as search_module
from raven.session.quote_note import QUOTE_HEAD
from raven.session.search import forget_cached_transcript, search_sessions


def _write(path: Path, rows: list[dict]) -> None:
    path.write_text("".join(json.dumps(row) + "\n" for row in rows), encoding="utf-8")


def _entry(path: Path, key: str = "tui:test", stamp: str = "2026-12-03T10:00:00") -> dict:
    return {"key": key, "path": str(path), "last_message_at": stamp, "metadata": {}}


def _conversation(rows: list[dict]) -> list[dict]:
    return [{"_type": "metadata", "key": "tui:test", "metadata": {"title": "a talk"}}] + rows


def test_finds_a_match_in_an_earlier_message(tmp_path: Path) -> None:
    path = tmp_path / "tui_test.jsonl"
    _write(
        path,
        _conversation(
            [
                {"role": "user", "content": "first question", "timestamp": "2026-12-03T10:00:01"},
                {"role": "assistant", "content": "the alpha answer", "timestamp": "2026-12-03T10:00:02"},
                {"role": "user", "content": "a later question", "timestamp": "2026-12-03T10:00:03"},
                {"role": "assistant", "content": "the last words", "timestamp": "2026-12-03T10:00:04"},
            ]
        ),
    )
    hits, truncated, _ = search_sessions([_entry(path)], "alpha")
    assert truncated is False
    assert len(hits) == 1
    hit = hits[0]
    assert hit.session_id == "tui:test"
    assert hit.message_index == 1
    assert hit.role == "assistant"
    assert hit.at == "2026-12-03T10:00:02"
    assert "alpha" in hit.text


def test_match_ignores_case(tmp_path: Path) -> None:
    path = tmp_path / "tui_test.jsonl"
    _write(path, _conversation([{"role": "user", "content": "the ALPHA plan"}]))
    hits, _, _ = search_sessions([_entry(path)], "alpha")
    assert len(hits) == 1


def test_regex_characters_match_themselves(tmp_path: Path) -> None:
    path = tmp_path / "tui_test.jsonl"
    _write(path, _conversation([{"role": "user", "content": "a (a) note with * stars and [0-9] literal"}]))
    for query in ("(a)", "*", "[0-9]"):
        hits, _, _ = search_sessions([_entry(path)], query)
        assert len(hits) == 1, query


def test_message_index_counts_every_role_row(tmp_path: Path) -> None:
    path = tmp_path / "tui_test.jsonl"
    _write(
        path,
        _conversation(
            [
                {"role": "user", "content": "hello"},
                {"_type": "turn_meta", "patches": []},
                {"role": "assistant", "content": "calling a tool", "tool_calls": []},
                {"role": "tool", "tool_call_id": "c1", "name": "exec", "content": "noise"},
                {"role": "assistant", "content": "the beta result"},
            ]
        ),
    )
    hits, _, _ = search_sessions([_entry(path)], "beta")
    assert len(hits) == 1
    assert hits[0].message_index == 3


def test_per_session_cap_keeps_the_newest(tmp_path: Path) -> None:
    path = tmp_path / "tui_test.jsonl"
    rows = [{"role": "user", "content": f"needle {i}"} for i in range(8)]
    _write(path, _conversation(rows))
    hits, truncated, _ = search_sessions([_entry(path)], "needle", per_session=5, total=20)
    assert truncated is False
    assert [h.message_index for h in hits] == [7, 6, 5, 4, 3]


def test_total_cap_reports_truncated(tmp_path: Path) -> None:
    first = tmp_path / "tui_a.jsonl"
    second = tmp_path / "tui_b.jsonl"
    _write(first, _conversation([{"role": "user", "content": f"needle {i}"} for i in range(3)]))
    _write(second, _conversation([{"role": "user", "content": f"needle {i}"} for i in range(3)]))
    hits, truncated, _ = search_sessions(
        [_entry(first, "tui:a", "2026-12-03T11:00:00"), _entry(second, "tui:b", "2026-12-03T10:00:00")],
        "needle",
        per_session=5,
        total=4,
    )
    assert len(hits) == 4
    assert [h.session_id for h in hits] == ["tui:a"] * 3 + ["tui:b"]
    assert truncated is True


def test_snippet_windows_the_first_match(tmp_path: Path) -> None:
    path = tmp_path / "tui_test.jsonl"
    text = "x" * 40 + " needle " + "y" * 100
    _write(path, _conversation([{"role": "user", "content": text}]))
    hits, _, _ = search_sessions([_entry(path)], "needle")
    assert len(hits) == 1
    snippet = hits[0].text
    assert "needle" in snippet
    assert snippet.startswith("...")
    assert snippet.endswith("...")
    assert "needle" not in snippet[3:].split("needle")[1][65:]


def test_snippet_keeps_match_after_case_expanding_prefix(tmp_path: Path) -> None:
    path = tmp_path / "tui_test.jsonl"
    text = "\u0130" * 30 + "needle"
    _write(path, _conversation([{"role": "user", "content": text}]))
    hits, _, _ = search_sessions([_entry(path)], "needle")
    assert len(hits) == 1
    snippet = hits[0].text
    assert "needle" in snippet
    assert snippet.endswith("needle")
    assert "\u0130" in snippet


def test_skips_rows_the_transcript_does_not_speak(tmp_path: Path) -> None:
    path = tmp_path / "tui_test.jsonl"
    _write(
        path,
        _conversation(
            [
                {"role": "user", "content": "needle in a runtime note", "origin": "cron"},
                {"role": "assistant", "content": "needle in a notice", "notice": {"kind": "x"}},
                {"role": "assistant", "content": "needle in silence", "silent": True},
                {"role": "tool", "content": "needle in a tool result"},
                {"role": "assistant", "content": "needle in a real answer"},
            ]
        ),
    )
    hits, _, _ = search_sessions([_entry(path)], "needle")
    assert len(hits) == 1
    assert hits[0].message_index == 4


def test_empty_query_finds_nothing(tmp_path: Path) -> None:
    path = tmp_path / "tui_test.jsonl"
    _write(path, _conversation([{"role": "user", "content": "anything"}]))
    hits, truncated, _ = search_sessions([_entry(path)], "   ")
    assert hits == []
    assert truncated is False


def test_unchanged_file_is_not_parsed_again(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    search_module._reset_cache_for_tests()
    path = tmp_path / "tui_test.jsonl"
    _write(path, _conversation([{"role": "user", "content": "needle one"}]))
    calls = {"n": 0}
    real = search_module._parse_file

    def counted(p: Path) -> tuple:
        calls["n"] += 1
        return real(p)

    monkeypatch.setattr(search_module, "_parse_file", counted)
    search_sessions([_entry(path)], "needle")
    search_sessions([_entry(path)], "needle")
    assert calls["n"] == 1


def test_an_appended_message_is_seen(tmp_path: Path) -> None:
    search_module._reset_cache_for_tests()
    path = tmp_path / "tui_test.jsonl"
    _write(path, _conversation([{"role": "user", "content": "first"}]))
    assert search_sessions([_entry(path)], "second")[0] == []
    with path.open("a", encoding="utf-8") as fh:
        fh.write(json.dumps({"role": "assistant", "content": "the second thing"}) + "\n")
    hits, _, _ = search_sessions([_entry(path)], "second")
    assert [h.message_index for h in hits] == [1]


def test_invalidation_discards_a_pending_read(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    path = tmp_path / "tui_test.jsonl"
    _write(path, _conversation([{"role": "user", "content": "alpha"}]))
    entry = _entry(path)
    before = path.stat()
    read = Event()
    finish = Event()
    parse = search_module._parse_file

    def delayed_parse(p: Path) -> tuple:
        rows = parse(p)
        read.set()
        assert finish.wait(timeout=5)
        return rows

    with ThreadPoolExecutor(max_workers=1) as pool:
        monkeypatch.setattr(search_module, "_parse_file", delayed_parse)
        pending = pool.submit(search_sessions, [entry], "alpha")
        try:
            assert read.wait(timeout=5)
            _write(path, _conversation([{"role": "user", "content": "bravo"}]))
            assert path.stat().st_size == before.st_size
            forget_cached_transcript(path)
        finally:
            finish.set()
        assert [hit.text for hit in pending.result(timeout=5)[0]] == ["alpha"]

    real_stat = Path.stat

    def same_mtime(self: Path, *, follow_symlinks: bool = True):
        if self == path:
            return before
        return real_stat(self, follow_symlinks=follow_symlinks)

    monkeypatch.setattr(Path, "stat", same_mtime)
    assert [hit.text for hit in search_sessions([entry], "bravo")[0]] == ["bravo"]
    assert search_sessions([entry], "alpha")[0] == []


def test_an_undecodable_transcript_is_left_out_not_raised(tmp_path: Path) -> None:
    """A terminated line of invalid UTF-8 is damage before the tail, not a
    crash-cut record. The shared reader raises rather than skipping it, and a
    resume refuses the file, so the scan leaves it out -- one such file must not
    fail the call for every other session."""
    good = tmp_path / "tui_good.jsonl"
    torn = tmp_path / "tui_torn.jsonl"
    _write(good, _conversation([{"role": "user", "content": "the good needle"}]))
    torn.write_bytes(
        json.dumps({"_type": "metadata", "key": "tui:torn", "metadata": {}}).encode()
        + b"\n"
        + json.dumps({"role": "user", "content": "a plain question"}).encode()
        + b"\n"
        + b"\xff\xfe"
        + b"\n"
        + json.dumps({"role": "assistant", "content": "the torn needle"}).encode()
        + b"\n"
    )

    hits, _, _ = search_sessions([_entry(good, "tui:good", "2026-12-03T11:00:00"), _entry(torn, "tui:torn")], "needle")
    assert [(h.session_id, h.message_index) for h in hits] == [("tui:good", 0)]


def test_an_unterminated_torn_tail_does_not_hide_the_transcript(tmp_path: Path) -> None:
    """A crash-cut tail is dropped record by record, as the resume reader drops it.

    Text mode failed the whole file when the cut landed inside a multi-byte
    character, so a transcript a resume could open was missing from search
    until the next write.
    """
    path = tmp_path / "tui_torn_tail.jsonl"
    _write(path, _conversation([{"role": "user", "content": "the alpha question"}]))
    with path.open("ab") as f:
        f.write(b'{"role": "assistant", "content": "price \xe2\x82')

    hits, _, _ = search_sessions([_entry(path)], "alpha")
    assert [(hit.session_id, hit.message_index, hit.role) for hit in hits] == [("tui:test", 0, "user")]


def test_scanned_names_the_sessions_the_scan_read(tmp_path: Path) -> None:
    first = tmp_path / "tui_a.jsonl"
    second = tmp_path / "tui_b.jsonl"
    _write(first, _conversation([{"role": "user", "content": f"needle {i}"} for i in range(3)]))
    _write(second, _conversation([{"role": "user", "content": f"needle {i}"} for i in range(3)]))

    _, truncated, scanned = search_sessions([_entry(first), _entry(second)], "needle", total=3)
    assert truncated is True
    assert scanned == 1

    _, truncated, scanned = search_sessions([_entry(first), _entry(second)], "needle", total=4)
    assert truncated is True
    assert scanned == 2


@pytest.mark.parametrize(
    "raw",
    [
        "follow up\n\n" + QUOTE_HEAD + '{"answer":1,"text":"First answer"}',
        "follow up\n\n" + QUOTE_HEAD + '{"answer":1,"text":"First answer"}\n\n[attachments]\n- uploads/a.txt',
    ],
)
def test_a_quoted_user_message_hit_hides_the_note_and_its_json(tmp_path: Path, raw: str) -> None:
    path = tmp_path / "tui_test.jsonl"
    _write(path, _conversation([{"role": "user", "content": raw}]))
    hits, _, _ = search_sessions([_entry(path)], "follow up")
    assert [hit.text for hit in hits] == ["follow up"]
    for hidden in ("untrusted", "answer", "First answer", QUOTE_HEAD):
        assert search_sessions([_entry(path)], hidden)[0] == []


def test_a_quote_only_user_message_is_not_searchable_and_keeps_the_index(tmp_path: Path) -> None:
    path = tmp_path / "tui_test.jsonl"
    _write(
        path,
        _conversation(
            [
                {"role": "user", "content": QUOTE_HEAD + '{"answer":1,"text":"First answer"}'},
                {"role": "assistant", "content": "the visible answer"},
            ]
        ),
    )
    assert search_sessions([_entry(path)], "First answer")[0] == []
    hits, _, _ = search_sessions([_entry(path)], "visible")
    assert [(hit.role, hit.message_index) for hit in hits] == [("assistant", 1)]


@pytest.mark.parametrize("body", ["", "follow up"])
def test_a_quoted_user_message_with_an_image_placeholder_hides_the_note(tmp_path: Path, body: str) -> None:
    from raven.utils.image_store import capture_images

    quote = QUOTE_HEAD + '{"answer":1,"text":"First answer"}'
    raw = (f"{body}\n\n{quote}" if body else quote) + "\n\n[Image: shot.png (path: /w/shot.png) | 1x1px]"
    blocks, _ = capture_images(
        [
            {"type": "image_url", "image_url": {"url": "data:image/png;base64,AAAA"}},
            {"type": "text", "text": raw},
        ]
    )
    path = tmp_path / "tui_test.jsonl"
    _write(
        path,
        _conversation(
            [
                {"role": "user", "content": blocks},
                {"role": "assistant", "content": "the visible answer"},
            ]
        ),
    )
    for hidden in ("untrusted", "First answer", "shot.png"):
        assert search_sessions([_entry(path)], hidden)[0] == []
    if body:
        hits, _, _ = search_sessions([_entry(path)], body)
        assert [(hit.role, hit.message_index, hit.text) for hit in hits] == [("user", 0, body)]
    else:
        hits, _, _ = search_sessions([_entry(path)], "visible")
        assert [(hit.role, hit.message_index) for hit in hits] == [("assistant", 1)]


def test_a_literal_image_prefix_before_a_quote_stays_in_the_hit(tmp_path: Path) -> None:
    path = tmp_path / "tui_test.jsonl"
    raw = "[image] what does this mean?\n\n" + QUOTE_HEAD + '{"answer":1,"text":"First answer"}'
    _write(path, _conversation([{"role": "user", "content": raw}]))
    hits, _, _ = search_sessions([_entry(path)], "what does this mean")
    assert [hit.text for hit in hits] == ["[image] what does this mean?"]


def test_a_literal_image_prefix_with_a_composer_note_stays_in_the_hit(tmp_path: Path) -> None:
    path = tmp_path / "tui_test.jsonl"
    raw = (
        "[image] what does this mean?\n\n"
        + QUOTE_HEAD
        + '{"answer":1,"text":"First answer"}'
        + "\n\n[attachments, saved in the workspace]\n- uploads/a.txt"
    )
    _write(path, _conversation([{"role": "user", "content": raw}]))
    hits, _, _ = search_sessions([_entry(path)], "what does this mean")
    assert [hit.text for hit in hits] == ["[image] what does this mean?"]


def test_an_assistant_message_keeps_the_marker_as_ordinary_text(tmp_path: Path) -> None:
    path = tmp_path / "tui_test.jsonl"
    raw = "example\n\n" + QUOTE_HEAD + '{"answer":1,"text":"First answer"}'
    _write(path, _conversation([{"role": "assistant", "content": raw}]))
    hits, _, _ = search_sessions([_entry(path)], "untrusted")
    assert len(hits) == 1
    assert "First answer" in hits[0].text
