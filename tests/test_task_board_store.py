"""The Task Board's model and file store: what an update may say, and what survives a write."""

from __future__ import annotations

import copy
import dataclasses
import json
import shutil
import sqlite3
import sys
import tempfile
import threading
from collections.abc import Callable
from contextlib import closing
from pathlib import Path, PureWindowsPath

import pytest
from loguru import logger

from raven.agent.task_board import store
from raven.agent.task_board.board import (
    GROUP_SUMMARY_WORDS,
    TITLE_WORDS,
    Board,
    Dispatch,
    GroupRevision,
    Pending,
    ProgressStep,
    TaskGroup,
    TaskLink,
    UpdateRejectedError,
    apply_carry,
    apply_update,
    board_from_dict,
    board_to_dict,
    drop_turns,
    ignore_question,
    owning_groups,
    salvage,
    set_group_status,
    word_count,
)
from raven.agent.task_board.store import (
    BOARD_DB_FILENAME,
    LEGACY_BOARD_FILENAME,
    WriteResult,
    copy_board,
    load_board,
    load_board_with_seq,
    reset_board,
    save_board,
)

SPAWN = Dispatch("spawn:locate_login_bug", "Locate the blank-page bug")
DAG = Dispatch("dag:20261029T100213Z-3eb3b470", "Review fixes")
NEW = {"new_title": "Fix bug A", "new_summary": "Blank page after login"}
STEP = {"title": "Moved it", "summary": "Moved it along."}
ASKED = ["Which fix should I apply?", "Should the stale session be cleared too?"]


def _counter():
    seen = {"n": 0}

    def mint(prefix: str) -> str:
        seen["n"] += 1
        return f"{prefix}_{seen['n']}"

    return mint


def _one_group(status: str = "idle") -> Board:
    return apply_update(
        Board([], []),
        {
            "steps": [
                {
                    "new_title": "Fix bug A",
                    "new_summary": "Blank page after login; the cause is found",
                    "title": "Found it",
                    "summary": "The restored session has an empty token; three fixes proposed.",
                    "status": status,
                    "tasks": [SPAWN.handle],
                    **({"questions": ASKED} if status == "needs_you" else {}),
                }
            ]
        },
        [SPAWN],
        turn_at="T1",
        turn_id="turn-1",
        now_ms=5,
        mint=_counter(),
    )


def _write_legacy(path, board):
    (path / LEGACY_BOARD_FILENAME).write_text(
        json.dumps(board_to_dict(board, revisions=True), ensure_ascii=False, indent=1), encoding="utf-8"
    )


def _two_groups() -> Board:
    first = _one_group().groups[0]
    first.id = "g_a"
    return Board([first, TaskGroup("g_b", "Fix bug B", "second", "idle", 1, 1)], [])


def _words(n: int) -> str:
    return " ".join(["word"] * n)


OVER_20 = r"; the limit is 20: "
OVER_100 = r"; the limit is 100: "


def test_new_title_opens_a_group_holding_the_step():
    board = _one_group(status="needs_you")

    group = board.groups[0]
    assert (group.id, group.title, group.summary, group.status, group.created_at, group.updated_at) == (
        "g_1",
        "Fix bug A",
        "Blank page after login; the cause is found",
        "needs_you",
        5,
        5,
    )
    step = group.steps[0]
    assert (step.id, step.turn_at, step.turn_id, step.title, step.summary) == (
        "s_2",
        "T1",
        "turn-1",
        "Found it",
        "The restored session has an empty token; three fixes proposed.",
    )
    assert step.tasks == [TaskLink("spawn", "locate_login_bug", "Locate the blank-page bug")]


def test_every_dispatch_is_placed():
    empty = Board([], [])
    one_step = {**NEW, **STEP, "status": "idle"}

    with pytest.raises(UpdateRejectedError) as missing:
        apply_update(empty, {"steps": [{**one_step, "tasks": []}]}, [SPAWN, DAG], turn_at="T1", turn_id=None, now_ms=1)
    assert str(missing.value) == "not placed: spawn:locate_login_bug, dag:20261029T100213Z-3eb3b470"

    with pytest.raises(UpdateRejectedError) as foreign:
        apply_update(
            empty,
            {"steps": [{**one_step, "tasks": [SPAWN.handle, "spawn:other"]}]},
            [SPAWN],
            turn_at="T1",
            turn_id=None,
            now_ms=1,
        )
    assert str(foreign.value) == "not dispatched this turn: spawn:other"


def test_a_dispatch_placed_twice_in_one_step_is_refused():
    one_step = {**NEW, **STEP, "status": "idle"}

    with pytest.raises(UpdateRejectedError) as twice:
        apply_update(
            Board([], []),
            {"steps": [{**one_step, "tasks": [SPAWN.handle, SPAWN.handle]}]},
            [SPAWN],
            turn_at="T1",
            turn_id=None,
            now_ms=1,
        )
    assert str(twice.value) == "steps[0]: placed more than once: spawn:locate_login_bug"


def test_a_dispatch_may_be_placed_on_several_groups():
    """One run can advance several matters, so its handle goes on each group's step."""
    one_step = {**NEW, **STEP, "status": "idle"}
    board = apply_update(
        Board([], []),
        {
            "steps": [
                {**one_step, "new_title": "Fix bug A", "tasks": [SPAWN.handle]},
                {**one_step, "new_title": "Release notes", "tasks": [SPAWN.handle]},
            ]
        },
        [SPAWN],
        turn_at="T1",
        turn_id=None,
        now_ms=1,
        mint=_counter(),
    )

    assert [(g.id, g.title) for g in board.groups] == [("g_1", "Fix bug A"), ("g_3", "Release notes")]
    assert [[(t.kind, t.id) for t in s.tasks] for g in board.groups for s in g.steps] == [
        [("spawn", "locate_login_bug")],
        [("spawn", "locate_login_bug")],
    ]
    assert owning_groups(board, [SPAWN.handle], []) == ["g_1", "g_3"]


def test_unassigned_is_placed_with_the_turn_and_then_cleared():
    board = Board([], [Pending(DAG.handle, DAG.summary, "T0", None)])

    with pytest.raises(UpdateRejectedError, match=r"^not placed: dag:20261029T100213Z-3eb3b470$"):
        apply_update(
            board,
            {"steps": [{**NEW, **STEP, "status": "idle", "tasks": [SPAWN.handle]}]},
            [SPAWN],
            turn_at="T1",
            turn_id=None,
            now_ms=1,
        )

    after = apply_update(
        board,
        {"steps": [{**NEW, **STEP, "status": "idle", "tasks": [SPAWN.handle, DAG.handle]}]},
        [SPAWN],
        turn_at="T1",
        turn_id=None,
        now_ms=1,
    )
    assert after.unassigned == []
    assert after.groups[0].steps[0].tasks[1] == TaskLink("dag", "20261029T100213Z-3eb3b470", "Review fixes")
    assert board.unassigned, "the input board is never mutated"


def test_a_step_on_a_completed_group_reopens_it_unless_it_says_completed():
    done = set_group_status(_one_group(), "g_1", "completed", now_ms=6)
    assert done.groups[0].status == "completed"

    reopened = apply_update(
        done,
        {
            "steps": [
                {"group": "g_1", "title": "Back on it", "summary": "The user found a second case.", "status": "idle"}
            ]
        },
        [],
        turn_at="T2",
        turn_id=None,
        now_ms=7,
    )
    assert (reopened.groups[0].status, reopened.groups[0].updated_at) == ("idle", 7)
    assert [s.title for s in reopened.groups[0].steps] == ["Found it", "Back on it"]

    still_done = apply_update(
        done,
        {"steps": [{"group": "g_1", **STEP, "status": "completed"}]},
        [],
        turn_at="T2",
        turn_id=None,
        now_ms=7,
    )
    assert still_done.groups[0].status == "completed"


def test_steps_may_be_empty_only_when_nothing_was_dispatched():
    board = _one_group()

    with pytest.raises(UpdateRejectedError, match=r"^steps may be empty only when nothing was dispatched$"):
        apply_update(board, {"steps": []}, [DAG], turn_at="T2", turn_id=None, now_ms=9)

    unchanged = apply_update(board, {"steps": []}, [], turn_at="T2", turn_id=None, now_ms=9)
    assert board_to_dict(unchanged) == board_to_dict(board)


def test_a_step_names_its_group_once_and_carries_a_title_and_a_summary():
    board = _one_group()

    def rejected(step: dict) -> str:
        with pytest.raises(UpdateRejectedError) as exc:
            apply_update(board, {"steps": [step]}, [], turn_at="T2", turn_id=None, now_ms=9)
        return str(exc.value)

    assert rejected({"group": "g_1", **NEW, **STEP, "status": "idle"}) == (
        "steps[0]: a step needs exactly one of group and new_title"
    )
    assert rejected({**STEP, "status": "idle"}) == "steps[0]: a step needs exactly one of group and new_title"
    assert rejected({"group": "g_x", **STEP, "status": "idle"}) == "steps[0]: unknown group: g_x"
    assert (
        rejected({"group": "g_1", **STEP, "status": "done"})
        == "steps[0]: unknown status: done; use needs_you, running, idle or completed"
    )
    assert rejected({**NEW, "new_title": "   ", **STEP, "status": "idle"}) == "steps[0]: new_title is empty"
    assert rejected({"new_title": "Fix bug B", **STEP, "status": "idle"}) == "steps[0]: new_summary is empty"
    assert rejected({"group": "g_1", "new_summary": "x", **STEP, "status": "idle"}) == (
        "steps[0]: new_summary goes with new_title; change an existing group's summary in groups"
    )
    assert rejected({"group": "g_1", **STEP, "title": "  ", "status": "idle"}) == "steps[0]: title is empty"
    assert rejected({"group": "g_1", "title": "Moved it", "status": "idle"}) == "steps[0]: summary is empty"


def test_word_count_counts_each_word_of_a_spaced_script_once():
    assert word_count("Fix the blank page after login") == 6
    assert word_count("ui-web feat/composer-resizable-height") == 2
    assert word_count("v2.1 -- don't panic!") == 3
    assert word_count("") == 0
    assert word_count(" -- ") == 0


def test_titles_and_group_summaries_keep_to_their_word_limits():
    assert (TITLE_WORDS, GROUP_SUMMARY_WORDS) == (20, 100)
    board = _one_group()

    def apply(args: dict) -> Board:
        return apply_update(board, args, [], turn_at="T2", turn_id=None, now_ms=9)

    fits = apply(
        {
            "steps": [
                {
                    "new_title": _words(20),
                    "new_summary": _words(100),
                    "title": _words(20),
                    "summary": "x " * 2500,
                    "status": "idle",
                }
            ]
        }
    )
    assert fits.groups[1].steps[0].summary == ("x " * 2500).strip(), "a step's summary has no limit"

    for step, refusal in [
        ({**NEW, "new_title": _words(21), **STEP}, rf"^steps\[0\]: new_title is 21 words long{OVER_20}word word"),
        ({**NEW, "new_summary": _words(101), **STEP}, rf"^steps\[0\]: new_summary is 101 words long{OVER_100}word"),
        ({"group": "g_1", **STEP, "title": _words(21)}, rf"^steps\[0\]: title is 21 words long{OVER_20}word word"),
    ]:
        with pytest.raises(UpdateRejectedError, match=refusal):
            apply({"steps": [{**step, "status": "idle"}]})


def test_groups_change_a_group_s_own_title_summary_and_status():
    board = apply_update(
        _one_group(),
        {
            "steps": [
                {
                    "group": "g_1",
                    "title": "Fixed it",
                    "summary": "Patched the restore.",
                    "status": "needs_you",
                    "questions": ["Does the page load for you now?"],
                }
            ],
            "groups": [{"group": "g_1", "title": "Fix the blank page", "summary": "Fix in; the user checks it"}],
        },
        [],
        turn_at="T2",
        turn_id=None,
        now_ms=9,
    )
    group = board.groups[0]
    assert (group.title, group.summary, group.status, group.updated_at) == (
        "Fix the blank page",
        "Fix in; the user checks it",
        "needs_you",
        9,
    )
    assert [s.title for s in group.steps] == ["Found it", "Fixed it"]

    parked = apply_update(
        board,
        {"groups": [{"group": "g_1", "summary": "Put off until Monday", "status": "idle"}]},
        [],
        turn_at="T3",
        turn_id=None,
        now_ms=10,
    )
    group = parked.groups[0]
    assert (group.summary, group.status, group.updated_at, len(group.steps)) == (
        "Put off until Monday",
        "idle",
        10,
        2,
    )


