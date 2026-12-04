"""Tests for ``raven.agent.window.parts`` -- the window divided.

The parts are what a reader is told when they ask what is filling the context
window, so the split has to be the one the request actually had: the system
prompt is the request's system message, the tool prompt is the schemas sent beside
it, the memory is the recalled segment, the skills are every byte the skill
subsystem put in the prompt (a resident digest, a routed segment, a pull menu,
a skill tool's result), and the conversation is what the rest of the prompt
is.
"""

from __future__ import annotations

import base64

import pytest

from raven.agent.window.parts import (
    ATTACHMENT_NOTES_KEY,
    CONVERSATION,
    FILES,
    MEMORY,
    PARTS,
    SKILLS,
    SYSTEM,
    TOOL_CALLS,
    TOOL_OUTPUT,
    TOOL_PARTS,
    TOOL_PROMPT,
    measure_parts,
)
from raven.context_engine.scratch import TURN_SCRATCH_TAG
from raven.rpc.methods.session import _PART_KEYS
from raven.utils.images import estimate_content_part_tokens
from raven.utils.tokens import estimate_prompt_tokens
from raven.utils.wire import TURN_SCRATCH_PARTS_KEY

# The turn scratch as the assembler builds it: the tag, then the memory and
# the skills, joined. The envelope carries the text it appended.
SCRATCH_TAG = TURN_SCRATCH_TAG
MEMORY_TEXT = "# Memory\n\nthe reader likes short answers"
SKILLS_TEXT = "# Skills\n\nuse the deck engine for a deck"


def test_the_system_prompt_is_the_system_message() -> None:
    parts = measure_parts([{"role": "system", "content": "you are raven, a terminal agent"}])

    assert parts[SYSTEM] > 0
    assert parts[TOOL_PROMPT] == 0
    assert parts[CONVERSATION] == 0
    assert parts[MEMORY] == 0
    assert parts[SKILLS] == 0


def test_the_tool_prompt_is_the_schemas_sent_beside_the_messages() -> None:
    parts = measure_parts(
        [{"role": "user", "content": "hi"}],
        [{"type": "function", "function": {"name": "exec", "description": "run a command"}}],
    )

    assert parts[TOOL_PROMPT] > 0
    assert parts[CONVERSATION] > 0
    assert parts[SYSTEM] == 0


def test_the_conversation_is_the_talk_and_not_the_tool_traffic() -> None:
    """The talk is the words, and the tool's answer is the tool output's."""
    parts = measure_parts(
        [
            {"role": "system", "content": "you are raven"},
            {"role": "user", "content": "hello there"},
            {"role": "assistant", "content": "hi"},
            {"role": "tool", "content": "a tool said something long enough to count"},
        ]
    )

    assert parts[SYSTEM] > 0
    assert parts[CONVERSATION] > 0
    assert parts[TOOL_PROMPT] == 0
    assert parts[TOOL_CALLS] == 0
    # The tool's answer is the tool output's, not the talk's.
    assert parts[TOOL_OUTPUT] > 0


def _envelope(question: str, scratch_parts: list[list[str]]) -> dict:
    """A user row as the assembler and the replay build it: the scratch rides the
    content and each of its parts is recorded beside it."""
    scratch = SCRATCH_TAG + "\n\n" + "\n\n---\n\n".join(text for _, text in scratch_parts)
    return {
        "role": "user",
        "content": f"{question}\n\n{scratch}",
        "_turn_scratch": scratch,
        TURN_SCRATCH_PARTS_KEY: scratch_parts,
    }


def test_the_memory_and_the_skills_are_the_segments_the_turn_scratch_carried() -> None:
    """What the assembler split the scratch into, measured as its own parts."""
    scratch = f"{SCRATCH_TAG}\n\n{MEMORY_TEXT}\n\n---\n\n{SKILLS_TEXT}"
    parts = measure_parts(
        [
            {"role": "system", "content": "you are raven"},
            _envelope("hello there", [["memory", MEMORY_TEXT], ["skills", SKILLS_TEXT]]),
        ],
    )

    assert parts[MEMORY] > 0
    assert parts[SKILLS] > 0
    assert parts[CONVERSATION] > 0
    assert parts[SYSTEM] > 0


