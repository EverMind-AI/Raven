"""The Task Board page's reader: every host conversation's Task Groups as cards, with their category."""

from __future__ import annotations

import dataclasses
import json
import sqlite3
from pathlib import Path

import pytest

from raven.agent.subagent.history import dag_root
from raven.agent.task_board import overview
from raven.agent.task_board.board import Board, ProgressStep, TaskGroup, TaskLink, board_to_dict
from raven.agent.task_board.lineage import board_lineage
from raven.agent.task_board.overview import Card, answer, category_of, scan
from raven.agent.task_board.store import (
    BOARD_DB_FILENAME,
    LEGACY_BOARD_FILENAME,
    load_board,
    save_board,
)


def _group(gid: str, status: str, *links: list[str], updated: int = 10, title: str = "") -> TaskGroup:
    steps = [
        ProgressStep(
            f"s_{gid}_{i}", f"T{i}", None, f"step {i}", f"detail {i}", [TaskLink(*h.split(":", 1), h) for h in hs]
        )
        for i, hs in enumerate(links or ([],))
    ]
    return TaskGroup(gid, title or f"Matter {gid}", f"Where {gid} stands", status, 1, updated, steps)


def _session(
    root: Path,
    name: str,
    *groups: TaskGroup,
    key: str | None = None,
    meta: dict | None = None,
    first_user: str = "hello",
) -> Path:
    group_dir = root / "web"
    group_dir.mkdir(parents=True, exist_ok=True)
    record = {"_type": "metadata", "key": key or f"web:{name}", "metadata": {"title": f"Chat {name}", **(meta or {})}}
    lines = [json.dumps(record), json.dumps({"role": "user", "content": first_user, "timestamp": "T0"})]
    (group_dir / f"{name}.jsonl").write_text("\n".join(lines) + "\n", encoding="utf-8")
    session_dir = group_dir / name
    if groups:
        save_board(session_dir, Board(list(groups), []))
    return session_dir


def _write_legacy(path, board):
    (path / LEGACY_BOARD_FILENAME).write_text(
        json.dumps(board_to_dict(board, revisions=True), ensure_ascii=False, indent=1), encoding="utf-8"
    )


def _row(status: str, *, started: int | None = None, nodes: int = 1) -> dict:
    """A run as ``tasks.list`` answers it, reduced to what the reader reads."""
    return {"status": status, "started_at": started, "nodes": [{} for _ in range(nodes)]}


def _cards(root: Path, rows: dict | None = None, *, include_completed: bool = False) -> list[dict]:
    rows = rows or {}
    return answer(scan(root), lambda s: rows.get(s.key, {}), include_completed=include_completed)["cards"]


def _whole_board_cards(session_dir: Path, key: str, title: str, rows: dict) -> list[dict]:
    """The cards worked out from the whole board, the way the page drew them before it read headers."""
    board = load_board(session_dir)
    lineage = board_lineage(session_dir, board)
    cards = []
    for group in board.groups:
        links = {(task.kind, task.id) for step in group.steps for task in step.tasks}
        sub_agents, running, starts = 0, False, []
        for kind, ident in links:
            descended = [run for run, placed in lineage.items() if placed == ident] if kind == "dag" else []
            found = [rows[(kind, run)] for run in [ident, *descended] if (kind, run) in rows]
            sub_agents += sum(len(row.get("nodes") or ()) if kind == "dag" else 1 for row in found) or 1
            for row in found:
                if row.get("status") == "running":
                    running = True
                    if isinstance(row.get("started_at"), int):
                        starts.append(row["started_at"])
        cards.append(
            {
                "session_key": key,
                "session_title": title,
                "group_id": group.id,
                "title": group.title,
                "summary": group.summary,
                "status": group.status,
                "created_at": group.created_at,
                "updated_at": group.updated_at,
                "category": category_of(group.status, running),
                "running_since_ms": min(starts) if starts else None,
                "events": len(group.steps),
                "sub_agents": sub_agents,
            }
        )
    return cards


def test_category_follows_the_rule_order():
    assert category_of("completed", True) == "completed"
    assert category_of("needs_you", True) == "needs_you"
    assert category_of("needs_you", False) == "needs_you"
    assert category_of("idle", True) == "running"
    assert category_of("running", True) == "running"
    assert category_of("idle", False) == "idle"
    assert category_of("running", False) == "idle"


