"""build_turn is the one recipe for a finished turn's message rows."""

from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any

import pytest

from raven.agent.subagent.instance_log import (
    append_turn,
    build_turn,
    instance_root,
    instance_title,
    message_rows,
    open_instance_log,
    transcript_path,
)
from raven.config.agent_names import GENERIC_AGENT


def test_turn_is_prompt_then_work_then_answer() -> None:
    turn = build_turn(
        prompt="read the readme",
        messages=[{"role": "assistant", "content": "looking"}],
        answer="there is no readme",
    )
    assert [row["role"] for row in turn] == ["user", "assistant", "assistant"]
    assert turn[0]["content"] == "read the readme"
    assert turn[-1]["content"] == "there is no readme"


def test_rows_built_by_turn_are_timestamped() -> None:
    turn = build_turn(prompt="hi", answer="hello")
    assert len(turn) == 2
    assert all(row["timestamp"] for row in turn)


def test_messages_rows_pass_through_with_or_without_timestamp() -> None:
    # Transcript producers attach a timestamp only when the underlying event
    # carries a wall clock. Rows arriving without one are legitimate.
    row_with_timestamp = {"role": "assistant", "content": "x", "timestamp": "2026-01-01T00:00:00"}
    row_without_timestamp = {"role": "assistant", "content": "y"}
    turn = build_turn(prompt="ask", messages=[row_with_timestamp, row_without_timestamp])
    assert turn[1] == row_with_timestamp
    assert turn[2] == row_without_timestamp


def test_non_dict_messages_are_dropped() -> None:
    turn = build_turn(prompt="hi", messages=["not a dict", {"role": "tool", "content": "x"}])  # type: ignore[list-item]
    assert [row["role"] for row in turn] == ["user", "tool"]


def test_error_is_recorded_as_a_failed_answer() -> None:
    turn = build_turn(prompt="hi", error="boom")
    assert turn[-1]["role"] == "assistant"
    assert turn[-1]["content"] == "[failed] boom"


def test_omitted_parts_add_no_rows() -> None:
    assert build_turn() == []
    assert [row["role"] for row in build_turn(messages=[{"role": "tool", "content": "x"}])] == ["tool"]


def test_append_turn_writes_exactly_what_build_turn_returns(tmp_path: Path) -> None:
    # The whole point of the extraction: the payload handed to everos and the
    # rows written to the log must be the same turn, or the memory would
    # describe a conversation no file on disk agrees with.
    kwargs = {
        "prompt": "read the readme",
        "messages": [{"role": "assistant", "content": "looking"}],
        "answer": "there is no readme",
    }
    append_turn(tmp_path, agent="Coder", handle="h1", session_key="s1", kind="spawn", **kwargs)
    written = [
        json.loads(line)
        for line in transcript_path(tmp_path, "Coder", "h1").read_text(encoding="utf-8").splitlines()
        if line.strip()
    ]
    rows = [row for row in written if row.get("_type") != "metadata"]
    expected = build_turn(**kwargs)
    assert [(r["role"], r["content"]) for r in rows] == [(e["role"], e["content"]) for e in expected]


def test_an_instance_is_named_before_it_has_said_anything(tmp_path: Path) -> None:
    # The title used to arrive with the first turn, and the first turn is
    # written when the dispatch *finishes*. Every surface that heads a panel by
    # what the instance was dispatched for therefore fell back to the handle --
    # an id -- for exactly as long as the run was still going.
    open_instance_log(tmp_path, agent="Coder", handle="h1", session_key="s1", kind="spawn", title="Draft a deck")

    assert instance_title(tmp_path, "Coder", "h1") == "Draft a deck"


def test_opening_an_instance_twice_writes_one_header(tmp_path: Path) -> None:
    # An instance is reached through several lanes and a later dispatch of the
    # same handle joins its conversation. It must not rename it, and must not
    # leave a second metadata row in the middle of the file.
    open_instance_log(tmp_path, agent="Coder", handle="h1", session_key="s1", kind="spawn", title="first")
    open_instance_log(tmp_path, agent="Coder", handle="h1", session_key="s1", kind="dag", title="second")
    append_turn(tmp_path, agent="Coder", handle="h1", session_key="s1", kind="dag", prompt="go", answer="done")

    written = [
        json.loads(line)
        for line in transcript_path(tmp_path, "Coder", "h1").read_text(encoding="utf-8").splitlines()
        if line.strip()
    ]

    assert [row.get("_type") for row in written].count("metadata") == 1
    assert instance_title(tmp_path, "Coder", "h1") == "first"