def test_scratch_parts_in_history_rows_count_in_their_buckets() -> None:
    """Every row that sent a scratch carries its own parts, so an earlier turn's
    recall is memory and skills, not conversation."""
    rows = [
        _envelope("first question", [["scent", SCENT_TEXT], ["memory", MEMORY_TEXT]]),
        {"role": "assistant", "content": "an answer"},
        _envelope("second question", [["scent", SCENT_TEXT], ["memory", MEMORY_TEXT]]),
    ]
    bare = [
        {**row, "content": row["content"].replace(SCENT_TEXT, "").replace(MEMORY_TEXT, "")}
        if row["role"] == "user"
        else row
        for row in rows
    ]

    parts = measure_parts(rows)

    assert parts[SKILLS] == 2 * estimate_prompt_tokens([{"role": "user", "content": SCENT_TEXT}])
    assert parts[MEMORY] == 2 * estimate_prompt_tokens([{"role": "user", "content": MEMORY_TEXT}])
    assert parts[CONVERSATION] == measure_parts(bare)[CONVERSATION]


def test_an_unknown_part_stays_conversation() -> None:
    """A part whose source maps to no bucket is not cut."""
    note = "# Notes\n\nsome other recalled text"
    parts = measure_parts([_envelope("hello there", [["notes", note]])])

    assert parts[MEMORY] == 0
    assert parts[SKILLS] == 0
    assert parts[CONVERSATION] >= estimate_prompt_tokens([{"role": "user", "content": note}])


def test_each_part_is_counted_once() -> None:
    """The envelope carries its parts and no turn-scoped ``window_parts`` entry:
    the slot's text is counted from the parts alone."""
    messages = [{"role": "system", "content": "you are raven"}, _envelope("hello", [["memory", MEMORY_TEXT]])]

    parts = measure_parts(messages, None, {})

    assert parts[MEMORY] == estimate_prompt_tokens([{"role": "user", "content": MEMORY_TEXT}])
    whole = estimate_prompt_tokens(messages)
    assert abs(sum(parts.values()) - whole) <= 5


def test_the_recalled_text_is_not_counted_twice() -> None:
    """The conversation is what the user said, not the memory and the skills as well."""
    scratch = f"{SCRATCH_TAG}\n\n{MEMORY_TEXT}\n\n---\n\n{SKILLS_TEXT}"
    with_recall = measure_parts(
        [
            {"role": "system", "content": "you are raven"},
            _envelope("hello there", [["memory", MEMORY_TEXT], ["skills", SKILLS_TEXT]]),
        ],
    )
    without_recall = measure_parts(
        [
            {"role": "system", "content": "you are raven"},
            {"role": "user", "content": "hello there"},
        ]
    )

    assert with_recall[CONVERSATION] < without_recall[CONVERSATION] + 30
    assert with_recall[CONVERSATION] < 40


def test_the_recalled_text_is_taken_out_of_the_system_prompt_too() -> None:
    """With ``context.cache.turn_scratch`` off the recalled text rides in the
    system prompt -- and it is still the memory, not the system prompt."""
    parts = measure_parts(
        [{"role": "system", "content": f"you are raven\n\n---\n\n{MEMORY_TEXT}"}],
        None,
        {"memory": MEMORY_TEXT},
    )

    assert parts[MEMORY] > 0
    assert parts[SYSTEM] > 0
    assert parts[CONVERSATION] == 0


def test_the_recalled_text_is_taken_out_of_a_message_sent_as_blocks() -> None:
    """A message carrying a picture is a list of blocks: the recalled text is cut
    out of its text block, the picture is left as it is, and a message with no
    content at all passes through."""
    picture = {"type": "image_url", "image_url": {"url": "data:image/png;base64,AAAA"}}
    with_recall = measure_parts(
        [
            {"role": "user", "content": [{"type": "text", "text": f"look\n\n{MEMORY_TEXT}"}, picture]},
            {"role": "assistant", "content": None},
        ],
        None,
        {"memory": MEMORY_TEXT},
    )
    without_recall = measure_parts(
        [
            {"role": "user", "content": [{"type": "text", "text": "look\n\n"}, picture]},
            {"role": "assistant", "content": None},
        ]
    )

    assert with_recall[MEMORY] > 0
    assert with_recall[CONVERSATION] == without_recall[CONVERSATION]