def test_a_groups_entry_must_change_something_it_may_change():
    board = _one_group()

    def rejected(args: dict) -> str:
        with pytest.raises(UpdateRejectedError) as exc:
            apply_update(board, args, [], turn_at="T2", turn_id=None, now_ms=9)
        return str(exc.value)

    assert rejected({"groups": [{"group": "g_9", "summary": "x"}]}) == "groups[0]: unknown group: g_9"
    assert rejected({"groups": [{"group": "g_1"}]}) == (
        "groups[0]: a groups entry needs at least one of title, summary and status"
    )
    assert (
        rejected({"groups": [{"group": "g_1", "status": "done"}]})
        == "groups[0]: unknown status: done; use needs_you, running, idle or completed"
    )
    assert rejected({"groups": [{"group": "g_1", "summary": " "}]}) == "groups[0]: summary is empty"
    assert rejected({"groups": [{"group": "g_1", "summary": "a"}, {"group": "g_1", "title": "b"}]}) == (
        "groups[1]: g_1 appears twice in groups"
    )
    assert rejected(
        {"steps": [{"group": "g_1", **STEP, "status": "idle"}], "groups": [{"group": "g_1", "status": "idle"}]}
    ) == ("groups[0]: g_1 has a step this turn; set its status on the step")
    with pytest.raises(UpdateRejectedError, match=rf"^groups\[0\]: title is 21 words long{OVER_20}"):
        apply_update(
            board, {"groups": [{"group": "g_1", "title": _words(21)}]}, [], turn_at="T2", turn_id=None, now_ms=9
        )
    with pytest.raises(UpdateRejectedError, match=rf"^groups\[0\]: summary is 101 words long{OVER_100}"):
        apply_update(
            board, {"groups": [{"group": "g_1", "summary": _words(101)}]}, [], turn_at="T2", turn_id=None, now_ms=9
        )


def test_a_group_takes_one_step_per_update():
    """A second step would win the status and leave the first one's questions on a
    step the page no longer reads as the latest."""
    board = _one_group()
    args = {
        "steps": [
            {"group": "g_1", **STEP, "status": "needs_you", "questions": ASKED[:1]},
            {"group": "g_1", **STEP, "status": "running"},
        ]
    }

    with pytest.raises(UpdateRejectedError) as exc:
        apply_update(board, args, [], turn_at="T2", turn_id=None, now_ms=9)

    assert str(exc.value) == "steps[1]: g_1 appears twice in steps; give each group one step per turn"


def test_a_refusal_names_every_rule_the_update_breaks_not_only_the_first():
    """Told one fault per refusal, the model meets the next only on its next call, and
    three calls end the update: a fault behind an over-long summary surfaced on the last."""
    args = {
        "steps": [{"group": "g_1", **STEP, "status": "running", "tasks": [DAG.handle]}],
        "groups": [{"group": "g_1", "status": "running", "summary": _words(130)}],
    }

    with pytest.raises(UpdateRejectedError) as exc:
        apply_update(_one_group(), args, [DAG], turn_at="T2", turn_id=None, now_ms=9)

    first, second = str(exc.value).splitlines()
    assert first == "groups[0]: summary is 130 words long; the limit is 100: word word word word word..."
    assert second == "groups[0]: g_1 has a step this turn; set its status on the step"


def test_a_refusal_names_the_entry_each_fault_is_in():
    args = {"steps": [{"group": "g_1", **STEP, "status": "idle"}, {**NEW, **STEP, "title": " ", "status": "idle"}]}

    with pytest.raises(UpdateRejectedError) as exc:
        apply_update(_one_group(), args, [], turn_at="T2", turn_id=None, now_ms=9)

    assert str(exc.value) == "steps[1]: title is empty"


def test_a_step_of_an_unknown_status_is_not_also_refused_for_its_questions():
    """Questions are judged against the status; an unknown one has nothing to judge them by."""
    step = {"group": "g_1", **STEP, "status": "waiting", "questions": ["Which fix should I apply?"]}

    with pytest.raises(UpdateRejectedError) as exc:
        apply_update(_one_group(), {"steps": [step]}, [], turn_at="T2", turn_id=None, now_ms=9)

    assert str(exc.value) == "steps[0]: unknown status: waiting; use needs_you, running, idle or completed"


def test_a_group_of_the_wrong_type_is_refused_not_raised():
    args = {
        "steps": [{"group": ["g_1"], **STEP, "status": "idle"}],
        "groups": [{"group": {"id": "g_1"}, "summary": "Moved"}],
    }

    with pytest.raises(UpdateRejectedError) as exc:
        apply_update(_one_group(), args, [], turn_at="T2", turn_id=None, now_ms=9)

    assert str(exc.value).splitlines() == [
        "steps[0]: unknown group: ['g_1']",
        "groups[0]: unknown group: {'id': 'g_1'}",
    ]


def test_allow_long_takes_text_past_its_limit_as_written_and_lets_no_other_fault_by():
    args = {
        "steps": [
            {
                "group": "g_1",
                "title": _words(25),
                "summary": "Asked.",
                "status": "needs_you",
                "questions": [_words(110)],
            },
            {**NEW, "new_title": _words(22), "new_summary": _words(105), **STEP, "status": "idle"},
        ],
        "groups": [{"group": "g_1", "summary": _words(130)}],
    }

    after = apply_update(_one_group(), args, [], turn_at="T2", turn_id=None, now_ms=9, allow_long=True)

    fix, new = after.groups
    assert (fix.summary, fix.steps[-1].title, fix.steps[-1].questions) == (_words(130), _words(25), [_words(110)])
    assert (new.title, new.summary) == (_words(22), _words(105))
    with pytest.raises(UpdateRejectedError) as exc:
        apply_update(
            _one_group(),
            {**args, "groups": [{"group": "g_1", "status": "idle"}]},
            [],
            turn_at="T2",
            turn_id=None,
            now_ms=9,
            allow_long=True,
        )
    assert str(exc.value) == "groups[0]: g_1 has a step this turn; set its status on the step"


def test_a_salvage_keeps_the_step_and_its_work_and_drops_only_the_groups_field_at_fault():
    """A status the step already sets is let go; the summary written beside it stays."""
    board = _one_group()
    last = {
        "steps": [{"group": "g_1", **STEP, "status": "running", "tasks": [DAG.handle]}],
        "groups": [{"group": "g_1", "status": "running", "summary": _words(130)}],
    }

    kept = salvage(board, last)

    assert kept == {**last, "groups": [{"group": "g_1", "summary": _words(130)}]}
    group = apply_update(board, kept, [DAG], turn_at="T2", turn_id=None, now_ms=9, allow_long=True).groups[0]
    assert (group.status, group.summary, group.steps[-1].tasks[0].id) == ("running", _words(130), DAG.handle[4:])


def test_a_salvage_keeps_one_entry_per_group_and_none_for_a_group_the_board_lacks():
    last = {
        "steps": [],
        "groups": [
            {"group": "g_9", "summary": "Gone"},
            {"group": "g_1", "status": "needs_you", "title": "Fix the blank page"},
            {"group": "g_1", "summary": "A second entry"},
            "not an entry",
        ],
    }

    assert salvage(_one_group(), last)["groups"] == [{"group": "g_1", "title": "Fix the blank page"}]


def test_a_salvage_leaves_a_fault_in_a_step_or_a_placement_to_be_refused():
    board = _one_group()
    last = {"steps": [{"group": "g_1", **STEP, "status": "idle"}], "groups": [{"group": "g_1", "status": "idle"}]}

    kept = salvage(board, last)

    assert kept["groups"] == []
    with pytest.raises(UpdateRejectedError, match=r"^not placed: dag:20261029T100213Z-3eb3b470$"):
        apply_update(board, kept, [DAG], turn_at="T2", turn_id=None, now_ms=9, allow_long=True)


def test_a_salvage_drops_a_step_at_fault_that_places_no_work():
    """One bad step must not cost the rest of the update: an owner's own step, on a turn a
    result opened, used to be kept by the fence that dropped every other matter."""
    board = _one_group()
    gid = board.groups[0].id
    stray = {"new_title": "Notes", "new_summary": "Drafting", **STEP, "status": "not-a-status"}
    last = {"steps": [{"group": gid, **STEP, "status": "idle"}, stray]}

    kept = salvage(board, last)

    assert kept["steps"] == [last["steps"][0]]
    after = apply_update(board, kept, [], turn_at="T2", turn_id=None, now_ms=9, allow_long=True)
    assert [len(g.steps) for g in after.groups] == [2]


def test_a_salvage_keeps_one_step_per_group():
    """A group stepped twice is refused whole though neither step is at fault on its own: the
    group keeps the step that places work, else its first."""
    board = _one_group()
    gid = board.groups[0].id
    first = {"group": gid, **STEP, "status": "idle"}
    again = {"group": gid, "title": "Moved it again", "summary": "Again.", "status": "idle"}
    working = {"group": gid, **STEP, "status": "running", "tasks": [DAG.handle]}

    kept = salvage(board, {"steps": [first, again]})

    assert kept["steps"] == [first]
    after = apply_update(board, kept, [], turn_at="T2", turn_id=None, now_ms=9, allow_long=True)
    assert [len(g.steps) for g in after.groups] == [2]
    assert salvage(board, {"steps": [first, working]})["steps"] == [working]
    assert salvage(board, {"steps": [working, again]})["steps"] == [working]
    opened = {**NEW, **STEP, "status": "idle"}
    assert salvage(board, {"steps": [opened, first, again]})["steps"] == [opened, first]
    twice = {**working, "tasks": [SPAWN.handle]}
    assert salvage(board, {"steps": [working, twice]})["steps"] == [working, twice], "left for the rules to refuse"


def test_a_salvage_keeps_the_step_that_asks_over_a_first_that_does_not():
    """The fence kept a step that asked the user and dropped the bare one beside it; a group
    stepped twice must not lose its question to the order the steps were written in."""
    board = _one_group()
    gid = board.groups[0].id
    first = {"group": gid, **STEP, "status": "idle"}
    asking = {"group": gid, **STEP, "status": "needs_you", "questions": ASKED[:1]}
    again = {"group": gid, **STEP, "status": "needs_you", "questions": ASKED[1:]}

    assert salvage(board, {"steps": [first, asking, again]})["steps"] == [asking]


def test_a_salvage_keeps_a_step_at_fault_that_places_work_for_the_rules_to_refuse():
    board = _one_group()
    faulty = {"group": board.groups[0].id, **STEP, "status": "not-a-status", "tasks": [DAG.handle]}

    kept = salvage(board, {"steps": [faulty]})

    assert kept["steps"] == [faulty]
    with pytest.raises(UpdateRejectedError):
        apply_update(board, kept, [DAG], turn_at="T2", turn_id=None, now_ms=9, allow_long=True)


def test_set_group_status_completes_and_reopens():
    board = _one_group()

    done = set_group_status(board, "g_1", "completed", now_ms=20)
    assert (done.groups[0].status, done.groups[0].updated_at) == ("completed", 20)
    reopened = set_group_status(done, "g_1", "idle", now_ms=21)
    assert reopened.groups[0].status == "idle"

    with pytest.raises(KeyError):
        set_group_status(board, "g_9", "completed", now_ms=22)
    with pytest.raises(
        UpdateRejectedError, match=r"^unknown status: finished; use needs_you, running, idle or completed$"
    ):
        set_group_status(board, "g_1", "finished", now_ms=22)