def test_a_running_spawn_makes_its_card_running_since_its_start(tmp_path):
    _session(tmp_path, "a", _group("g1", "idle", ["spawn:n1"]))

    (card,) = _cards(tmp_path, {"web:a": {("spawn", "n1"): _row("running", started=1000)}})

    assert (card["category"], card["running_since_ms"]) == ("running", 1000)


def test_a_card_that_waits_on_the_user_still_dates_a_run_that_runs(tmp_path):
    _session(tmp_path, "a", _group("g1", "needs_you", ["spawn:n1"]))

    (card,) = _cards(tmp_path, {"web:a": {("spawn", "n1"): _row("running", started=1000)}})

    assert (card["category"], card["running_since_ms"]) == ("needs_you", 1000)


def test_a_run_the_sidebar_reads_interrupted_is_not_running(tmp_path):
    _session(tmp_path, "a", _group("g1", "idle", ["spawn:n1"]))

    (card,) = _cards(tmp_path, {"web:a": {("spawn", "n1"): _row("interrupted", started=1000)}})

    assert (card["category"], card["running_since_ms"]) == ("idle", None)


def test_a_running_run_with_no_clock_still_runs(tmp_path):
    _session(tmp_path, "a", _group("g1", "idle", ["dag:R1"]))

    (card,) = _cards(tmp_path, {"web:a": {("dag", "R1"): _row("running")}})

    assert (card["category"], card["running_since_ms"]) == ("running", None)


def test_a_dag_run_runs_while_it_or_a_run_that_continued_it_runs(tmp_path):
    session_dir = _session(tmp_path, "a", _group("g1", "idle", ["dag:R1"]))
    graph = dag_root(session_dir) / "R1" / "graph.json"
    graph.parent.mkdir(parents=True)
    graph.write_text(json.dumps({"replan": {"run_id": "R2"}}), encoding="utf-8")
    rows = {("dag", "R1"): _row("cancelled", started=500, nodes=2), ("dag", "R2"): _row("running", started=2000)}

    (card,) = _cards(tmp_path, {"web:a": rows})

    assert (card["category"], card["running_since_ms"], card["sub_agents"]) == ("running", 2000, 3)


def test_counters_count_events_and_each_sub_agent_once(tmp_path):
    _session(tmp_path, "a", _group("g1", "idle", ["spawn:n1", "spawn:gone"], ["dag:R1"]))
    rows = {("spawn", "n1"): _row("completed"), ("dag", "R1"): _row("completed", nodes=2)}

    (card,) = _cards(tmp_path, {"web:a": rows})

    assert (card["events"], card["sub_agents"]) == (2, 4)
    assert (card["category"], card["running_since_ms"]) == ("idle", None)


def test_a_run_placed_on_several_events_counts_once(tmp_path):
    _session(tmp_path, "a", _group("g1", "needs_you", ["spawn:n1"], ["spawn:n1"], ["spawn:n1"]))

    (card,) = _cards(tmp_path, {"web:a": {("spawn", "n1"): _row("completed")}})

    assert (card["events"], card["sub_agents"]) == (3, 1)


def test_completed_cards_come_only_when_asked_and_counts_always(tmp_path):
    _session(tmp_path, "a", _group("done", "completed"), _group("ask", "needs_you"), _group("go", "idle"))

    sessions = scan(tmp_path)
    hidden = answer(sessions, lambda s: {}, include_completed=False)
    shown = answer(sessions, lambda s: {}, include_completed=True)

    assert sorted(c["group_id"] for c in hidden["cards"]) == ["ask", "go"]
    assert (hidden["completed_count"], hidden["needs_you_count"]) == (1, 1)
    assert sorted(c["group_id"] for c in shown["cards"]) == ["ask", "done", "go"]
    assert (shown["completed_count"], shown["needs_you_count"]) == (1, 1)


def test_cards_come_newest_first_across_conversations(tmp_path):
    _session(tmp_path, "a", _group("old", "idle", updated=5))
    _session(tmp_path, "b", _group("new", "idle", updated=9), _group("mid", "needs_you", updated=7))

    assert [c["group_id"] for c in _cards(tmp_path)] == ["new", "mid", "old"]


def test_only_host_conversations_with_a_board_are_read(tmp_path):
    _session(tmp_path, "host", _group("g1", "idle"))
    _session(tmp_path, "boardless")
    _session(tmp_path, "child", _group("g2", "idle"), key="sub:child")
    _session(tmp_path, "shelved", _group("g3", "idle"), meta={"archived": True})

    assert [(c["session_key"], c["group_id"]) for c in _cards(tmp_path)] == [("web:host", "g1")]