def test_the_parts_add_up_to_the_prompt() -> None:
    """Each part is measured on its own, so the six top-level rows come to the
    whole within a few tokens -- the estimator's own boundaries, not a hole in
    the account. The Tools row is its three parts' sum, counted once."""
    messages = [
        {"role": "system", "content": "you are raven"},
        {"role": "user", "content": "hello there"},
        {"role": "assistant", "content": "hi"},
    ]
    tools = [{"type": "function", "function": {"name": "exec", "description": "run a command"}}]
    parts = measure_parts(messages, tools, {"memory": MEMORY_TEXT})

    top_level = (
        parts[SYSTEM]
        + sum(parts[part] for part in TOOL_PARTS)
        + parts[CONVERSATION]
        + parts[FILES]
        + parts[MEMORY]
        + parts[SKILLS]
    )
    whole = estimate_prompt_tokens(messages) + estimate_prompt_tokens([], tools)
    assert top_level == sum(parts.values())
    assert abs(top_level - whole) <= 20


def test_the_tools_group_is_the_sum_of_its_three_parts() -> None:
    """The card's Tools row is a sum, not a fourth measurement.

    The schemas, the calls and the answers are returned apart so the card can
    add them; measuring the group here as well would count the same tokens
    twice and the account would stop closing.
    """
    messages = [
        {"role": "system", "content": "you are raven"},
        {"role": "user", "content": "what is in the log?"},
        {"role": "assistant", "content": None, "tool_calls": [TOOL_CALL]},
        TOOL_RESULT,
    ]
    tools = [{"type": "function", "function": {"name": "exec", "description": "run a command"}}]
    parts = measure_parts(messages, tools)

    group = sum(parts[part] for part in TOOL_PARTS)
    assert group == parts[TOOL_PROMPT] + parts[TOOL_CALLS] + parts[TOOL_OUTPUT]
    assert parts[TOOL_PROMPT] > 0
    assert parts[TOOL_CALLS] > 0
    assert parts[TOOL_OUTPUT] > 0
    assert group < sum(parts.values())


def test_an_empty_prompt_has_no_parts() -> None:
    assert measure_parts([]) == {
        SYSTEM: 0,
        TOOL_PROMPT: 0,
        TOOL_CALLS: 0,
        TOOL_OUTPUT: 0,
        CONVERSATION: 0,
        FILES: 0,
        MEMORY: 0,
        SKILLS: 0,
    }


def test_every_part_the_loop_measures_reaches_the_wire() -> None:
    """The breakdown's reader keeps the parts it knows and drops the rest.

    A part the loop measures but the reader does not name never reaches the
    card: the number is measured, stored, and then thrown away on the way
    out. Nothing else would notice, so the two sets are pinned here.
    """
    assert set(PARTS) == set(_PART_KEYS)


# The always-on digest a pull-mode turn carries in its system prompt, and the
# menu the same discovery puts first in the turn scratch.
ACTIVE_SKILLS_TEXT = "# Active Skills\n\n### Skill: deck-engine\n\nBuild a deck from an outline."
SCENT_TEXT = "Possibly relevant skills (matched for: 'deck'):\n- local/deck-engine: build a deck"


def test_the_always_on_digest_is_skill_bytes() -> None:
    """Pull discovery builds no routed segment; the resident digest rides the
    system prompt, and it is skill material rather than the system's own words."""
    messages = [
        {"role": "system", "content": f"you are raven\n\n---\n\n{ACTIVE_SKILLS_TEXT}"},
        {"role": "user", "content": "make a deck"},
    ]
    without = measure_parts(messages)
    parts = measure_parts(messages, None, {"active_skills": ACTIVE_SKILLS_TEXT})

    assert without[SKILLS] == 0
    assert parts[SKILLS] > 0
    assert parts[SYSTEM] < without[SYSTEM]
    assert parts[CONVERSATION] == without[CONVERSATION]