def test_drop_turns_drops_undone_steps_and_groups_left_empty():
    board = apply_update(
        _one_group(),
        {
            "steps": [
                {"group": "g_1", **STEP, "status": "idle"},
                {
                    "new_title": "Release notes",
                    "new_summary": "Notes for 0.3",
                    **STEP,
                    "status": "needs_you",
                    "questions": ASKED,
                },
            ]
        },
        [],
        turn_at="T2",
        turn_id=None,
        now_ms=9,
        mint=_counter(),
    )

    board.unassigned = [Pending(DAG.handle, DAG.summary, "T2", None)]

    pruned = drop_turns(board, {"T2"})

    assert [g.title for g in pruned.groups] == ["Fix bug A"]
    assert [s.turn_at for s in pruned.groups[0].steps] == ["T1"]
    assert pruned.unassigned == []


def test_the_dict_shape_round_trips():
    board = _one_group()
    data = board_to_dict(board)

    assert data["version"] == 1
    assert data["groups"][0]["summary"] == "Blank page after login; the cause is found"
    assert data["groups"][0]["steps"][0]["summary"].startswith("The restored session")
    assert data["groups"][0]["steps"][0]["tasks"] == [
        {"kind": "spawn", "id": "locate_login_bug", "summary": "Locate the blank-page bug"}
    ]
    assert board_to_dict(board_from_dict(json.loads(json.dumps(data)))) == data


def test_a_board_written_before_titles_loads_its_step_text_as_title_and_summary():
    data = {
        "version": 1,
        "groups": [
            {
                "id": "g_1",
                "title": "Fix bug A",
                "status": "idle",
                "created_at": 1,
                "updated_at": 1,
                "steps": [{"id": "s_1", "turn_at": "T1", "turn_id": None, "text": "Found it", "tasks": []}],
            }
        ],
        "unassigned": [],
    }

    group = board_from_dict(data).groups[0]

    assert group.summary == ""
    assert (group.steps[0].title, group.steps[0].summary) == ("Found it", "Found it")


def test_save_round_trips_and_leaves_no_temporary_file(tmp_path):
    board = _one_group()

    save_board(tmp_path, board)

    assert sorted(p.name for p in tmp_path.iterdir()) == [BOARD_DB_FILENAME]
    assert board_to_dict(load_board(tmp_path)) == board_to_dict(board)


def test_a_missing_file_loads_as_an_empty_board(tmp_path):
    assert board_to_dict(load_board(tmp_path / "nowhere")) == {"version": 1, "groups": [], "unassigned": []}


def test_a_corrupt_file_loads_as_an_empty_board_and_says_so(tmp_path):
    (tmp_path / LEGACY_BOARD_FILENAME).write_text("{not json", encoding="utf-8")
    warnings: list[str] = []
    sink = logger.add(lambda message: warnings.append(str(message)), level="WARNING")
    try:
        board = load_board(tmp_path)
    finally:
        logger.remove(sink)

    assert board.groups == [] and board.unassigned == []
    assert any(LEGACY_BOARD_FILENAME in w and "set aside as" in w for w in warnings)


@pytest.mark.parametrize(
    "text", ["{not json", '{"groups": [{"title": "no id"}]}', "\udcff"], ids=["json", "shape", "bytes"]
)
def test_an_unreadable_board_is_set_aside_not_lost(tmp_path, text):
    """The next write would replace the only copy; set aside, it can still be read by hand."""
    path = tmp_path / LEGACY_BOARD_FILENAME
    path.write_bytes(text.encode("utf-8", "surrogateescape"))

    assert load_board(tmp_path).groups == []
    save_board(tmp_path, _one_group())

    aside = list(tmp_path.glob(f"{LEGACY_BOARD_FILENAME}.unreadable-*"))
    assert [p.read_bytes() for p in aside] == [text.encode("utf-8", "surrogateescape")]
    assert load_board(tmp_path).groups[0].title == "Fix bug A"


def test_a_board_that_cannot_be_opened_is_left_where_it_is(tmp_path):
    """Not a bad file but a bad read: there may be nothing wrong with it."""
    (tmp_path / LEGACY_BOARD_FILENAME).mkdir()

    assert load_board(tmp_path).groups == []
    assert (tmp_path / LEGACY_BOARD_FILENAME).is_dir()
    assert list(tmp_path.glob(f"{LEGACY_BOARD_FILENAME}.unreadable-*")) == []


def test_a_database_that_is_not_one_is_set_aside_and_the_write_lands(tmp_path):
    """A file SQLite reads as no database at all has nothing to lose by being set
    aside, and a board that could never be written again is worse than one that
    starts over with the file kept under a name of its own."""
    garbage = b"this is not a sqlite database" * 4
    (tmp_path / BOARD_DB_FILENAME).write_bytes(garbage)

    save_board(tmp_path, _one_group())

    aside = list(tmp_path.glob(f"{BOARD_DB_FILENAME}.unreadable-*"))
    assert [p.read_bytes() for p in aside] == [garbage]
    assert load_board(tmp_path).groups[0].title == "Fix bug A"


def test_a_database_that_cannot_be_opened_is_left_where_it_is(tmp_path):
    """Not a bad file but a bad read: there may be nothing wrong with it, and
    replacing it with an empty board would shadow it for every later read."""
    (tmp_path / BOARD_DB_FILENAME).mkdir()

    with pytest.raises(OSError, match="could not be opened"):
        save_board(tmp_path, _one_group())

    assert (tmp_path / BOARD_DB_FILENAME).is_dir()
    assert list(tmp_path.glob(f"{BOARD_DB_FILENAME}.unreadable-*")) == []