def test_the_last_metadata_record_is_the_one_read(tmp_path):
    _session(tmp_path, "renamed", _group("g1", "idle"))
    _session(tmp_path, "shelved", _group("g2", "idle"))
    for name, later in (
        ("renamed", {"title": "Better name"}),
        ("shelved", {"title": "Chat shelved", "archived": True}),
    ):
        transcript = tmp_path / "web" / f"{name}.jsonl"
        record = {"_type": "metadata", "key": f"web:{name}", "metadata": later}
        transcript.write_text(transcript.read_text(encoding="utf-8") + json.dumps(record) + "\n", encoding="utf-8")

    assert [(c["session_key"], c["session_title"]) for c in _cards(tmp_path)] == [("web:renamed", "Better name")]


def test_a_broken_session_is_skipped_not_fatal(tmp_path):
    _session(tmp_path, "good", _group("g1", "idle"))
    orphan = _session(tmp_path, "orphan", _group("g2", "idle"))
    (orphan.parent / "orphan.jsonl").unlink()
    _session(tmp_path, "garbled", _group("g3", "idle"))
    (tmp_path / "web" / "garbled.jsonl").write_text("not json\n", encoding="utf-8")

    assert [c["group_id"] for c in _cards(tmp_path)] == ["g1"]


def test_a_bad_line_does_not_hide_a_conversation_the_rail_lists(tmp_path):
    _session(tmp_path, "a", _group("g1", "idle"))
    transcript = tmp_path / "web" / "a.jsonl"
    transcript.write_text("{torn\n" + transcript.read_text(encoding="utf-8"), encoding="utf-8")

    assert [(c["group_id"], c["session_title"]) for c in _cards(tmp_path)] == [("g1", "Chat a")]


def test_an_unchanged_session_is_not_read_again(tmp_path, monkeypatch):
    session_dir = _session(tmp_path, "a", _group("g1", "idle"))
    reads: list[Path] = []
    original = overview._read_session

    def counting(*args, **kwargs):
        reads.append(args[0])
        return original(*args, **kwargs)

    monkeypatch.setattr(overview, "_read_session", counting)

    scan(tmp_path)
    scan(tmp_path)
    assert len(reads) == 1

    save_board(session_dir, Board([_group("g1", "idle")], []))
    scan(tmp_path)
    assert len(reads) == 2


def test_a_write_invalidates_the_scan_cache_although_the_db_mtime_does_not(tmp_path, monkeypatch):
    session_dir = _session(tmp_path, "a", _group("g_a", "idle"))
    database = session_dir / BOARD_DB_FILENAME
    keeper = sqlite3.connect(str(database))
    keeper.execute("SELECT 1 FROM grp").fetchone()
    reads: list[Path] = []
    original = overview._read_session

    def counting(*args, **kwargs):
        reads.append(args[0])
        return original(*args, **kwargs)

    monkeypatch.setattr(overview, "_read_session", counting)
    try:
        scan(tmp_path)
        mtime = database.stat().st_mtime_ns
        save_board(session_dir, Board([_group("g_a", "idle", updated=99)], []))
        assert database.stat().st_mtime_ns == mtime
        scan(tmp_path)
    finally:
        keeper.close()
    assert len(reads) == 2


def test_a_legacy_only_session_still_appears(tmp_path):
    session_dir = _session(tmp_path, "a")
    session_dir.mkdir()
    _write_legacy(session_dir, Board([_group("g_legacy", "idle")], []))

    (card,) = _cards(tmp_path)

    assert (card["session_key"], card["group_id"], card["events"]) == ("web:a", "g_legacy", 1)