def test_the_pull_menu_is_skill_bytes() -> None:
    """The scent menu is pull discovery's per-turn skill material, so it is the
    skills row's, not the conversation's."""
    messages = [_envelope("make a deck", [["scent", SCENT_TEXT]])]
    without = measure_parts([{**messages[0], TURN_SCRATCH_PARTS_KEY: []}])
    parts = measure_parts(messages)

    assert parts[SKILLS] > 0
    assert parts[CONVERSATION] < without[CONVERSATION]


SKILL_BODY = "### Skill: deck-engine\n\n" + "Build the deck from the outline. " * 40


@pytest.mark.parametrize("tool", ["find_skill", "read_skill", "use_skill"])
def test_a_skill_tool_result_is_skill_bytes(tool: str) -> None:
    """A skill's body reaches the request as an ordinary tool message; read as
    tool output, the cost of a skill would be put on the tool's bill."""
    messages = [
        {"role": "user", "content": "make a deck"},
        {"role": "tool", "tool_call_id": "c1", "name": tool, "content": SKILL_BODY},
    ]
    as_talk = measure_parts([messages[0], {**messages[1], "name": "exec"}])
    parts = measure_parts(messages)

    assert as_talk[SKILLS] == 0
    assert parts[SKILLS] > 0
    assert parts[TOOL_OUTPUT] == 0
    assert as_talk[TOOL_OUTPUT] > 0


def test_a_tool_result_that_is_not_a_skill_stays_conversation() -> None:
    messages = [
        {"role": "user", "content": "make a deck"},
        {"role": "tool", "tool_call_id": "c1", "name": "exec", "content": "a command said this"},
    ]

    assert measure_parts(messages)[SKILLS] == 0


# The tool traffic is two things, and they are counted apart: what the model
# asked for and what the tool answered. The answers are the ones that fill a
# window, so one row for both would say "tools" about a bill nobody can act on.

TOOL_CALL = {
    "id": "call_1",
    "type": "function",
    "function": {"name": "exec", "arguments": '{"command": "cat /var/log/app.log"}'},
}
TOOL_RESULT = {
    "role": "tool",
    "tool_call_id": "call_1",
    "name": "exec",
    "content": "\n".join(f"2026-12-03 10:0{i % 10}:00 worker {i} did the thing it was told to" for i in range(80)),
}


def test_a_tool_call_and_its_output_are_counted_apart() -> None:
    """One call and one long answer: two numbers, and each is its own."""
    messages = [
        {"role": "user", "content": "what is in the log?"},
        {"role": "assistant", "content": None, "tool_calls": [TOOL_CALL]},
        TOOL_RESULT,
    ]
    parts = measure_parts(messages)

    assert parts[TOOL_CALLS] == estimate_prompt_tokens([{"role": "assistant", "tool_calls": [TOOL_CALL]}])
    assert parts[TOOL_OUTPUT] == estimate_prompt_tokens([TOOL_RESULT])
    assert parts[TOOL_CALLS] > 0
    assert parts[TOOL_OUTPUT] > 0


def test_the_tool_output_is_the_bigger_half_of_the_traffic() -> None:
    """The answer is orders of magnitude bigger than the ask -- which is the
    whole reason the two are worth a row each."""
    messages = [
        {"role": "user", "content": "what is in the log?"},
        {"role": "assistant", "content": None, "tool_calls": [TOOL_CALL]},
        TOOL_RESULT,
    ]
    parts = measure_parts(messages)

    assert parts[TOOL_OUTPUT] > parts[TOOL_CALLS] * 5


def test_the_tool_traffic_is_not_the_conversation() -> None:
    """The calls and the answers are taken out of the talk, so the talk is
    only the words the people in the conversation exchanged."""
    messages = [
        {"role": "user", "content": "what is in the log?"},
        {"role": "assistant", "content": None, "tool_calls": [TOOL_CALL]},
        TOOL_RESULT,
    ]
    parts = measure_parts(messages)

    assert parts[CONVERSATION] == estimate_prompt_tokens([{"role": "user", "content": "what is in the log?"}])