def test_an_unnamed_instance_still_opens(tmp_path: Path) -> None:
    # A direct chat has no line saying what the instance is for, and must not
    # invent one -- but the header it opens is still the file's first row.
    open_instance_log(tmp_path, agent="Coder", handle="h1", session_key="s1", kind="chat")

    assert transcript_path(tmp_path, "Coder", "h1").is_file()
    assert instance_title(tmp_path, "Coder", "h1") == ""


def test_an_instance_logged_under_a_former_name_keeps_its_file(tmp_path: Path) -> None:
    """The generic agent was renamed without moving the logs written before. A
    continued instance appends where its earlier turns are, rather than opening a
    second file under the new name that the viewer would show as a new instance."""
    legacy = instance_root(tmp_path, "Raven") / "h1.jsonl"
    legacy.parent.mkdir(parents=True)
    legacy.write_text(json.dumps({"_type": "metadata", "metadata": {"title": "Draft"}}) + "\n", encoding="utf-8")

    assert transcript_path(tmp_path, GENERIC_AGENT, "h1") == legacy

    append_turn(tmp_path, agent=GENERIC_AGENT, handle="h1", session_key="s1", kind="spawn", prompt="go", answer="ok")
    assert not instance_root(tmp_path, GENERIC_AGENT).exists()
    assert "ok" in legacy.read_text(encoding="utf-8")


@pytest.mark.parametrize("latest", ["raven", "Raven"])
def test_two_legacy_transcripts_choose_the_latest_write_for_every_alias(tmp_path: Path, latest: str) -> None:
    older = instance_root(tmp_path, "raven") / "h1.jsonl"
    newer = instance_root(tmp_path, "Raven") / "h1.jsonl"
    older.parent.mkdir(parents=True)
    newer.parent.mkdir(parents=True, exist_ok=True)
    if older.parent.samefile(newer.parent):
        pytest.skip("Two casing generations require a case-sensitive filesystem")
    for path, title in ((older, "Older"), (newer, "Newer")):
        path.write_text(json.dumps({"_type": "metadata", "metadata": {"title": title}}) + "\n", encoding="utf-8")
    chosen = older if latest == "raven" else newer
    other = newer if latest == "raven" else older
    for path in (older, newer):
        stamp = 2_000_000_000 if path == chosen else 1_000_000_000
        os.utime(path, ns=(stamp, stamp))

    for name in (GENERIC_AGENT, "Raven", "raven"):
        assert transcript_path(tmp_path, name, "h1") == chosen
        assert instance_title(tmp_path, name, "h1") == ("Older" if latest == "raven" else "Newer")
        append_turn(tmp_path, agent=name, handle="h1", session_key="s1", answer=name)
    assert len(chosen.read_text(encoding="utf-8").splitlines()) == 4
    assert len(other.read_text(encoding="utf-8").splitlines()) == 1


def test_a_new_instance_is_logged_under_the_current_name(tmp_path: Path) -> None:
    open_instance_log(tmp_path, agent="Raven", handle="old", session_key="s1", kind="spawn", title="Draft")

    assert transcript_path(tmp_path, GENERIC_AGENT, "fresh").parent == instance_root(tmp_path, GENERIC_AGENT)


def test_traversal_shaped_names_stay_inside_the_instances_root(tmp_path: Path) -> None:
    path = transcript_path(tmp_path, "../../etc", "../passwd")
    instances = (tmp_path / "subagents" / "instances").resolve()

    assert path.resolve().parent.parent == instances
    assert "/" not in path.name and "\\" not in path.name


def _tear_last_record(tmp_path: Path) -> None:
    """Leave the transcript as a crash does: a last record cut inside a multibyte character."""
    append_turn(tmp_path, agent="coder", handle="h1", session_key="s", title="résumé", prompt="café")
    path = transcript_path(tmp_path, "coder", "h1")
    torn = '{"role": "assistant", "content": "né'.encode()[:-1]
    with path.open("ab") as fh:
        fh.write(torn)