def test_a_malformed_database_is_set_aside_and_the_write_lands(tmp_path):
    """Truncated by a crash: SQLite names the image, which is as final as a file
    that is no database."""
    save_board(tmp_path, _two_groups())
    path = tmp_path / BOARD_DB_FILENAME
    whole = path.read_bytes()
    path.write_bytes(whole[: len(whole) // 3])

    save_board(tmp_path, _one_group())

    assert [p.read_bytes() for p in tmp_path.glob(f"{BOARD_DB_FILENAME}.unreadable-*")] == [whole[: len(whole) // 3]]
    assert load_board(tmp_path).groups[0].title == "Fix bug A"


def test_a_database_that_only_cannot_be_read_is_left_where_it_is(tmp_path, monkeypatch):
    """``unable to open database file`` names the read, not the content: a file
    another user owns, a directory in its place, a filesystem not mounted yet.
    There may be nothing wrong with it, so it stays and the write is refused."""
    save_board(tmp_path, _one_group())
    whole = (tmp_path / BOARD_DB_FILENAME).read_bytes()

    def denied(_connection):
        raise sqlite3.OperationalError("unable to open database file")

    monkeypatch.setattr(store, "_has_schema", denied)
    with pytest.raises(OSError, match="could not be opened"):
        save_board(tmp_path, _one_group())

    assert (tmp_path / BOARD_DB_FILENAME).read_bytes() == whole
    assert list(tmp_path.glob(f"{BOARD_DB_FILENAME}.unreadable-*")) == []


def test_a_database_that_cannot_be_set_aside_refuses_the_write(tmp_path, monkeypatch):
    """A read-only filesystem, a Windows handle, a scanner holding the file: the
    file stays, so the write is refused rather than retried against the same
    file, and the only copy of it is not replaced by an empty board."""
    garbage = b"this is not a sqlite database" * 4
    (tmp_path / BOARD_DB_FILENAME).write_bytes(garbage)

    def denied(path, to):
        raise PermissionError(13, "Access is denied", str(path))

    monkeypatch.setattr(store.files, "move", denied)
    with pytest.raises(OSError, match="could not be opened"):
        save_board(tmp_path, _one_group())

    assert (tmp_path / BOARD_DB_FILENAME).read_bytes() == garbage
    assert list(tmp_path.glob(f"{BOARD_DB_FILENAME}.unreadable-*")) == []


def test_reset_and_copy(tmp_path):
    src, dst = tmp_path / "a", tmp_path / "b"
    save_board(src, _one_group())

    copy_board(src, dst)
    assert board_to_dict(load_board(dst)) == board_to_dict(load_board(src))

    reset_board(src)
    assert load_board(src).groups == []
    copy_board(tmp_path / "missing", tmp_path / "c")
    assert not (tmp_path / "c" / BOARD_DB_FILENAME).exists()


def test_malformed_updates_are_refused_not_raised():
    board = _one_group()

    def rejected(args: dict) -> str:
        with pytest.raises(UpdateRejectedError) as exc:
            apply_update(board, args, [], turn_at="T2", turn_id=None, now_ms=9)
        return str(exc.value)

    assert rejected({"steps": {"group": "g_1"}}) == "steps must be a list"
    assert rejected({"steps": ["advanced the bug"]}) == "each step must be an object"
    assert rejected({"groups": "g_1"}) == "groups must be a list"
    assert rejected({"groups": ["g_1"]}) == "each groups entry must be an object"
    assert rejected({"steps": [{"group": "g_1", **STEP, "status": "idle", "tasks": "spawn:a"}]}) == (
        "steps[0]: tasks must be a list of handles"
    )


def test_drop_turns_removes_only_the_named_turns():
    board = apply_update(
        _one_group(),
        {"steps": [{"group": "g_1", **STEP, "status": "idle"}]},
        [],
        turn_at="T2",
        turn_id=None,
        now_ms=9,
    )

    after = drop_turns(board, {"T2"})

    assert [s.turn_at for s in after.groups[0].steps] == ["T1"]
    assert drop_turns(board, {"T9"}).groups == board.groups


def _asked_on_t2(board: Board) -> Board:
    """T2 leaves the T1 group waiting on the user, under a summary it rewrote."""
    return apply_update(
        board,
        {
            "steps": [{"group": "g_1", **STEP, "status": "needs_you", "questions": ASKED[:1]}],
            "groups": [{"group": "g_1", "summary": "Cause found; which fix?"}],
        },
        [],
        turn_at="T2",
        turn_id=None,
        now_ms=9,
    )


def test_an_undo_puts_back_what_the_undone_turn_changed_on_a_group():
    before = _one_group()

    undone = drop_turns(_asked_on_t2(before), {"T2"})

    group = undone.groups[0]
    assert (group.status, group.summary, group.updated_at) == ("idle", "Blank page after login; the cause is found", 5)
    assert board_to_dict(undone, revisions=True) == board_to_dict(before, revisions=True)


def test_an_undo_keeps_what_the_reader_set_after_the_undone_turn():
    completed = set_group_status(_asked_on_t2(_one_group()), "g_1", "completed", now_ms=12)

    group = drop_turns(completed, {"T2"}).groups[0]

    assert (group.status, group.updated_at) == ("completed", 12)
    assert group.summary == "Blank page after login; the cause is found"


def test_an_undo_puts_back_an_older_steps_questions_the_carry_changed():
    before = _one_group("needs_you")
    settled = apply_carry(before, {"groups": [{"group": "g_1", "questions": []}]}, ["g_1"], turn_at="T2", now_ms=9)

    undone = drop_turns(settled, {"T2"})

    group = undone.groups[0]
    assert (group.status, group.steps[0].questions) == ("needs_you", ASKED)
    assert board_to_dict(undone, revisions=True) == board_to_dict(before, revisions=True)


def test_an_undo_removes_a_question_the_carry_added_to_an_older_step():
    before = _one_group("needs_you")
    added = apply_carry(
        before,
        {"groups": [{"group": "g_1", "questions": [*ASKED, "Which branch?"]}]},
        ["g_1"],
        turn_at="T2",
        now_ms=9,
    )

    undone = drop_turns(added, {"T2"})

    assert undone.groups[0].steps[0].questions == ASKED


def test_an_undo_does_not_overwrite_a_question_the_reader_set_aside_after():
    before = _one_group("needs_you")
    step_id = before.groups[0].steps[0].id
    narrowed = apply_carry(
        before, {"groups": [{"group": "g_1", "questions": ASKED[:1]}]}, ["g_1"], turn_at="T2", now_ms=9
    )
    reader = ignore_question(narrowed, "g_1", step_id, ASKED[0], now_ms=10)

    undone = drop_turns(reader, {"T2"})

    assert undone.groups[0].steps[0].questions == []


def test_an_undo_puts_back_a_groups_entry_the_turn_made_without_a_step():
    renamed = apply_update(
        _one_group(),
        {"groups": [{"group": "g_1", "title": "Fix the login bug"}]},
        [],
        turn_at="T2",
        turn_id=None,
        now_ms=9,
    )

    group = drop_turns(renamed, {"T2"}).groups[0]

    assert (group.title, group.updated_at) == ("Fix bug A", 5)


def test_an_undo_of_two_turns_unwinds_both():
    t3 = apply_update(
        _asked_on_t2(_one_group()),
        {
            "steps": [{"group": "g_1", **STEP, "status": "running"}],
            "groups": [{"group": "g_1", "title": "Fix the login bug"}],
        },
        [],
        turn_at="T3",
        turn_id=None,
        now_ms=11,
    )

    group = drop_turns(t3, {"T2", "T3"}).groups[0]

    assert (group.title, group.summary, group.status, group.updated_at) == (
        "Fix bug A",
        "Blank page after login; the cause is found",
        "idle",
        5,
    )


def test_revisions_live_in_the_file_and_stay_off_the_wire(tmp_path):
    board = _asked_on_t2(_one_group())

    save_board(tmp_path, board)

    assert "revisions" not in board_to_dict(board)["groups"][0]
    assert load_board(tmp_path).groups[0].revisions == board.groups[0].revisions
    assert drop_turns(load_board(tmp_path), {"T2"}).groups[0].status == "idle"


def test_a_group_with_no_status_on_file_reads_idle():
    data = board_to_dict(_one_group())
    del data["groups"][0]["status"]

    assert board_from_dict(data).groups[0].status == "idle"


@pytest.mark.parametrize("former", ["active", "waiting", "blocked", "parked"])
def test_a_status_from_before_the_four_is_refused(former):
    board = _one_group()

    with pytest.raises(
        UpdateRejectedError, match=rf"^steps\[0\]: unknown status: {former}; use needs_you, running, idle or completed$"
    ):
        apply_update(
            board,
            {"steps": [{"group": board.groups[0].id, **STEP, "status": former}]},
            [],
            turn_at="T2",
            turn_id=None,
            now_ms=9,
        )


def test_needs_you_goes_on_a_step_never_in_groups():
    with pytest.raises(
        UpdateRejectedError, match=r"^groups\[0\]: needs_you goes on a step, with the questions it asks$"
    ):
        apply_update(
            _one_group(),
            {"groups": [{"group": "g_1", "status": "needs_you"}]},
            [],
            turn_at="T2",
            turn_id=None,
            now_ms=9,
        )


def test_a_needs_you_step_keeps_the_questions_its_reply_asked():
    board = apply_update(
        Board([], []),
        {"steps": [{**NEW, **STEP, "status": "needs_you", "questions": [f" {q} " for q in ASKED]}]},
        [],
        turn_at="T1",
        turn_id=None,
        now_ms=1,
    )

    assert board.groups[0].steps[0].questions == ASKED
    assert board_to_dict(board)["groups"][0]["steps"][0]["questions"] == ASKED
    assert board_from_dict(board_to_dict(board)).groups[0].steps[0].questions == ASKED


def test_a_step_from_before_questions_reads_none():
    data = board_to_dict(_one_group())
    del data["groups"][0]["steps"][0]["questions"]

    assert board_from_dict(data).groups[0].steps[0].questions == []


@pytest.mark.parametrize(
    ("step", "refusal"),
    [
        (
            {"status": "needs_you"},
            r"^steps\[0\]: a needs_you step lists the questions its reply asked the user in questions$",
        ),
        (
            {"status": "needs_you", "questions": []},
            r"^steps\[0\]: a needs_you step lists the questions its reply asked the user in questions$",
        ),
        (
            {"status": "running", "questions": ["Which fix?"]},
            r"^steps\[0\]: questions go only with needs_you: a reply that asks the user something is needs_you$",
        ),
        ({"status": "needs_you", "questions": "Which fix?"}, r"^steps\[0\]: questions must be a list of questions$"),
        (
            {"status": "needs_you", "questions": ["Which fix?", 3]},
            r"^steps\[0\]: questions must be a list of questions$",
        ),
        ({"status": "needs_you", "questions": ["Which fix?", " "]}, r"^steps\[0\]: questions\[1\] is empty$"),
        (
            {"status": "needs_you", "questions": [_words(101)]},
            rf"^steps\[0\]: questions\[0\] is 101 words long{OVER_100}word word",
        ),
    ],
)
def test_questions_come_with_needs_you_and_only_with_it(step, refusal):
    with pytest.raises(UpdateRejectedError, match=refusal):
        apply_update(Board([], []), {"steps": [{**NEW, **STEP, **step}]}, [], turn_at="T1", turn_id=None, now_ms=1)


def test_a_question_of_a_hundred_words_is_kept():
    question = _words(100)

    board = apply_update(
        Board([], []),
        {"steps": [{**NEW, **STEP, "status": "needs_you", "questions": [question]}]},
        [],
        turn_at="T1",
        turn_id=None,
        now_ms=1,
    )

    assert board.groups[0].steps[0].questions == [question]


def test_one_update_moves_several_groups_at_once():
    def matter(gid: str, status: str, questions=()) -> TaskGroup:
        step = ProgressStep(f"s_{gid}", "T0", None, "Earlier", "Earlier.", [], list(questions))
        return TaskGroup(gid, f"Matter {gid}", f"Where {gid} stands", status, 1, 1, [step])

    board = Board([matter("g_a", "idle"), matter("g_b", "running"), matter("g_c", "needs_you", ["Bump it now?"])], [])

    out = apply_update(
        board,
        {
            "steps": [
                {"group": "g_a", **STEP, "status": "needs_you", "questions": ["Which fix?"]},
                {"group": "g_b", **STEP, "status": "completed"},
                {**NEW, **STEP, "status": "running"},
            ],
            "groups": [{"group": "g_c", "status": "idle"}],
        },
        [],
        turn_at="T1",
        turn_id=None,
        now_ms=9,
    )

    new = next(g for g in out.groups if g.id not in {"g_a", "g_b", "g_c"})
    assert {g.id: g.status for g in out.groups} == {
        "g_a": "needs_you",
        "g_b": "completed",
        "g_c": "idle",
        new.id: "running",
    }
    assert [(len(g.steps), g.updated_at) for g in out.groups] == [(2, 9), (2, 9), (1, 9), (1, 9)]


def _asking(*questions_per_step: list[str]) -> Board:
    steps = [
        ProgressStep(f"s_{i}", "T0", None, "Asked", "Asked.", [], list(q)) for i, q in enumerate(questions_per_step)
    ]
    return Board([TaskGroup("g_1", "Fix bug A", "Where it stands", "needs_you", 1, 1, steps)], [])


def test_ignoring_a_question_sets_it_aside_and_the_last_one_leaves_the_group_idle():
    board = _asking(["Which fix?", "Clear the session too?"])

    once = ignore_question(board, "g_1", "s_0", "Which fix?", now_ms=9)
    assert (once.groups[0].steps[0].questions, once.groups[0].status) == (["Clear the session too?"], "needs_you")
    assert board.groups[0].steps[0].questions == ["Which fix?", "Clear the session too?"]

    twice = ignore_question(once, "g_1", "s_0", "Clear the session too?", now_ms=10)
    assert (twice.groups[0].steps[0].questions, twice.groups[0].status, twice.groups[0].updated_at) == ([], "idle", 10)


def test_a_question_set_aside_on_an_older_step_leaves_the_latest_one_waiting():
    board = _asking(["An older one?"], ["Which fix?"])

    out = ignore_question(board, "g_1", "s_0", "An older one?", now_ms=9)

    assert [s.questions for s in out.groups[0].steps] == [[], ["Which fix?"]]
    assert out.groups[0].status == "needs_you"


def test_a_question_the_step_no_longer_lists_changes_nothing():
    board = _asking(["Which fix?"])

    assert ignore_question(board, "g_1", "s_0", "Gone already?", now_ms=9) is board


@pytest.mark.parametrize(("group", "step"), [("g_x", "s_0"), ("g_1", "s_x")])
def test_setting_aside_a_question_of_an_unknown_group_or_step_is_a_key_error(group, step):
    with pytest.raises(KeyError):
        ignore_question(_asking(["Which fix?"]), group, step, "Which fix?", now_ms=9)


def test_a_question_asked_twice_is_set_aside_only_on_the_step_named():
    board = _asking(["Which fix?"], ["Which fix?"])

    out = ignore_question(board, "g_1", "s_0", "Which fix?", now_ms=9)

    assert [s.questions for s in out.groups[0].steps] == [[], ["Which fix?"]]
    assert out.groups[0].status == "needs_you"


def _two_matters() -> Board:
    """g_1 placed the subagent run, g_2 the graph run; each is its own matter."""
    fix = _one_group().groups[0]
    release = TaskGroup(
        "g_2",
        "Release notes",
        "Drafting the notes",
        "running",
        1,
        1,
        [
            ProgressStep(
                "s_9", "T0", None, "Sent a review", "Reviewing.", [TaskLink("dag", DAG.handle[4:], DAG.summary)]
            )
        ],
    )
    return Board([fix, release], [])


def test_a_delegated_result_belongs_to_the_group_whose_step_placed_its_run():
    board = _two_matters()

    assert owning_groups(board, [SPAWN.handle], []) == ["g_1"]
    assert owning_groups(board, [DAG.handle], []) == ["g_2"]
    assert owning_groups(board, ["spawn:" + DAG.handle[4:]], []) == [], "a handle is its kind and its id"
    assert owning_groups(board, ["spawn:never_placed"], []) == [], "a run still unassigned names no group"


def test_a_moved_on_group_belongs_to_the_turn_while_the_board_holds_it():
    board = _two_matters()

    assert owning_groups(board, [], ["g_2"]) == ["g_2"]
    assert owning_groups(board, [], ["g_gone"]) == []
    assert owning_groups(board, [DAG.handle], ["g_1"]) == ["g_1", "g_2"], "the board's order, each once"


def test_the_board_round_trips_through_sqlite(tmp_path):
    board = _one_group(status="needs_you")
    save_board(tmp_path, board)
    assert (tmp_path / BOARD_DB_FILENAME).is_file()
    assert not (tmp_path / LEGACY_BOARD_FILENAME).exists()
    assert board_to_dict(load_board(tmp_path), revisions=True) == board_to_dict(board, revisions=True)
    assert load_board_with_seq(tmp_path)[1] == 1


def test_a_legacy_board_reads_and_starts_at_seq_zero(tmp_path):
    board = _one_group(status="needs_you")
    _write_legacy(tmp_path, board)
    assert board_to_dict(load_board(tmp_path), revisions=True) == board_to_dict(board, revisions=True)
    assert load_board_with_seq(tmp_path)[1] == 0
    assert not (tmp_path / BOARD_DB_FILENAME).exists()


def test_the_first_write_imports_the_legacy_board_and_bumps_once(tmp_path):
    before = _one_group(status="needs_you")
    _write_legacy(tmp_path, before)
    gid = before.groups[0].id
    after = copy.deepcopy(before)
    after.groups[0].title = "Renamed"
    after.groups[0].updated_at = 20
    result = save_board(tmp_path, after, previous=before)
    assert result == WriteResult(1, (gid,), (), False, store.load_board_snapshot(tmp_path)[2])
    assert result.board_epoch
    assert (tmp_path / LEGACY_BOARD_FILENAME).is_file()  # the snapshot stays
    assert load_board(tmp_path).groups[0].title == "Renamed"
    assert load_board_with_seq(tmp_path)[1] == 1


def test_the_migration_write_does_not_resurrect_a_group_the_new_board_dropped(tmp_path):
    legacy = _two_groups()
    _write_legacy(tmp_path, legacy)
    kept = Board([legacy.groups[1]], [])
    result = save_board(tmp_path, kept, previous=legacy)
    assert result.removed == ("g_a",)
    assert [group.id for group in load_board(tmp_path).groups] == ["g_b"]


def test_first_delta_write_preserves_a_reader_change_committed_during_migration(tmp_path, monkeypatch):
    legacy = _two_groups()
    _write_legacy(tmp_path, legacy)
    updated = copy.deepcopy(legacy)
    updated.groups[1].summary = "New summary"
    open_writer = store._open_writer

    def open_after_reader(directory):
        monkeypatch.setattr(store, "_open_writer", open_writer)
        assert store.set_group_status(directory, "g_a", "completed", now_ms=20).change_seq == 1
        return open_writer(directory)

    monkeypatch.setattr(store, "_open_writer", open_after_reader)
    result = save_board(tmp_path, updated, previous=legacy)

    assert result.change_seq == 2
    assert result.upserted == ("g_b",)
    first, second = load_board(tmp_path).groups
    assert first.status == "completed"
    assert second.summary == "New summary"


def test_save_board_with_previous_rewrites_only_changed_groups(tmp_path):
    two = _two_groups()  # helper: one board with g_a and g_b
    save_board(tmp_path, two)
    with sqlite3.connect(tmp_path / BOARD_DB_FILENAME) as conn:
        conn.execute("UPDATE grp SET title = 'canary' WHERE id = 'g_a'")
    after = copy.deepcopy(two)
    after.groups[1].updated_at = 30
    after.groups[1].steps.append(ProgressStep("s_new", "T2", None, "later", "more", [], []))
    result = save_board(tmp_path, after, previous=two)
    assert result.upserted == ("g_b",)
    assert load_board(tmp_path).groups[0].title == "canary"  # untouched row survived
    assert load_board(tmp_path).groups[1].steps[-1].id == "s_new"


def test_a_restored_updated_at_does_not_hide_an_undo(tmp_path):
    before = _one_group(status="needs_you")
    save_board(tmp_path, before)  # first write; seq == 1
    gid = before.groups[0].id
    with sqlite3.connect(tmp_path / BOARD_DB_FILENAME) as conn:
        conn.execute("UPDATE grp SET title = 'canary' WHERE id = ?", (gid,))
    with_revision = copy.deepcopy(before)
    with_revision.groups[0].revisions.append(GroupRevision("T1", {"title": "x"}, {"title": "y"}))
    # `previous` is the board WITH the revision; `before` is the restored one. The two
    # have the same updated_at and step ids, so only the revision count marks the change.
    result = save_board(tmp_path, before, previous=with_revision)
    assert result.upserted == (gid,)
    assert load_board(tmp_path).groups[0].title == "Fix bug A"  # the canary was rewritten


def test_reset_board_removes_the_database_and_sidecars(tmp_path):
    save_board(tmp_path, _one_group())
    reset_board(tmp_path)
    assert not (tmp_path / BOARD_DB_FILENAME).exists()
    assert not (tmp_path / f"{BOARD_DB_FILENAME}-wal").exists()
    assert not (tmp_path / f"{BOARD_DB_FILENAME}-shm").exists()


def test_copy_board_copies_a_database_that_is_open(tmp_path):
    src, dst = tmp_path / "src", tmp_path / "dst"
    save_board(src, _one_group())
    conn = sqlite3.connect(src / BOARD_DB_FILENAME)  # a reader holding it open
    try:
        copy_board(src, dst)
    finally:
        conn.close()
    assert board_to_dict(load_board(dst), revisions=True) == board_to_dict(load_board(src), revisions=True)


def test_a_reader_never_creates_the_database(tmp_path):
    assert store.load_board(tmp_path).groups == []
    assert not (tmp_path / BOARD_DB_FILENAME).exists()


@pytest.mark.parametrize("with_wal", [False, True])
def test_a_read_only_archive_is_read_and_copied_without_its_wal_index(tmp_path, monkeypatch, with_wal):
    archive = tmp_path / "archive"
    archive.mkdir()
    source = tmp_path / "live"
    db = archive / BOARD_DB_FILENAME
    board = Board([TaskGroup("g1", "Title", "Summary", "idle", 1, 2)], [])
    save_board(source, board)
    live_db = source / BOARD_DB_FILENAME
    with closing(sqlite3.connect(live_db)) as writer:
        if with_wal:
            writer.execute("UPDATE grp SET status = 'completed'")
            writer.commit()
            board.groups[0].status = "completed"
            name = f"{BOARD_DB_FILENAME}-wal"
            shutil.copyfile(source / name, archive / name)
        shutil.copyfile(live_db, db)

    real_connect = store._connect_ro

    def connect_readonly(path):
        if path == db:
            error = sqlite3.OperationalError("attempt to write a readonly database")
            error.sqlite_errorcode = sqlite3.SQLITE_READONLY_DIRECTORY
            raise error
        return real_connect(path)

    monkeypatch.setattr(store, "_connect_ro", connect_readonly)
    assert load_board(archive) == board
    assert store.load_group(archive, "g1") == board.groups[0]
    assert store.scan_board(archive).groups[0].status == board.groups[0].status
    assert store.read_change_seq(archive) == 1
    store.copy_board(archive, tmp_path / "fork")
    assert load_board(tmp_path / "fork") == board
    assert not (archive / f"{BOARD_DB_FILENAME}-shm").exists()


def test_a_read_holds_one_snapshot_while_a_write_lands(tmp_path, monkeypatch):
    board = _one_group(status="needs_you")
    save_board(tmp_path, board)
    fired = {"done": False}
    real_connect = store._connect_ro

    class Hooked:
        """A read connection that lands one committed write mid-read."""

        def __init__(self, connection):
            self.connection = connection

        def execute(self, sql, *args, **kwargs):
            cursor = self.connection.execute(sql, *args, **kwargs)
            if not fired["done"] and sql.startswith("SELECT k, v FROM meta"):
                fired["done"] = True
                save_board(tmp_path, Board([], []))
            return cursor

        def close(self):
            self.connection.close()

    monkeypatch.setattr(store, "_connect_ro", lambda path: Hooked(real_connect(path)))

    loaded, change_seq = load_board_with_seq(tmp_path)

    assert fired["done"]
    assert board_to_dict(loaded, revisions=True) == board_to_dict(board, revisions=True)
    assert change_seq == 1, "the seq belongs to the snapshot the rows came from"


def test_ignore_question_rows_match_the_pure_function(tmp_path):
    board = _one_group(status="needs_you")
    save_board(tmp_path, board)
    gid, sid = board.groups[0].id, board.groups[0].steps[0].id
    expected = ignore_question(copy.deepcopy(board), gid, sid, "Which fix should I apply?", now_ms=99)
    result = store.ignore_question(tmp_path, gid, sid, "Which fix should I apply?", now_ms=99)
    assert result.upserted == (gid,)
    assert board_to_dict(load_board(tmp_path)) == board_to_dict(expected)


def test_ignoring_the_last_question_puts_the_group_idle(tmp_path):
    board = _one_group(status="needs_you")
    save_board(tmp_path, board)
    gid, sid = board.groups[0].id, board.groups[0].steps[0].id
    expected = ignore_question(copy.deepcopy(board), gid, sid, ASKED[0], now_ms=10)
    expected = ignore_question(expected, gid, sid, ASKED[1], now_ms=11)

    store.ignore_question(tmp_path, gid, sid, ASKED[0], now_ms=10)
    result = store.ignore_question(tmp_path, gid, sid, ASKED[1], now_ms=11)

    assert result.upserted == (gid,)
    assert board_to_dict(load_board(tmp_path)) == board_to_dict(expected)
    group = load_board(tmp_path).groups[0]
    assert (group.status, group.steps[0].questions, group.updated_at) == ("idle", [], 11)


def test_set_group_status_rows_match_the_pure_function(tmp_path):
    board = _one_group()
    save_board(tmp_path, board)
    gid = board.groups[0].id
    expected = set_group_status(copy.deepcopy(board), gid, "completed", now_ms=9)

    result = store.set_group_status(tmp_path, gid, "completed", now_ms=9)

    assert result.upserted == (gid,)
    assert board_to_dict(load_board(tmp_path)) == board_to_dict(expected)


def test_set_group_status_refuses_a_status_the_reader_never_sets(tmp_path):
    board = _one_group()
    save_board(tmp_path, board)
    gid = board.groups[0].id

    with pytest.raises(ValueError):
        store.set_group_status(tmp_path, gid, "running", now_ms=9)

    assert load_board_with_seq(tmp_path)[1] == 1
    assert load_board(tmp_path).groups[0].status == "idle"


def test_an_unknown_group_or_step_raises_key_error(tmp_path):
    board = _one_group(status="needs_you")
    save_board(tmp_path, board)
    gid, sid = board.groups[0].id, board.groups[0].steps[0].id
    before = board_to_dict(load_board(tmp_path))

    with pytest.raises(KeyError):
        store.ignore_question(tmp_path, "g_x", sid, ASKED[0], now_ms=9)
    with pytest.raises(KeyError):
        store.ignore_question(tmp_path, gid, "s_x", ASKED[0], now_ms=9)
    with pytest.raises(KeyError):
        store.set_group_status(tmp_path, "g_x", "completed", now_ms=9)

    assert board_to_dict(load_board(tmp_path)) == before
    assert load_board_with_seq(tmp_path)[1] == 1


def test_a_no_op_ignore_keeps_the_change_seq(tmp_path):
    board = _one_group(status="needs_you")
    save_board(tmp_path, board)
    gid, sid = board.groups[0].id, board.groups[0].steps[0].id

    result = store.ignore_question(tmp_path, gid, sid, "Gone already?", now_ms=9)

    assert result == WriteResult(1, (), (), False, store.load_board_snapshot(tmp_path)[2])
    loaded, change_seq = load_board_with_seq(tmp_path)
    assert change_seq == 1
    assert board_to_dict(loaded) == board_to_dict(board)


def test_a_no_op_ignore_imports_a_legacy_board_without_a_bump(tmp_path):
    board = _one_group(status="needs_you")
    _write_legacy(tmp_path, board)
    gid, sid = board.groups[0].id, board.groups[0].steps[0].id

    result = store.ignore_question(tmp_path, gid, sid, "Gone already?", now_ms=9)

    assert result == WriteResult(0, (), (), False, store.load_board_snapshot(tmp_path)[2])
    assert (tmp_path / BOARD_DB_FILENAME).is_file()
    assert load_board_with_seq(tmp_path) == (board, 0)


def test_load_group_reads_one_group(tmp_path):
    board = _two_groups()
    save_board(tmp_path, board)

    assert store.load_group(tmp_path, "g_a") == load_board(tmp_path).groups[0]
    assert store.load_group(tmp_path, "g_b") == load_board(tmp_path).groups[1]
    assert store.load_group(tmp_path, "g_x") is None


def test_scan_board_matches_a_whole_load(tmp_path):
    board = _one_group(status="needs_you")
    save_board(tmp_path, board)
    summary = store.scan_board(tmp_path)
    assert [(g.id, g.title, g.status, g.events) for g in summary.groups] == [
        (g.id, g.title, g.status, len(g.steps)) for g in board.groups
    ]
    assert [(g.summary, g.created_at, g.updated_at) for g in summary.groups] == [
        (g.summary, g.created_at, g.updated_at) for g in board.groups
    ]
    assert {link for g in summary.groups for link in g.links} == {
        (t.kind, t.id) for g in board.groups for s in g.steps for t in s.tasks
    }
    assert summary.dag_runs == tuple(
        sorted({t.id for g in board.groups for s in g.steps for t in s.tasks if t.kind == "dag"})
    )


def test_scan_board_holds_one_snapshot_while_a_write_lands(tmp_path, monkeypatch):
    board = _two_groups()
    save_board(tmp_path, board)
    fired = {"done": False}
    real_connect = store._connect_ro

    class Hooked:
        """A read connection that lands one committed write mid-scan."""

        def __init__(self, connection):
            self.connection = connection

        def execute(self, sql, *args, **kwargs):
            cursor = self.connection.execute(sql, *args, **kwargs)
            if not fired["done"] and sql.startswith("SELECT id, title, summary, status"):
                fired["done"] = True
                save_board(tmp_path, Board([], []))
            return cursor

        def close(self):
            self.connection.close()

    monkeypatch.setattr(store, "_connect_ro", lambda path: Hooked(real_connect(path)))

    summary = store.scan_board(tmp_path)

    assert fired["done"]
    assert [(g.id, g.events, g.links) for g in summary.groups] == [
        (g.id, len(g.steps), tuple((t.kind, t.id) for s in g.steps for t in s.tasks)) for g in board.groups
    ]


def test_scan_board_reads_a_legacy_session(tmp_path):
    board = _two_matters()
    legacy, database = tmp_path / "legacy", tmp_path / "database"
    legacy.mkdir()
    database.mkdir()
    _write_legacy(legacy, board)
    save_board(database, board)

    assert store.scan_board(legacy) == store.scan_board(database)
    assert store.scan_board(legacy).dag_runs == (DAG.handle[4:],)
    assert not (legacy / BOARD_DB_FILENAME).exists()


def test_reader_verbs_never_create_the_database(tmp_path):
    assert store.scan_board(tmp_path) is None
    assert store.load_group(tmp_path, "g_1") is None
    assert store.board_stamp(tmp_path) == ("none", 0)
    assert not (tmp_path / BOARD_DB_FILENAME).exists()


def test_board_stamp_reads_the_database_seq_or_the_legacy_mtime(tmp_path):
    board = _one_group()
    _write_legacy(tmp_path, board)
    mtime = (tmp_path / LEGACY_BOARD_FILENAME).stat().st_mtime_ns

    assert store.board_stamp(tmp_path) == ("json", mtime)

    save_board(tmp_path, board)

    assert store.board_stamp(tmp_path) == (f"db:{store.load_board_snapshot(tmp_path)[2]}", 1)


def _first_writers(session_dir, board, *, previous=None):
    """Two writers that start together, as two hosts opening a board for the first time."""
    barrier = threading.Barrier(2)
    results, errors = [], []

    def write():
        try:
            barrier.wait()
            results.append(save_board(session_dir, board, previous=previous))
        except BaseException as exc:  # noqa: BLE001 - the test reports what escaped
            errors.append(exc)

    threads = [threading.Thread(target=write) for _ in range(2)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    return results, errors


def test_two_first_writers_share_one_schema(tmp_path):
    board = _two_groups()

    results, errors = _first_writers(tmp_path, board)

    assert errors == []
    assert sorted(result.change_seq for result in results) == [1, 2]
    assert board_to_dict(load_board(tmp_path), revisions=True) == board_to_dict(board, revisions=True)


def test_two_first_writers_import_one_legacy_board(tmp_path):
    board = _two_groups()
    _write_legacy(tmp_path, board)

    results, errors = _first_writers(tmp_path, board, previous=board)

    assert errors == []
    assert sorted(result.change_seq for result in results) == [1, 2]
    assert board_to_dict(load_board(tmp_path), revisions=True) == board_to_dict(board, revisions=True)


def test_a_read_or_copy_during_the_legacy_import_uses_the_legacy_board(tmp_path, monkeypatch):
    board = _two_groups()
    _write_legacy(tmp_path, board)
    inside, release = threading.Event(), threading.Event()
    real_insert = store._insert_board

    def held(connection, held_board):
        inside.set()
        assert release.wait(10)
        return real_insert(connection, held_board)

    monkeypatch.setattr(store, "_insert_board", held)
    errors = []

    def write():
        try:
            save_board(tmp_path, board, previous=board)
        except BaseException as exc:  # noqa: BLE001 - the test reports what escaped
            errors.append(exc)

    writer = threading.Thread(target=write)
    writer.start()
    child = tmp_path / "child"
    try:
        assert inside.wait(10)
        during, seq = load_board_with_seq(tmp_path)
        copy_board(tmp_path, child)
    finally:
        release.set()
        writer.join()

    assert errors == []
    assert seq == 0
    assert board_to_dict(during, revisions=True) == board_to_dict(board, revisions=True)
    assert board_to_dict(load_board(child), revisions=True) == board_to_dict(board, revisions=True)
    stored, stored_seq = load_board_with_seq(tmp_path)
    assert board_to_dict(stored, revisions=True) == board_to_dict(board, revisions=True)
    assert stored_seq == 1


def test_a_legacy_board_that_cannot_be_read_refuses_the_first_write(tmp_path, monkeypatch):
    board = _two_groups()
    _write_legacy(tmp_path, board)
    legacy = tmp_path / LEGACY_BOARD_FILENAME
    real_read = store.files.read_text

    def denied(path):
        if path == legacy:
            raise PermissionError(13, "Access is denied", str(path))
        return real_read(path)

    monkeypatch.setattr(store.files, "read_text", denied)
    with pytest.raises(OSError, match="could not be read"):
        save_board(tmp_path, board)
    assert legacy.is_file(), "the legacy board is left where it is"

    monkeypatch.setattr(store.files, "read_text", real_read)
    child = tmp_path / "child"
    copy_board(tmp_path, child)
    assert (child / LEGACY_BOARD_FILENAME).read_bytes() == legacy.read_bytes()
    save_board(tmp_path, board)
    assert board_to_dict(load_board(tmp_path), revisions=True) == board_to_dict(board, revisions=True)


def test_readonly_uri_moves_a_unc_authority_into_the_path():
    uri = "file://fileserver/share/raven/sessions/grp/chat/task_board.sqlite"

    assert store._readonly_uri(uri) == "file:////fileserver/share/raven/sessions/grp/chat/task_board.sqlite"


def test_readonly_uri_normalizes_the_windows_unc_as_uri_form():
    uri = PureWindowsPath(r"\\fileserver\share\raven\sessions\grp\chat\task_board.sqlite").as_uri()

    assert uri == "file://fileserver/share/raven/sessions/grp/chat/task_board.sqlite"
    assert store._readonly_uri(uri) == "file:////fileserver/share/raven/sessions/grp/chat/task_board.sqlite"


def test_readonly_uri_moves_a_localhost_authority_into_the_path():
    assert store._readonly_uri("file://localhost/C%24/Users/x") == "file:////localhost/C%24/Users/x"


def test_readonly_uri_leaves_local_uris_and_percent_encoding_alone():
    uris = (
        "file:///C:/Users/x",
        "file:///tmp/x",
        "file:///tmp/a%20space%23hash",
        "file:///tmp/a%25percent",
    )

    assert [store._readonly_uri(uri) for uri in uris] == list(uris)


def test_a_normalized_local_uri_opens_a_real_board_read_only(tmp_path):
    save_board(tmp_path, _one_group())
    db = (tmp_path / BOARD_DB_FILENAME).resolve()
    uri = store._readonly_uri(db.as_uri())

    assert uri == db.as_uri()
    connection = sqlite3.connect(f"{uri}?mode=ro", uri=True)
    try:
        row = connection.execute("SELECT v FROM meta WHERE k = 'change_seq'").fetchone()
    finally:
        connection.close()
    assert row == ("1",)


@pytest.mark.skipif(sys.platform == "win32", reason="POSIX aliases a leading double slash to one slash")
def test_connect_ro_normalizes_before_opening(tmp_path, monkeypatch):
    save_board(tmp_path, _one_group())
    db = (tmp_path / BOARD_DB_FILENAME).resolve()
    real_as_uri = Path.as_uri

    def unc_as_uri(self):
        if self == db:
            return "file://" + str(db).lstrip("/")
        return real_as_uri(self)

    monkeypatch.setattr(Path, "as_uri", unc_as_uri)
    connection = store._connect_ro(db)
    try:
        row = connection.execute("SELECT v FROM meta WHERE k = 'change_seq'").fetchone()
    finally:
        connection.close()

    assert row["v"] == "1"


@pytest.mark.skipif(sys.platform == "win32", reason="POSIX aliases a leading double slash to one slash")
def test_a_four_slash_uri_opens_a_real_board_read_only(tmp_path):
    save_board(tmp_path, _one_group())
    db = (tmp_path / BOARD_DB_FILENAME).resolve()
    four_slash = "file://" + db.as_uri()[len("file:///") :]
    uri = store._readonly_uri(four_slash)

    assert uri == "file:////" + db.as_uri()[len("file:///") :]
    connection = sqlite3.connect(f"{uri}?mode=ro", uri=True)
    try:
        row = connection.execute("SELECT v FROM meta WHERE k = 'change_seq'").fetchone()
    finally:
        connection.close()
    assert row == ("1",)


@pytest.mark.skipif(sys.platform != "win32", reason="UNC shares are Windows-only")
def test_a_unc_session_board_reads_and_copies(tmp_path):
    unc_root = Path(r"\\localhost\C$")
    if not unc_root.is_dir():
        pytest.skip("no UNC share is available")
    with tempfile.TemporaryDirectory(dir=unc_root) as raw:
        session = Path(raw)
        assert session.drive.startswith("\\\\")
        uri = store._readonly_uri((session / BOARD_DB_FILENAME).resolve().as_uri())
        assert uri.startswith("file:////")
        board = _two_groups()
        save_board(session, board)
        assert store.read_change_seq(session) == 1
        loaded, seq = load_board_with_seq(session)
        assert seq == 1
        assert board_to_dict(loaded, revisions=True) == board_to_dict(board, revisions=True)
        assert store.scan_board(session) is not None
        assert store.load_group(session, board.groups[0].id) == loaded.groups[0]
        copy_board(session, tmp_path / "copy")
        assert board_to_dict(load_board(tmp_path / "copy"), revisions=True) == board_to_dict(board, revisions=True)


def test_a_failed_first_write_leaves_an_uninitialized_database_and_keeps_legacy_stamp(tmp_path, monkeypatch):
    board = _two_groups()
    _write_legacy(tmp_path, board)
    legacy = tmp_path / LEGACY_BOARD_FILENAME
    mtime = legacy.stat().st_mtime_ns
    real_read = store.files.read_text

    def denied(path):
        if path == legacy:
            raise PermissionError(13, "Access is denied", str(path))
        return real_read(path)

    monkeypatch.setattr(store.files, "read_text", denied)
    with pytest.raises(OSError, match="could not be read"):
        save_board(tmp_path, board)

    assert (tmp_path / BOARD_DB_FILENAME).is_file()
    assert store.board_stamp(tmp_path) == ("json", mtime)


def test_a_read_error_on_an_initialized_database_does_not_fall_back_to_legacy_json(tmp_path, monkeypatch):
    legacy = _one_group()
    _write_legacy(tmp_path, legacy)
    updated = copy.deepcopy(legacy)
    updated.groups[0].title = "Migrated"
    save_board(tmp_path, updated, previous=legacy)

    def locked(_path):
        raise sqlite3.OperationalError("database is locked")

    monkeypatch.setattr(store, "_connect_ro", locked)

    with pytest.raises(OSError, match="could not be read"):
        load_board_with_seq(tmp_path)
    with pytest.raises(OSError, match="could not be read"):
        store.load_group(tmp_path, updated.groups[0].id)
    with pytest.raises(OSError, match="could not be read"):
        store.scan_board(tmp_path)


def test_save_board_without_previous_reports_removed_groups(tmp_path):
    two = _two_groups()
    save_board(tmp_path, two)

    result = save_board(tmp_path, Board([two.groups[1]], []))

    assert result.removed == ("g_a",)
    assert result.upserted == ("g_b",)
    assert [group.id for group in load_board(tmp_path).groups] == ["g_b"]


def test_dirty_detects_same_length_revision_content_change(tmp_path):
    before = _one_group()
    before.groups[0].revisions = [GroupRevision("T1", {"title": "old"}, {"title": "a"})]
    save_board(tmp_path, before)

    after = copy.deepcopy(before)
    after.groups[0].revisions = [GroupRevision("T1", {"title": "old"}, {"title": "b"})]
    result = save_board(tmp_path, after, previous=before)

    assert result.upserted == (before.groups[0].id,)
    assert load_board(tmp_path).groups[0].revisions == after.groups[0].revisions


def _rich_group() -> TaskGroup:
    """One group carrying a value in every field of every dataclass a write compares."""
    return TaskGroup(
        "g_1",
        "Fix the blank page",
        "Where the matter stands",
        "needs_you",
        1000,
        2000,
        steps=[
            ProgressStep(
                "s_1",
                "T1",
                "turn-1",
                "Found it",
                "What this step moved",
                [TaskLink("spawn", "n_1", "the run it placed")],
                ["Which fix?"],
            ),
            ProgressStep("s_2", "T2", None, "Also this", "And this", [], []),
        ],
        revisions=[GroupRevision("T0", {"title": "old"}, {"title": "new"}, {"s_0": (["a"], ["b"])})],
    )


def _mutations(group: TaskGroup) -> dict[str, Callable[[TaskGroup], None]]:
    """One change per field of every dataclass the write compares, keyed by where it lands.

    Read off ``dataclasses.fields`` rather than listed by hand: a field added to
    one of these dataclasses later has to be named here, or this test stops
    covering it and says so.
    """
    step = group.steps[0]
    link = step.tasks[0]
    revision = group.revisions[0]
    return {
        "group.id": lambda g: setattr(g, "id", "g_renamed"),
        "group.title": lambda g: setattr(g, "title", "another title"),
        "group.summary": lambda g: setattr(g, "summary", "another summary"),
        "group.status": lambda g: setattr(g, "status", "completed"),
        "group.created_at": lambda g: setattr(g, "created_at", 1),
        "group.updated_at": lambda g: setattr(g, "updated_at", 1),
        "group.steps": lambda g: g.steps.pop(),
        "group.revisions": lambda g: g.revisions.clear(),
        "step.id": lambda g: setattr(g.steps[0], "id", "s_renamed"),
        "step.turn_at": lambda g: setattr(g.steps[0], "turn_at", "T9"),
        "step.turn_id": lambda g: setattr(g.steps[0], "turn_id", "turn-9"),
        "step.title": lambda g: setattr(g.steps[0], "title", "another step title"),
        "step.summary": lambda g: setattr(g.steps[0], "summary", "another step summary"),
        "step.tasks": lambda g: g.steps[0].tasks.append(TaskLink("dag", "run_1", "another link")),
        "step.questions": lambda g: g.steps[0].questions.append("And this one?"),
        "link.kind": lambda g: setattr(g.steps[0].tasks[0], "kind", "dag"),
        "link.id": lambda g: setattr(g.steps[0].tasks[0], "id", "n_9"),
        "link.summary": lambda g: setattr(g.steps[0].tasks[0], "summary", "another link summary"),
        "revision.turn_at": lambda g: setattr(g.revisions[0], "turn_at", "T9"),
        "revision.before": lambda g: setattr(g.revisions[0], "before", {"title": "other"}),
        "revision.after": lambda g: setattr(g.revisions[0], "after", {"title": "other"}),
        "revision.questions": lambda g: setattr(g.revisions[0], "questions", {"s_0": (["x"], ["y"])}),
    }


def _covered_fields() -> set[str]:
    """Every field name the mutations above touch, as ``<class>.<field>``."""
    return {
        f"{cls.__name__}.{field.name}"
        for cls in (TaskGroup, ProgressStep, TaskLink, GroupRevision)
        for field in dataclasses.fields(cls)
    }


def test_dirty_names_every_field_of_every_dataclass_it_compares():
    """A field no mutation names would be a field this test cannot see change.

    ``_dirty`` decides which groups a write rewrites, so a field it stops
    comparing is a field whose change silently stays off disk.
    """
    named = {
        key.replace("group.", "TaskGroup.")
        .replace("step.", "ProgressStep.")
        .replace("link.", "TaskLink.")
        .replace("revision.", "GroupRevision.")
        for key in _mutations(_rich_group())
    }
    # `steps` and `revisions` are named as the lists they are, and `tasks` and
    # `questions` likewise; the fields inside them are the per-element ones.
    named -= {"TaskGroup.steps", "TaskGroup.revisions", "ProgressStep.tasks", "ProgressStep.questions"}
    named |= {"TaskGroup.steps", "TaskGroup.revisions", "ProgressStep.tasks", "ProgressStep.questions"}

    assert named == _covered_fields()


def test_dirty_is_true_for_a_change_to_any_single_field():
    for where, mutate in _mutations(_rich_group()).items():
        before = _rich_group()
        after = copy.deepcopy(before)
        mutate(after)
        assert store._dirty(after, before), f"a change to {where} went unnoticed"


def test_dirty_is_false_for_a_group_that_is_equal_but_not_the_same_object():
    before = _rich_group()
    after = copy.deepcopy(before)

    assert after is not before
    assert after == before
    assert not store._dirty(after, before)


def test_set_group_status_and_ignore_question_with_group_read_within_one_transaction(tmp_path):
    board = _one_group(status="needs_you")
    save_board(tmp_path, board)
    gid, sid = board.groups[0].id, board.groups[0].steps[0].id

    ignore_res, ignored_group = store.ignore_question_with_group(tmp_path, gid, sid, ASKED[0], now_ms=10)
    assert ignore_res.upserted == (gid,)
    assert ignored_group is not None
    assert ignored_group.steps[0].questions == [ASKED[1]]

    status_res, updated_group, prior_status = store.set_group_status_with_group(tmp_path, gid, "idle", now_ms=11)
    assert status_res.upserted == (gid,)
    assert prior_status == "needs_you"
    assert updated_group.status == "idle"
    assert updated_group.updated_at == 11


def test_failed_first_write_leaves_the_database_for_another_writer(tmp_path, monkeypatch):
    board = _one_group()
    _write_legacy(tmp_path, board)
    db_path = tmp_path / BOARD_DB_FILENAME
    read_legacy, remove = store._read_legacy, store.files.remove

    def fail_import_once(directory):
        monkeypatch.setattr(store, "_read_legacy", read_legacy)
        return None

    def write_before_unlink(path):
        if path == db_path:
            assert store.set_group_status(tmp_path, "g_1", "completed", now_ms=20).change_seq == 1
        remove(path)

    monkeypatch.setattr(store, "_read_legacy", fail_import_once)
    monkeypatch.setattr(store.files, "remove", write_before_unlink)
    with pytest.raises(OSError, match="could not be read"):
        save_board(tmp_path, board)

    assert db_path.is_file()
    assert load_board_with_seq(tmp_path) == (board, 0)
    assert store.set_group_status(tmp_path, "g_1", "completed", now_ms=20).change_seq == 1
    assert load_board(tmp_path).groups[0].status == "completed"


def test_concurrent_first_writer_lock_failure_does_not_delete_winners_database(tmp_path, monkeypatch):
    legacy = _one_group()
    _write_legacy(tmp_path, legacy)
    db_path = tmp_path / BOARD_DB_FILENAME
    entered = threading.Event()
    release = threading.Event()
    first_connect = threading.Barrier(2)
    seen_threads: set[int] = set()
    real_connect = sqlite3.connect
    real_insert = store._insert_board
    calls = 0

    def synced_connect(database, *args, **kwargs):
        tid = threading.get_ident()
        if str(database) == str(db_path) and tid not in seen_threads:
            seen_threads.add(tid)
            first_connect.wait(5)
        return real_connect(database, *args, **kwargs)

    def held_insert(connection, board):
        nonlocal calls
        calls += 1
        if calls == 1:
            entered.set()
            assert release.wait(10)
        return real_insert(connection, board)

    def short_busy_prepare(connection, directory):
        connection.execute("PRAGMA journal_mode=WAL")
        connection.execute("PRAGMA synchronous=NORMAL")
        connection.execute("PRAGMA busy_timeout=50")
        if store._ready(connection, directory):
            return
        connection.execute("BEGIN IMMEDIATE")
        try:
            if not store._has_schema(connection):
                for statement in store._SCHEMA_STATEMENTS:
                    connection.execute(statement)
                store._set_meta(connection, "schema_version", store.SCHEMA_VERSION)
                store._set_meta(connection, "change_seq", "0")
            store._import_legacy_once(connection, directory)
            connection.commit()
        except BaseException:
            connection.rollback()
            raise

    monkeypatch.setattr(sqlite3, "connect", synced_connect)
    monkeypatch.setattr(store, "_insert_board", held_insert)
    monkeypatch.setattr(store, "_prepare_writer", short_busy_prepare)
    monkeypatch.setattr(store, "_OPEN_ATTEMPTS", 2)
    monkeypatch.setattr(store, "_OPEN_PAUSE_S", 0.01)

    winners: list[WriteResult] = []
    losers: list[BaseException] = []

    def write(target_board):
        try:
            winners.append(save_board(tmp_path, target_board, previous=legacy))
        except BaseException as exc:  # noqa: BLE001 - the test asserts the loser fails
            losers.append(exc)

    first = threading.Thread(target=write, args=(_two_groups(),))
    second = threading.Thread(target=write, args=(_two_groups(),))
    first.start()
    second.start()
    try:
        assert entered.wait(5)
        deadline = 40
        while not losers and deadline > 0:
            deadline -= 1
            threading.Event().wait(0.05)
    finally:
        release.set()
        first.join()
        second.join()

    assert len(winners) == 1
    assert len(losers) == 1 and isinstance(losers[0], OSError)
    assert db_path.is_file()
    loaded, seq = load_board_with_seq(tmp_path)
    assert seq == 1
    assert [group.id for group in loaded.groups] == ["g_a", "g_b"]


def test_damaged_rows_are_left_out_and_the_board_still_reads(tmp_path):
    """A row the board cannot use is left out, as a question or a link of no step
    already is: one damaged row must not freeze the session's board."""
    orphan_dir = tmp_path / "orphan"
    orphan_dir.mkdir()
    save_board(orphan_dir, _one_group())
    with sqlite3.connect(orphan_dir / BOARD_DB_FILENAME) as conn:
        conn.execute(
            "INSERT INTO step (id, group_id, turn_at, turn_id, title, summary, ord)"
            " VALUES ('s_orphan', 'missing', 'T1', NULL, 't', 's', 0)"
        )
    loaded, _seq = load_board_with_seq(orphan_dir)
    assert [s.id for g in loaded.groups for s in g.steps] == [s.id for g in _one_group().groups for s in g.steps]

    version_dir = tmp_path / "bad_version"
    version_dir.mkdir()
    save_board(version_dir, _one_group())
    with sqlite3.connect(version_dir / BOARD_DB_FILENAME) as conn:
        conn.execute("UPDATE meta SET v = 'bad' WHERE k = 'board_version'")
    assert load_board(version_dir).version == 1

    seq_dir = tmp_path / "bad_seq"
    seq_dir.mkdir()
    save_board(seq_dir, _one_group())
    with sqlite3.connect(seq_dir / BOARD_DB_FILENAME) as conn:
        conn.execute("UPDATE meta SET v = 'abc' WHERE k = 'change_seq'")
    assert load_board_with_seq(seq_dir)[1] == 0
    assert store.read_change_seq(seq_dir) == 0
    stamp = store.board_stamp(seq_dir)
    assert stamp[0].startswith("db") and stamp[1] == 0

    rev_dir = tmp_path / "bad_rev"
    rev_dir.mkdir()
    board = _one_group()
    save_board(rev_dir, board)
    with sqlite3.connect(rev_dir / BOARD_DB_FILENAME) as conn:
        conn.execute(
            "INSERT INTO rev (group_id, turn_at, before, after, questions) VALUES (?, 'T1', '{bad', '{}', '{}')",
            (board.groups[0].id,),
        )
    assert load_board(rev_dir).groups[0].id == board.groups[0].id
    assert store.load_group(rev_dir, board.groups[0].id) is not None


def test_corrupt_db_rebuild_with_previous_preserves_full_board_and_skips_stale_legacy(tmp_path):
    legacy_group = TaskGroup(
        "g_legacy",
        "Old Legacy v1",
        "S",
        "needs_you",
        10,
        100,
        steps=[ProgressStep("s_leg", "T1", None, "step", "sum", [], ["Q1"])],
    )
    legacy = Board([legacy_group], [])
    _write_legacy(tmp_path, legacy)

    evolved = Board(
        [
            TaskGroup(
                "g_legacy",
                "Legacy v2 Edited",
                "S",
                "completed",
                10,
                200,
                steps=[ProgressStep("s_leg", "T1", None, "step", "sum", [], [])],
            ),
            TaskGroup(
                "g_evolved",
                "Evolved Group",
                "S",
                "idle",
                20,
                200,
                steps=[ProgressStep("s_ev", "T2", None, "step", "sum", [], [])],
            ),
        ],
        [],
    )
    save_board(tmp_path, evolved, previous=legacy)

    corrupt_bytes = b"corrupt sqlite bytes"
    (tmp_path / BOARD_DB_FILENAME).write_bytes(corrupt_bytes)

    next_board = Board(
        [
            *evolved.groups,
            TaskGroup(
                "g_new",
                "Brand New",
                "S",
                "idle",
                30,
                300,
                steps=[ProgressStep("s_new", "T3", None, "step", "sum", [], [])],
            ),
        ],
        [],
    )
    result = save_board(tmp_path, next_board, previous=evolved)

    assert result.change_seq == 1
    assert set(result.upserted) == {"g_legacy", "g_evolved", "g_new"}
    assert [p.read_bytes() for p in tmp_path.glob(f"{BOARD_DB_FILENAME}.unreadable-*")] == [corrupt_bytes]
    assert (tmp_path / LEGACY_BOARD_FILENAME).is_file()
    loaded = load_board(tmp_path)
    assert [(g.id, g.title, g.status) for g in loaded.groups] == [
        ("g_legacy", "Legacy v2 Edited", "completed"),
        ("g_evolved", "Evolved Group", "idle"),
        ("g_new", "Brand New", "idle"),
    ]

    # A subsequent targeted write must not re-import the stale legacy JSON.
    store.set_group_status(tmp_path, "g_evolved", "completed", now_ms=400)
    assert [g.id for g in load_board(tmp_path).groups] == ["g_legacy", "g_evolved", "g_new"]


def test_an_unreadable_counter_restarts_under_a_new_identity(tmp_path):
    """A change_seq that is not a number cannot order deltas any more: the next write
    starts it over under a new identity, so every client reads the board whole again."""
    seq_dir = tmp_path / "bad_seq"
    seq_dir.mkdir()
    board = _one_group(status="needs_you")
    gid, sid = board.groups[0].id, board.groups[0].steps[0].id
    written = save_board(seq_dir, board)
    with sqlite3.connect(seq_dir / BOARD_DB_FILENAME) as conn:
        conn.execute("UPDATE meta SET v = 'abc' WHERE k = 'change_seq'")

    healed = save_board(seq_dir, board, previous=board)
    assert healed.change_seq == 1
    assert healed.board_epoch is not None and healed.board_epoch != written.board_epoch
    assert store.set_group_status(seq_dir, gid, "completed", now_ms=200).change_seq == 2
    assert store.ignore_question(seq_dir, gid, sid, ASKED[0], now_ms=200).change_seq == 3

    rev_dir = tmp_path / "bad_rev"
    rev_dir.mkdir()
    save_board(rev_dir, board)
    with sqlite3.connect(rev_dir / BOARD_DB_FILENAME) as conn:
        conn.execute(
            "INSERT INTO rev (group_id, turn_at, before, after, questions) VALUES (?, 'T1', '{bad', '{}', '{}')",
            (gid,),
        )

    assert store.set_group_status(rev_dir, gid, "completed", now_ms=200).change_seq == 2
    assert store.ignore_question(rev_dir, gid, sid, ASKED[0], now_ms=200).change_seq == 3
    with pytest.raises(KeyError):
        store.set_group_status(rev_dir, "missing_group", "completed", now_ms=200)


def test_a_missing_counter_restarts_under_a_new_identity(tmp_path):
    """A change_seq row that is gone cannot order deltas any more: the next write
    starts it over under a new identity, so every client reads the board whole again."""
    board = _one_group(status="needs_you")
    written = save_board(tmp_path, board)
    with closing(sqlite3.connect(tmp_path / BOARD_DB_FILENAME)) as conn:
        conn.execute("DELETE FROM meta WHERE k = 'change_seq'")
        conn.commit()

    healed = save_board(tmp_path, board, previous=board)
    assert healed.change_seq == 1
    assert healed.board_epoch is not None and healed.board_epoch != written.board_epoch


def test_legacy_import_deduplicates_duplicate_ids_and_handles(tmp_path):
    legacy = Board(
        [
            TaskGroup(
                "g_1",
                "First",
                "S",
                "needs_you",
                10,
                100,
                steps=[
                    ProgressStep("s_dup", "T1", None, "First step", "sum", [], ["Q1"]),
                    ProgressStep("s_dup", "T2", None, "Duplicate step", "sum", [], []),
                ],
            ),
            TaskGroup(
                "g_1",
                "Duplicate group",
                "S",
                "idle",
                20,
                200,
                steps=[ProgressStep("s_other", "T3", None, "Other", "sum", [], [])],
            ),
            TaskGroup(
                "g_2",
                "Second",
                "S",
                "idle",
                30,
                300,
                steps=[ProgressStep("s_dup", "T4", None, "Cross-group dup step", "sum", [], [])],
            ),
        ],
        [
            Pending("spawn:x", "first", "T1", None),
            Pending("spawn:x", "second", "T2", None),
        ],
    )
    _write_legacy(tmp_path, legacy)

    result = store.set_group_status(tmp_path, "g_1", "completed", now_ms=500)
    assert result.change_seq == 1
    loaded = load_board(tmp_path)
    assert [(g.id, g.title, [s.id for s in g.steps]) for g in loaded.groups] == [
        ("g_1", "First", ["s_dup"]),
        ("g_2", "Second", []),
    ]
    assert loaded.groups[0].status == "completed"
    assert [(p.handle, p.summary) for p in loaded.unassigned] == [("spawn:x", "first")]


def test_unsupported_schema_version_fails_closed_without_modifying_database(tmp_path):
    board = _one_group(status="needs_you")
    save_board(tmp_path, board)
    db_path = tmp_path / BOARD_DB_FILENAME
    gid, sid = board.groups[0].id, board.groups[0].steps[0].id
    with sqlite3.connect(db_path) as conn:
        conn.execute("UPDATE meta SET v = '99' WHERE k = 'schema_version'")
    before_bytes = db_path.read_bytes()

    assert store.board_stamp(tmp_path) == ("db", 0)
    with pytest.raises(OSError, match="schema_version"):
        load_board(tmp_path)
    with pytest.raises(OSError, match="schema_version"):
        store.load_group(tmp_path, gid)
    with pytest.raises(OSError, match="schema_version"):
        store.scan_board(tmp_path)
    with pytest.raises(OSError, match="schema_version"):
        save_board(tmp_path, board)
    with pytest.raises(OSError, match="schema_version"):
        store.set_group_status(tmp_path, gid, "completed", now_ms=200)
    with pytest.raises(OSError, match="schema_version"):
        store.ignore_question(tmp_path, gid, sid, ASKED[0], now_ms=200)
    with pytest.raises(OSError, match="schema_version"):
        copy_board(tmp_path, tmp_path / "copy")

    assert db_path.read_bytes() == before_bytes
    assert list(tmp_path.glob(f"{BOARD_DB_FILENAME}.unreadable-*")) == []


def test_write_changed_handles_a_step_moving_between_dirty_groups(tmp_path):
    g1 = TaskGroup("g_1", "First", "S", "idle", 10, 100, steps=[ProgressStep("s_move", "T1", None, "t", "s")])
    g2 = TaskGroup("g_2", "Second", "S", "idle", 20, 100, steps=[ProgressStep("s_2", "T2", None, "t", "s")])
    before = Board([g1, g2], [])
    save_board(tmp_path, before)

    g2_after = TaskGroup("g_2", "Second", "S", "idle", 20, 200, steps=[g2.steps[0], g1.steps[0]])
    g1_after = TaskGroup("g_1", "First", "S", "idle", 10, 200, steps=[ProgressStep("s_1_new", "T3", None, "t", "s")])
    after = Board([g2_after, g1_after], [])

    result = save_board(tmp_path, after, previous=before)
    assert set(result.upserted) == {"g_2", "g_1"}
    loaded = load_board(tmp_path)
    by_id = {g.id: [s.id for s in g.steps] for g in loaded.groups}
    assert by_id == {"g_1": ["s_1_new"], "g_2": ["s_2", "s_move"]}


def test_a_legacy_board_reads_deduplicated_so_the_write_after_it_lands(tmp_path):
    """What a caller reads is what the schema can hold: a legacy board with duplicate
    ids loads deduplicated, so the write that follows does not meet a constraint."""
    legacy = Board(
        [
            TaskGroup(
                "g_1",
                "First",
                "S",
                "idle",
                10,
                100,
                steps=[
                    ProgressStep("s_dup", "T1", None, "First step", "sum", [], []),
                    ProgressStep("s_dup", "T2", None, "Duplicate step", "sum", [], []),
                ],
            )
        ],
        [Pending("spawn:x", "first", "T1", None), Pending("spawn:x", "second", "T2", None)],
    )
    _write_legacy(tmp_path, legacy)

    board = load_board(tmp_path)
    assert [s.id for g in board.groups for s in g.steps] == ["s_dup"]
    assert [p.handle for p in board.unassigned] == ["spawn:x"]

    updated = load_board(tmp_path)
    updated.groups[0].steps.append(ProgressStep("s_new", "T3", None, "New step", "sum", [], []))
    result = save_board(tmp_path, updated, previous=board)
    assert result.change_seq == 1
    assert [s.id for g in load_board(tmp_path).groups for s in g.steps] == ["s_dup", "s_new"]


def test_two_set_asides_in_one_millisecond_keep_both_files(tmp_path, monkeypatch):
    class _FrozenClock:
        @staticmethod
        def time() -> float:
            return 1.0

        @staticmethod
        def sleep(_seconds: float) -> None:
            return None

    monkeypatch.setattr(store, "time", _FrozenClock)
    first = b"first damaged database" * 4
    second = b"second damaged database" * 4
    (tmp_path / BOARD_DB_FILENAME).write_bytes(first)
    assert store._set_aside(tmp_path)
    (tmp_path / BOARD_DB_FILENAME).write_bytes(second)
    assert store._set_aside(tmp_path)

    kept = sorted(p.read_bytes() for p in tmp_path.glob(f"{BOARD_DB_FILENAME}.unreadable-*"))
    assert kept == sorted([first, second])


def test_a_partial_schema_is_set_aside_and_the_write_lands(tmp_path):
    """A database holding tables this build cannot complete is not adopted: it is set
    aside, and the write lands on a schema of this build's own."""
    with closing(sqlite3.connect(tmp_path / BOARD_DB_FILENAME)) as conn:
        conn.execute("CREATE TABLE meta (k TEXT PRIMARY KEY, v TEXT NOT NULL)")
        conn.commit()

    assert load_board(tmp_path).groups == []
    result = save_board(tmp_path, _one_group())
    assert result.change_seq == 1
    assert list(tmp_path.glob(f"{BOARD_DB_FILENAME}.unreadable-*"))
    assert load_board(tmp_path).groups[0].title == "Fix bug A"


def test_a_dropped_table_reads_as_uninitialized_and_the_write_rebuilds(tmp_path):
    board = _one_group()
    save_board(tmp_path, board)
    with closing(sqlite3.connect(tmp_path / BOARD_DB_FILENAME)) as conn:
        conn.execute("DROP TABLE unassigned")
        conn.commit()

    assert load_board(tmp_path).groups == []
    save_board(tmp_path, board)
    assert [g.id for g in load_board(tmp_path).groups] == [g.id for g in board.groups]
    assert list(tmp_path.glob(f"{BOARD_DB_FILENAME}.unreadable-*"))


def test_a_stale_previous_falls_back_to_a_full_write(tmp_path):
    """A previous that no longer names what the database holds was read before another
    writer committed: the write replaces the whole board, so what it announces and what
    the database holds agree."""
    save_board(tmp_path, _two_groups())
    stale = load_board(tmp_path)
    other = load_board(tmp_path)
    other.groups.append(TaskGroup("g_c", "Third", "third", "idle", 3, 3))
    save_board(tmp_path, other, previous=stale)

    mine = Board([TaskGroup("g_a", "Renamed", "s", "idle", 1, 9)], [])
    result = save_board(tmp_path, mine, previous=stale)

    assert result.upserted == ("g_a",)
    assert result.removed == ("g_b", "g_c")
    assert [g.id for g in load_board(tmp_path).groups] == ["g_a"]