def test_an_assistant_that_talks_and_calls_counts_both_ways() -> None:
    """A reply with a call in it is a call and a reply: the words stay in the
    talk and the calls move to their own row."""
    messages = [
        {"role": "assistant", "content": "let me look", "tool_calls": [TOOL_CALL]},
    ]
    parts = measure_parts(messages)

    assert parts[TOOL_CALLS] == estimate_prompt_tokens([{"role": "assistant", "tool_calls": [TOOL_CALL]}])
    assert parts[CONVERSATION] == estimate_prompt_tokens([{"role": "assistant", "content": "let me look"}])


def test_a_call_with_no_answer_still_counts_as_a_call() -> None:
    """A turn that was cut off before the tool answered still asked for it."""
    messages = [{"role": "assistant", "content": None, "tool_calls": [TOOL_CALL]}]
    parts = measure_parts(messages)

    assert parts[TOOL_CALLS] > 0
    assert parts[TOOL_OUTPUT] == 0


def test_an_empty_tool_call_list_is_no_call() -> None:
    """The estimator counts none of an empty list either, so the row stays
    whole and the two measurements agree."""
    messages = [{"role": "assistant", "content": "done", "tool_calls": []}]
    parts = measure_parts(messages)

    assert parts[TOOL_CALLS] == 0
    assert parts[CONVERSATION] == estimate_prompt_tokens([{"role": "assistant", "content": "done"}])


def test_the_parts_still_add_up_when_the_prompt_carries_tool_traffic() -> None:
    """The traffic is measured on its own content, so the account still closes:
    the calls and the answers came out of the talk and went into rows of
    their own, and the whole is still the whole."""
    messages = [
        {"role": "system", "content": "you are raven"},
        {"role": "user", "content": "what is in the log?"},
        {"role": "assistant", "content": None, "tool_calls": [TOOL_CALL]},
        TOOL_RESULT,
        {"role": "assistant", "content": "the log is fine"},
    ]
    parts = measure_parts(messages)

    whole = estimate_prompt_tokens(messages)
    assert abs(sum(parts.values()) - whole) <= 5


@pytest.mark.parametrize("name", [["read_skill"], {"tool": "read_skill"}, 3], ids=["list", "dict", "int"])
def test_a_tool_message_whose_name_cannot_be_read_is_not_skill_bytes(name) -> None:
    """A replay hands recorded shapes back through this split, so a ``name`` that
    is not a string is no skill result -- and never an exception after a turn
    has already answered."""
    parts = measure_parts([{"role": "tool", "tool_call_id": "c1", "name": name, "content": "x"}])

    assert parts[SKILLS] == 0


# A recorded segment only answers for a part when the prompt really carried it:
# the sum closes when every byte moved out of one bucket was there to move.
# These are the routes this split cuts material out of.
SUM_CASES = [
    pytest.param(
        [
            {"role": "system", "content": f"you are raven\n\n---\n\n{ACTIVE_SKILLS_TEXT}"},
            {"role": "user", "content": "make a deck"},
        ],
        None,
        {"active_skills": ACTIVE_SKILLS_TEXT},
        id="resident-digest-in-the-system-prompt",
    ),
    pytest.param(
        [_envelope("make a deck", [["scent", SCENT_TEXT]])],
        [{"type": "function", "function": {"name": "exec", "description": "run a command"}}],
        None,
        id="pull-menu-in-the-turn-scratch",
    ),
    pytest.param(
        [
            {"role": "user", "content": "make a deck"},
            {"role": "tool", "tool_call_id": "c1", "name": "read_skill", "content": SKILL_BODY},
        ],
        None,
        None,
        id="skill-tool-result",
    ),
    pytest.param(
        [
            {"role": "system", "content": "you are raven"},
            _envelope("hello there", [["memory", MEMORY_TEXT], ["skills", SKILLS_TEXT]]),
        ],
        None,
        None,
        id="turn-scratch-memory-and-routing-segment",
    ),
]