def test_a_record_torn_inside_a_character_is_skipped(tmp_path: Path) -> None:
    _tear_last_record(tmp_path)

    assert [row["content"] for row in message_rows(tmp_path, "coder", "h1")] == ["café"]
    assert instance_title(tmp_path, "coder", "h1") == "résumé"


def test_a_turn_after_a_torn_record_starts_on_its_own_line(tmp_path: Path) -> None:
    _tear_last_record(tmp_path)

    append_turn(tmp_path, agent="coder", handle="h1", session_key="s", prompt="again", answer="done")

    assert [row["content"] for row in message_rows(tmp_path, "coder", "h1")] == ["café", "again", "done"]
    assert instance_title(tmp_path, "coder", "h1") == "résumé"


def test_a_turn_is_appended_to_an_empty_transcript(tmp_path: Path) -> None:
    path = transcript_path(tmp_path, "coder", "h1")
    path.parent.mkdir(parents=True)
    path.touch()

    append_turn(tmp_path, agent="coder", handle="h1", session_key="s", title="fresh", prompt="hello")

    assert [row["content"] for row in message_rows(tmp_path, "coder", "h1")] == ["hello"]
    assert instance_title(tmp_path, "coder", "h1") == "fresh"


def test_a_failed_tail_probe_does_not_drop_the_turn(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from raven.session.manager import SessionManager, read_session_file

    _tear_last_record(tmp_path)
    path = transcript_path(tmp_path, "coder", "h1")
    real_open = Path.open

    def refuse_binary_read(self: Path, mode: str = "r", *args: Any, **kwargs: Any) -> Any:
        if self == path and mode == "rb":
            raise PermissionError(13, "denied")
        return real_open(self, mode, *args, **kwargs)

    with monkeypatch.context() as patch:
        patch.setattr(Path, "open", refuse_binary_read)
        append_turn(tmp_path, agent="coder", handle="h1", session_key="s", prompt="two")

    assert [row["content"] for row in message_rows(tmp_path, "coder", "h1")] == ["café", "two"]
    # When the tail cannot be inspected, write a repair marker so strict
    # session readers can still skip an unobserved torn UTF-8 line.
    assert b'"_type": "repair"' in path.read_bytes()
    session = read_session_file(path, "s")
    assert session is not None
    assert [row.get("content") for row in session.messages] == ["café", "two"]
    _, count, _, _, _ = SessionManager._scan_file(path)
    assert count == 2


def test_a_header_torn_inside_a_character_has_no_title(tmp_path: Path) -> None:
    path = transcript_path(tmp_path, "coder", "h1")
    path.parent.mkdir(parents=True)
    path.write_bytes('{"_type": "metadata", "metadata": {"title": "é'.encode()[:-1])

    assert instance_title(tmp_path, "coder", "h1") == ""
    assert message_rows(tmp_path, "coder", "h1") == []


def test_a_complete_record_missing_its_newline_is_closed_without_a_marker(tmp_path: Path) -> None:
    from raven.session.manager import read_session_file

    append_turn(tmp_path, agent="coder", handle="h1", session_key="s", title="demo", prompt="first", answer="one")
    path = transcript_path(tmp_path, "coder", "h1")
    path.write_bytes(path.read_bytes().rstrip(b"\n"))

    append_turn(tmp_path, agent="coder", handle="h1", session_key="s", prompt="second", answer="two")

    assert b'"_type": "repair"' not in path.read_bytes()
    session = read_session_file(path, "s")
    assert session is not None
    assert [row.get("content") for row in session.messages] == ["first", "one", "second", "two"]


def test_read_session_file_skips_repair_marker(tmp_path: Path) -> None:
    from raven.session.manager import read_session_file

    append_turn(tmp_path, agent="coder", handle="h1", session_key="s", title="demo", prompt="first")
    path = transcript_path(tmp_path, "coder", "h1")
    with path.open("ab") as fh:
        fh.write(b'{"role": "assistant", "content": "cut')

    append_turn(tmp_path, agent="coder", handle="h1", session_key="s", prompt="second", answer="done")

    session = read_session_file(path, "s")
    assert session is not None
    assert [row.get("role") for row in session.messages] == ["user", "user", "assistant"]
    assert [row.get("content") for row in session.messages] == ["first", "second", "done"]
    assert json.dumps({"_type": "repair"}).encode() in path.read_bytes().splitlines()


def test_read_session_file_survives_a_record_cut_inside_a_character(tmp_path: Path) -> None:
    from raven.session.manager import read_session_file

    append_turn(tmp_path, agent="coder", handle="h1", session_key="s", title="demo", prompt="first")
    path = transcript_path(tmp_path, "coder", "h1")
    with path.open("ab") as fh:
        fh.write('{"role": "assistant", "content": "café'.encode()[:-1])

    append_turn(tmp_path, agent="coder", handle="h1", session_key="s", prompt="second", answer="done")

    session = read_session_file(path, "s")
    assert session is not None
    assert [row.get("content") for row in session.messages] == ["first", "second", "done"]


def _cut_repair(tmp_path: Path, keep: int, *, json_tear: bool = False) -> Path:
    """Leave the writer's recovery output cut, the way a second crash does."""
    append_turn(tmp_path, agent="coder", handle="h1", session_key="s", title="demo", prompt="first")
    path = transcript_path(tmp_path, "coder", "h1")
    torn = b'{"role": "assistant", "content": "cut' if json_tear else b'{"role": "assistant", "content": "n\xc3'
    repair = b"\n" + json.dumps({"_type": "repair"}).encode() + b"\n"
    path.write_bytes(path.read_bytes() + torn + repair[:keep])
    return path


@pytest.mark.parametrize(
    ("keep", "json_tear"),
    [(1, False), (12, False), (1, True), (12, True)],
    ids=["separator", "partial-marker", "separator-json", "partial-marker-json"],
)
def test_an_interrupted_repair_is_finished_on_the_next_append(tmp_path: Path, keep: int, json_tear: bool) -> None:
    from raven.memory_engine.consolidate.behaviors_extractor import _load_session_messages
    from raven.session.manager import SessionManager, read_session_file
    from raven.session.search import _parse_file

    path = _cut_repair(tmp_path, keep, json_tear=json_tear)
    append_turn(tmp_path, agent="coder", handle="h1", session_key="s", prompt="second", answer="done")

    marker = json.dumps({"_type": "repair"}).encode()
    lines = path.read_bytes().splitlines()
    assert lines.count(marker) == 1
    assert not any(line != marker and marker.startswith(line) and line for line in lines)
    assert [row["content"] for row in message_rows(tmp_path, "coder", "h1")] == ["first", "second", "done"]
    session = read_session_file(path, "s")
    assert session is not None
    assert [row.get("content") for row in session.messages] == ["first", "second", "done"]
    assert _parse_file(path)
    assert SessionManager._scan_file(path)[1] > 0
    assert [row.get("content") for row in _load_session_messages(path) if row.get("content")] == [
        "first",
        "second",
        "done",
    ]


def test_a_torn_record_that_only_looks_like_a_marker_is_not_completed_in_place(tmp_path: Path) -> None:
    append_turn(tmp_path, agent="coder", handle="h1", session_key="s", title="demo", prompt="first")
    path = transcript_path(tmp_path, "coder", "h1")
    torn = b'{"_'
    path.write_bytes(path.read_bytes() + torn)

    append_turn(tmp_path, agent="coder", handle="h1", session_key="s", prompt="second")

    lines = path.read_bytes().splitlines()
    marker = json.dumps({"_type": "repair"}).encode()
    assert lines[lines.index(torn) + 1] == marker


def test_a_terminated_undecodable_line_before_the_tail_still_fails(tmp_path: Path) -> None:
    from raven.session.manager import SessionManager, read_session_file

    append_turn(tmp_path, agent="coder", handle="h1", session_key="s", title="demo", prompt="first", answer="one")
    path = transcript_path(tmp_path, "coder", "h1")
    torn = b'{"role": "assistant", "content": "n\xc3'
    path.write_bytes(path.read_bytes() + torn + b"\n" + b'{"role": "assistant", "content": "kept"}\n')

    append_turn(tmp_path, agent="coder", handle="h1", session_key="s", prompt="second", answer="done")

    assert read_session_file(path, "s") is None
    with pytest.raises(UnicodeDecodeError):
        SessionManager._scan_file(path)


def test_a_whitespace_only_tail_is_closed_without_a_marker(tmp_path: Path) -> None:
    from raven.session.manager import read_session_file

    append_turn(tmp_path, agent="coder", handle="h1", session_key="s", title="demo", prompt="first", answer="one")
    path = transcript_path(tmp_path, "coder", "h1")
    path.write_bytes(path.read_bytes() + b" \t")

    append_turn(tmp_path, agent="coder", handle="h1", session_key="s", prompt="second", answer="two")

    assert b'"_type": "repair"' not in path.read_bytes()
    session = read_session_file(path, "s")
    assert session is not None
    assert [row.get("content") for row in session.messages] == ["first", "one", "second", "two"]


def test_a_newline_terminated_whitespace_tail_adds_no_blank_line(tmp_path: Path) -> None:
    append_turn(tmp_path, agent="coder", handle="h1", session_key="s", title="demo", prompt="first", answer="one")
    path = transcript_path(tmp_path, "coder", "h1")
    path.write_bytes(path.read_bytes() + b" \t\n")

    append_turn(tmp_path, agent="coder", handle="h1", session_key="s", prompt="second", answer="two")

    lines = path.read_bytes().splitlines()
    assert lines[lines.index(b" \t") + 1].startswith(b'{"role":')
    assert b'"_type": "repair"' not in path.read_bytes()
    assert [row["content"] for row in message_rows(tmp_path, "coder", "h1")] == ["first", "one", "second", "two"]


def test_a_newline_terminated_partial_marker_after_a_torn_line_is_rewritten_as_a_whole_marker(tmp_path: Path) -> None:
    from raven.memory_engine.consolidate.behaviors_extractor import _load_session_messages
    from raven.session.manager import SessionManager, read_session_file
    from raven.session.search import _parse_file

    append_turn(tmp_path, agent="coder", handle="h1", session_key="s", title="demo", prompt="first")
    path = transcript_path(tmp_path, "coder", "h1")
    torn = b'{"role": "assistant", "content": "n\xc3'
    partial = b'{"_type": "rep'
    path.write_bytes(path.read_bytes() + torn + b"\n" + partial + b"\n")

    append_turn(tmp_path, agent="coder", handle="h1", session_key="s", prompt="second", answer="done")

    lines = path.read_bytes().splitlines()
    marker = json.dumps({"_type": "repair"}).encode()
    assert lines.count(marker) == 1
    assert partial not in lines
    assert lines[lines.index(torn) + 1] == marker
    assert [row["content"] for row in message_rows(tmp_path, "coder", "h1")] == ["first", "second", "done"]
    session = read_session_file(path, "s")
    assert session is not None
    assert [row.get("content") for row in session.messages] == ["first", "second", "done"]
    assert _parse_file(path)
    assert SessionManager._scan_file(path)[1] == 3
    assert [row.get("content") for row in _load_session_messages(path) if row.get("content")] == [
        "first",
        "second",
        "done",
    ]


def test_a_crlf_terminated_partial_marker_after_a_torn_line_is_rewritten_as_a_whole_marker(
    tmp_path: Path,
) -> None:
    from raven.memory_engine.consolidate.behaviors_extractor import _load_session_messages
    from raven.session.manager import SessionManager, read_session_file
    from raven.session.search import _parse_file

    append_turn(tmp_path, agent="coder", handle="h1", session_key="s", title="demo", prompt="first")
    path = transcript_path(tmp_path, "coder", "h1")
    torn = b'{"role": "assistant", "content": "n\xc3'
    partial = b'{"_type": "rep'
    path.write_bytes(path.read_bytes() + torn + b"\r\n" + partial + b"\r\n")

    append_turn(tmp_path, agent="coder", handle="h1", session_key="s", prompt="second", answer="done")

    lines = path.read_bytes().splitlines()
    marker = json.dumps({"_type": "repair"}).encode()
    assert lines.count(marker) == 1
    assert partial not in lines
    assert lines[lines.index(torn) + 1] == marker
    assert [row["content"] for row in message_rows(tmp_path, "coder", "h1")] == ["first", "second", "done"]
    session = read_session_file(path, "s")
    assert session is not None
    assert [row.get("content") for row in session.messages] == ["first", "second", "done"]
    assert _parse_file(path)
    assert SessionManager._scan_file(path)[1] == 3
    assert [row.get("content") for row in _load_session_messages(path) if row.get("content")] == [
        "first",
        "second",
        "done",
    ]