def test_the_header_scan_answers_the_same_cards_as_a_whole_board(tmp_path):
    linked = _session(
        tmp_path,
        "a",
        _group("g_linked", "idle", ["spawn:n1"], ["dag:R1"], updated=5),
        _group("g_done", "completed", updated=8),
    )
    waiting = _session(tmp_path, "b", _group("g_wait", "needs_you", ["spawn:n2"], updated=7))
    graph = dag_root(linked) / "R1" / "graph.json"
    graph.parent.mkdir(parents=True)
    graph.write_text(json.dumps({"replan": {"run_id": "R2"}}), encoding="utf-8")
    linked_rows = {
        ("spawn", "n1"): _row("completed"),
        ("dag", "R1"): _row("completed", nodes=2),
        ("dag", "R2"): _row("running", started=2000),
    }
    waiting_rows = {("spawn", "n2"): _row("running", started=1000)}
    rows = {"web:a": linked_rows, "web:b": waiting_rows}

    sessions = scan(tmp_path)
    answered = answer(sessions, lambda session: rows[session.key], include_completed=True)

    session = next(s for s in sessions if s.key == "web:a")
    assert [(group.id, group.events, group.links) for group in session.groups] == [
        ("g_linked", 2, (("spawn", "n1"), ("dag", "R1"))),
        ("g_done", 1, ()),
    ]
    assert session.dag_runs == ("R1",)
    expected = _whole_board_cards(linked, "web:a", "Chat a", linked_rows)
    expected += _whole_board_cards(waiting, "web:b", "Chat b", waiting_rows)
    assert answered == {
        "cards": sorted(expected, key=lambda card: card["updated_at"], reverse=True),
        "completed_count": 1,
        "needs_you_count": 1,
    }


def test_run_state_is_read_on_every_answer(tmp_path):
    _session(tmp_path, "a", _group("g1", "idle", ["spawn:n1"]))
    asked: list[str] = []
    state = {"status": "running"}

    def rows_of(session):
        asked.append(session.key)
        return {("spawn", "n1"): _row(state["status"], started=1)}

    first = answer(scan(tmp_path), rows_of, include_completed=False)
    state["status"] = "interrupted"
    second = answer(scan(tmp_path), rows_of, include_completed=False)

    assert asked == ["web:a", "web:a"]
    assert [first["cards"][0]["category"], second["cards"][0]["category"]] == ["running", "idle"]


def test_a_session_with_no_runs_is_never_asked_for_them(tmp_path):
    _session(tmp_path, "a", _group("g1", "needs_you"))
    asked: list[str] = []

    answer(scan(tmp_path), lambda s: asked.append(s.key) or {}, include_completed=False)

    assert asked == []


def test_runs_that_cannot_be_read_leave_the_cards_standing(tmp_path):
    _session(tmp_path, "a", _group("g1", "idle", ["spawn:n1"]))

    def broken(_session):
        raise OSError("gone")

    (card,) = answer(scan(tmp_path), broken, include_completed=False)["cards"]

    assert (card["group_id"], card["category"], card["sub_agents"]) == ("g1", "idle", 1)


def test_cards_carry_title_and_summary_but_never_a_step_summary(tmp_path):
    _session(tmp_path, "a", _group("g1", "needs_you", title="Fix the blank page"))

    (card,) = _cards(tmp_path)

    assert set(card) == {f.name for f in dataclasses.fields(Card)}
    assert (card["title"], card["summary"], card["session_title"]) == (
        "Fix the blank page",
        "Where g1 stands",
        "Chat a",
    )
    assert "detail 0" not in json.dumps(card)


@pytest.mark.parametrize(
    ("first_user", "expected"),
    [
        ("fix the login page", "fix the login page"),
        ("fix the\n  login page", "fix the login page"),
        ("x" * 130, "x" * 120),
    ],
)
def test_an_untitled_session_is_named_by_its_first_message(tmp_path, first_user, expected):
    _session(tmp_path, "a", _group("g1", "idle"), meta={"title": ""}, first_user=first_user)

    (card,) = _cards(tmp_path)

    assert card["session_title"] == expected


def test_corrupt_change_seq_does_not_blank_the_page(tmp_path):
    _session(tmp_path, "good", _group("g1", "idle"))
    bad_dir = _session(tmp_path, "bad", _group("g2", "idle"))
    with sqlite3.connect(bad_dir / BOARD_DB_FILENAME) as conn:
        conn.execute("UPDATE meta SET v = 'abc' WHERE k = 'change_seq'")

    assert [(card["session_key"], card["group_id"]) for card in _cards(tmp_path)] == [
        ("web:bad", "g2"),
        ("web:good", "g1"),
    ]


def test_stamp_error_skips_only_the_broken_session(tmp_path, monkeypatch):
    _session(tmp_path, "good", _group("g1", "idle"))
    bad_dir = _session(tmp_path, "bad", _group("g2", "idle"))
    real_stamp = overview.board_stamp

    def fail_bad(session_dir: Path) -> tuple[str, int]:
        if session_dir == bad_dir:
            raise RuntimeError("boom")
        return real_stamp(session_dir)

    monkeypatch.setattr(overview, "board_stamp", fail_bad)

    assert [(card["session_key"], card["group_id"]) for card in _cards(tmp_path)] == [("web:good", "g1")]