@pytest.mark.parametrize(("messages", "tools", "window_parts"), SUM_CASES)
def test_the_parts_add_up_when_the_recorded_text_is_in_the_prompt(messages, tools, window_parts) -> None:
    """The five parts come to the whole within the estimator's own boundaries.
    Each case pins one of the routes this split moves bytes out of, with the
    recorded text actually in the prompt it measures."""
    parts = measure_parts(messages, tools, window_parts)

    whole = estimate_prompt_tokens(messages) + estimate_prompt_tokens([], tools)
    assert abs(sum(parts.values()) - whole) <= 5


def test_the_sum_guard_catches_a_recorded_segment_the_prompt_does_not_carry() -> None:
    """The control for the guard above: a segment handed over by name but never
    written into the prompt moves the same bytes twice, so the sum drifts far
    past the bound and the guard has something to catch."""
    messages = [{"role": "user", "content": "hello there"}]
    parts = measure_parts(messages, None, {"active_skills": SCENT_TEXT})

    whole = estimate_prompt_tokens(messages)
    assert abs(sum(parts.values()) - whole) > 5


# The files a request carries: the attachment notes the assembler recorded on
# the message, and the pictures sent as image blocks. Both are taken out of
# the conversation and measured on their own content.


def test_the_notes_recorded_on_a_message_are_the_files_not_the_conversation() -> None:
    """What the assembler recorded as attachment notes is counted as files.

    The notes are cut from the conversation by the recorded text -- a
    note-shaped line the user typed, with no record on the message, stays
    conversation.
    """
    note = "[Attachment: report.pdf (path: /tmp/report.pdf) - use the read_file tool to read its contents]"
    content = f"summarize this\n\n{note}"
    parts = measure_parts(
        [
            {"role": "system", "content": "you are raven"},
            {"role": "user", "content": content, ATTACHMENT_NOTES_KEY: note},
        ]
    )

    without_note = content.replace(note, "")
    assert parts[FILES] == estimate_prompt_tokens([{"role": "user", "content": note}])
    # The note is out of the conversation: what is left is the user's words.
    assert parts[CONVERSATION] == estimate_prompt_tokens([{"role": "user", "content": without_note}])


def test_a_note_quoted_by_the_assistant_is_not_cut() -> None:
    """Only the message carrying the record is cut: an answer that repeats the
    note verbatim is the assistant talking, not the request's attachment."""
    note = "[Attachment: report.pdf (path: /tmp/report.pdf)]"
    messages = [
        {"role": "user", "content": f"summarize this\n\n{note}", ATTACHMENT_NOTES_KEY: note},
        {"role": "assistant", "content": note},
    ]
    parts = measure_parts(messages)

    assert parts[FILES] == estimate_prompt_tokens([{"role": "user", "content": note}])
    assert parts[CONVERSATION] == estimate_prompt_tokens(
        [
            {"role": "user", "content": "summarize this"},
            {"role": "assistant", "content": note},
        ]
    )
    assert sum(parts.values()) == estimate_prompt_tokens(messages)


def test_a_note_the_user_typed_on_another_message_is_not_cut() -> None:
    """The same text in a message with no record of its own is the user's words;
    cutting it would take the conversation down with the note."""
    note = "[Attachment: report.pdf (path: /tmp/report.pdf)]"
    messages = [
        {"role": "user", "content": f"summarize this\n\n{note}", ATTACHMENT_NOTES_KEY: note},
        {"role": "user", "content": note},
    ]
    parts = measure_parts(messages)

    assert parts[FILES] == estimate_prompt_tokens([{"role": "user", "content": note}])
    assert parts[CONVERSATION] == estimate_prompt_tokens(
        [
            {"role": "user", "content": "summarize this"},
            {"role": "user", "content": note},
        ]
    )
    assert sum(parts.values()) == estimate_prompt_tokens(messages)


def test_a_message_cuts_its_own_note_and_the_request_wide_memory() -> None:
    """The per-message scope is the record's alone: the memory is the request's,
    so it still comes out of the message that carries both."""
    note = "[Attachment: report.pdf (path: /tmp/report.pdf)]"
    content = f"look\n\n{note}\n\n{MEMORY_TEXT}"
    parts = measure_parts(
        [{"role": "user", "content": content, ATTACHMENT_NOTES_KEY: note}],
        None,
        {"memory": MEMORY_TEXT},
    )

    residual = content.replace(note, "").replace(MEMORY_TEXT, "")
    assert parts[FILES] == estimate_prompt_tokens([{"role": "user", "content": note}])
    assert parts[MEMORY] == estimate_prompt_tokens([{"role": "user", "content": MEMORY_TEXT}])
    assert parts[CONVERSATION] == estimate_prompt_tokens([{"role": "user", "content": residual}])


def test_a_note_shaped_line_without_a_record_stays_conversation() -> None:
    """Cutting by the ``[Attachment:`` shape would take the user's own words."""
    typed = "the log said [Attachment: fake.pdf (path: /x)] and I pasted it"
    parts = measure_parts([{"role": "user", "content": typed}])

    assert parts[FILES] == 0
    assert parts[CONVERSATION] == estimate_prompt_tokens([{"role": "user", "content": typed}])


def test_a_picture_is_files_not_conversation() -> None:
    """An image block is counted on its own content and dropped from the talk."""
    picture = {"type": "image_url", "image_url": {"url": "data:image/png;base64,AAAA"}}
    note = "[Image: cat.png (path: /tmp/cat.png) | 64x64px - re-read it with read_file if you need another look]"
    with_picture = measure_parts(
        [
            {
                "role": "user",
                "content": [{"type": "text", "text": f"look\n\n{note}"}, picture],
                ATTACHMENT_NOTES_KEY: note,
            }
        ]
    )
    without = measure_parts([{"role": "user", "content": "look"}])

    assert with_picture[FILES] > 0
    # The note is cut and the block dropped: the talk is the user's word alone.
    assert with_picture[CONVERSATION] <= without[CONVERSATION] + 5


def test_an_inline_picture_is_file_bytes_not_conversation() -> None:
    """A real image block is measured on its own bytes, and the talk beside it
    is exactly the text -- not merely no larger than it."""
    png = base64.b64decode(
        "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mNkYPhfDwAChwGA60e6kgAAAABJRU5ErkJggg=="
    )
    picture = {
        "type": "image_url",
        "image_url": {"url": "data:image/png;base64," + base64.b64encode(png).decode("ascii")},
    }
    messages = [
        {"role": "user", "content": [{"type": "text", "text": "what is in this picture?"}, picture]},
    ]
    parts = measure_parts(messages)

    assert parts[FILES] > 0
    assert parts[CONVERSATION] == estimate_prompt_tokens(
        [{"role": "user", "content": [{"type": "text", "text": "what is in this picture?"}]}]
    )


def test_the_parts_still_add_up_when_files_are_in_the_prompt() -> None:
    """Files are measured on their own content, so the account still closes."""
    note = "[Attachment: report.pdf (path: /tmp/report.pdf)]"
    picture = {"type": "image_url", "image_url": {"url": "data:image/png;base64,AAAA"}}
    text = f"look\n\n{note}"
    messages = [
        {"role": "system", "content": "you are raven"},
        {
            "role": "user",
            "content": [{"type": "text", "text": text}, picture],
            ATTACHMENT_NOTES_KEY: note,
        },
    ]
    parts = measure_parts(messages)

    whole = estimate_prompt_tokens(messages)
    assert parts[FILES] == estimate_prompt_tokens([{"role": "user", "content": note}]) + estimate_content_part_tokens(
        picture
    )
    assert parts[CONVERSATION] == estimate_prompt_tokens([{"role": "user", "content": text.replace(note, "")}])
    assert abs(sum(parts.values()) - whole) <= 1


def test_a_block_message_with_no_picture_is_left_whole() -> None:
    """Blocks are the common shape once anything multimodal has been in the
    turn; without a picture there is nothing to drop."""
    parts = measure_parts([{"role": "user", "content": [{"type": "text", "text": "hello there"}]}])

    assert parts[CONVERSATION] > 0
    assert parts[FILES] == 0
