"""How the window is divided: the parts of one request's prompt.

A window is one number -- how full it is -- and a reader who asks what is
filling it needs the parts: the system prompt, the tool schemas, what the
model asked its tools for, what the tools answered, the conversation, the
files it carries, the skill material the prompt carries, and what this turn
recalled on top of it. This measures the parts apart on the request that was
sent, so a page can say which of them grew.

The tool traffic is two parts because it is two things: the ``tool_use``
blocks the model wrote are its own words, and the ``tool_result`` blocks the
tools answered with are the world's. A request that reads a thousand lines of
output carries the two in very different sizes -- the calls are tens of
tokens and their answers are thousands -- and one row for both would say
"tools" about a bill the reader cannot act on.

The schemas, the calls and the answers are three rows under one Tools group:
the tool prompt is what the request offered the model, and the two traffic
rows are what the turn spent using it. The group is their sum, derived by the
card, and is not a part here: measuring it beside them would count the same
tokens twice.

Each part is measured on its own content and never as "what is left of the
whole": the estimator caches a prompt it has already counted and counts a
fragment of it differently, so a part measured by subtraction comes out empty
on a short turn and wrong on a long one.
"""

from __future__ import annotations

from typing import Any

from raven.utils.images import estimate_content_part_tokens, is_image_part
from raven.utils.tokens import estimate_prompt_tokens
from raven.utils.wire import TURN_SCRATCH_PARTS_KEY

SYSTEM = "system"
TOOL_PROMPT = "tools"
"""The tool prompt: the schemas sent beside the messages, under the wire key
it has always had.

The card calls the row Tool prompt and groups it with the tool calls and the
tool output under Tools (:data:`TOOL_PARTS`); the key stays ``tools`` so a
breakdown stored, or read by a client, from before the rename still reads.
"""
TOOL_CALLS = "tool_calls"
TOOL_OUTPUT = "tool_output"
CONVERSATION = "conversation"
FILES = "files"
MEMORY = "memory"
SKILLS = "skills"

# The parts, in the order a window fills: what is fixed first, then the tool
# traffic of the turn, then the conversation with the files riding in it, and
# last the memory and the skill material it carries.
PARTS = (SYSTEM, TOOL_PROMPT, TOOL_CALLS, TOOL_OUTPUT, CONVERSATION, FILES, MEMORY, SKILLS)

TOOL_PARTS = (TOOL_PROMPT, TOOL_CALLS, TOOL_OUTPUT)
"""The three rows under the Tools group, whose value is their sum.

A group is a display row, never a measurement: counting it beside its parts
would count the same tokens twice.
"""

ATTACHMENT_NOTES_KEY = "_attachment_notes"
"""Set on the user message the attachment notes were appended to, holding them.

Underscored so no provider payload carries it (every transport sends an
allowlist of keys). The record is what the measurement cuts by: cutting at the
first sight of ``[Attachment:`` would also cut a user who pasted one, or a
later message that quotes one; the recorded text is only ever on the envelope
the assembler built. Persisted with the message only while the notes are still
in its content, so a later turn counts what the request actually carried.
"""

# The segment names, by the part they answer for: the sources a user row's
# scratch parts carry and the names ``window_parts`` records for the system
# prompt. A skill is skill bytes wherever it rides: the always-on digest sits in
# the system prompt and the scent menu in the turn scratch. ``skills`` is the
# routed segment older builds rode in the turn scratch; a message recorded then
# still carries it. Each is cut out of its default bucket and counted here.
SEGMENTS = {
    MEMORY: ("memory",),
    SKILLS: ("active_skills", "scent", "skills"),
}

# Tool results made of skill material, by the name of the tool that produced
# them. A body a turn pulled in reaches the request as an ordinary tool
# message, and one the model reached through ``tool_call`` is named for the
# target that forwarding resolved to; counted as conversation, the cost of a
# skill would be put on the talk that used it. ``find_skill`` belongs here
# because its hits are the same catalogue lines the scent menu spends -- the
# rule is what the skill subsystem put in the prompt, not whether a body was
# read yet.
SKILL_TOOLS = frozenset({"find_skill", "read_skill", "use_skill"})


def measure_parts(
    messages: list[dict[str, Any]],
    tools: list[dict[str, Any]] | None = None,
    window_parts: dict[str, str] | None = None,
) -> dict[str, int]:
    """The prompt's tokens, by part.

    The system prompt is the request's system message; the tool prompt is the
    schemas sent beside the messages; the tool calls are the ``tool_use``
    blocks the model wrote; the tool output is what the tools answered with;
    the memory and the skills are the recalled texts, each measured on its own
    text; the files are the attachment notes recorded on the messages that
    carry them plus the pictures sent as image blocks; and the conversation is
    what the rest of the prompt is, with the skill results, the tool traffic
    and both taken out.

    The three tool parts are returned apart (:data:`TOOL_PARTS`): the card
    adds them under one Tools group, and the sum is the group's value.

    The tool traffic is split, and the two halves are taken out of the
    conversation rather than counted beside it: a call is the model's own
    words, an answer is the world's, and the difference between them is the
    whole reason to look. A skill tool's result is skill material and stays
    with the skills -- it is counted once, there, and not again as tool
    output.

    A user row that sent a turn scratch carries its own parts
    (:data:`TURN_SCRATCH_PARTS_KEY`, ``[source, text]`` pairs): the current
    turn's envelope and every replayed history row alike, so an earlier turn's
    recall is not counted as conversation. Each part whose source is a segment
    name (see :data:`SEGMENTS`) is cut from that row and counted in the
    segment's part; a part of any other source stays conversation, as do the
    scratch tag and the separators between parts.

    ``window_parts`` answers for what rides the system prompt instead: the
    always-on skill digest, and the turn-scoped segments when
    ``context.cache.turnScratch`` is off. Those texts are cut from wherever they
    ride; the scratch slot is never recorded there, or it would count twice.

    The attachment notes come out only where the assembler recorded them
    (:data:`ATTACHMENT_NOTES_KEY`), on the message that carries the record
    alone: a note-shaped line the user typed, or the same text quoted in a
    later message, stays conversation.

    A part that is not there is zero rather than missing: an empty prompt has
    no tools, and a reader asking what is filling the window is answered the
    same way either way.
    """
    scoped = window_parts or {}
    memory_texts = list(_texts(scoped, MEMORY))
    skill_texts = list(_texts(scoped, SKILLS))
    marks = [t for t in (_mark(m) for m in messages) if t]
    shared_cut = (*memory_texts, *skill_texts)
    kept = []
    for message in messages:
        own = [_mark(message)]
        for source, text in _scratch_parts(message):
            if source in SEGMENTS[MEMORY]:
                memory_texts.append(text)
                own.append(text)
            elif source in SEGMENTS[SKILLS]:
                skill_texts.append(text)
                own.append(text)
        kept.append(_cut(message, (*shared_cut, *own)))
    system_messages = [m for m in kept if m.get("role") == "system"]
    rest = [_without_images(m) for m in kept if m.get("role") != "system"]
    skill_results = [m for m in rest if _is_skill_result(m)]
    tool_results = [m for m in rest if _is_tool_result(m) and not _is_skill_result(m)]
    talk = [m for m in rest if not _is_skill_result(m) and not _is_tool_result(m)]
    return {
        SYSTEM: estimate_prompt_tokens(system_messages) if system_messages else 0,
        TOOL_PROMPT: estimate_prompt_tokens([], tools) if tools else 0,
        TOOL_CALLS: _calls_tokens(talk),
        TOOL_OUTPUT: estimate_prompt_tokens(tool_results) if tool_results else 0,
        CONVERSATION: estimate_prompt_tokens([_without_tool_calls(m) for m in talk]) if talk else 0,
        FILES: _texts_tokens(marks) + _image_tokens(messages),
        MEMORY: _texts_tokens(tuple(memory_texts)),
        SKILLS: _texts_tokens(tuple(skill_texts)) + (estimate_prompt_tokens(skill_results) if skill_results else 0),
    }


def _texts(scoped: dict[str, str], part: str) -> tuple[str, ...]:
    """The recorded texts that answer for one part, empty ones dropped."""
    return tuple(text for name in SEGMENTS[part] if (text := scoped.get(name)))


def _scratch_parts(message: dict[str, Any]) -> list[tuple[str, str]]:
    """The ``(source, text)`` parts ``message`` recorded, malformed entries dropped."""
    recorded = message.get(TURN_SCRATCH_PARTS_KEY)
    if not isinstance(recorded, list):
        return []
    return [
        (entry[0], entry[1])
        for entry in recorded
        if isinstance(entry, (list, tuple))
        and len(entry) == 2
        and isinstance(entry[0], str)
        and isinstance(entry[1], str)
        and entry[1]
    ]


def _texts_tokens(texts: tuple[str, ...]) -> int:
    return sum(_text_tokens(text) for text in texts)


def _is_skill_result(message: dict[str, Any]) -> bool:
    name = message.get("name")
    return message.get("role") == "tool" and isinstance(name, str) and name in SKILL_TOOLS


def _is_tool_result(message: dict[str, Any]) -> bool:
    """Whether the row is a tool's answer -- the ``tool_result`` a call got."""
    return message.get("role") == "tool"


def _has_tool_calls(message: dict[str, Any]) -> bool:
    """Whether the row carries the model's own ``tool_use`` blocks.

    An empty list is no calls: the estimator counts none of it either, so the
    row stays whole and the two measurements agree.
    """
    return bool(message.get("tool_calls"))


def _calls_only(message: dict[str, Any]) -> dict[str, Any]:
    """The row's tool calls alone, without the words beside them.

    The calls are what the model asked for; the words beside them are the
    talk, and the talk is the conversation's.
    """
    return {"role": "assistant", "tool_calls": message["tool_calls"]}


def _without_tool_calls(message: dict[str, Any]) -> dict[str, Any]:
    """The row without its tool calls, so the talk is only the talk."""
    if not _has_tool_calls(message):
        return message
    return {k: v for k, v in message.items() if k != "tool_calls"}


def _calls_tokens(talk: list[dict[str, Any]]) -> int:
    """The model's tool calls, measured on the calls alone."""
    calls = [_calls_only(m) for m in talk if _has_tool_calls(m)]
    return estimate_prompt_tokens(calls) if calls else 0


def _mark(message: dict[str, Any]) -> str:
    """The notes recorded on ``message``, or ``""`` when it carries none."""
    text = message.get(ATTACHMENT_NOTES_KEY)
    return text if isinstance(text, str) else ""


def _image_tokens(messages: list[dict[str, Any]]) -> int:
    """The pictures sent as image blocks, on their own content."""
    total = 0
    for message in messages:
        content = message.get("content")
        if not isinstance(content, list):
            continue
        for part in content:
            if is_image_part(part):
                total += estimate_content_part_tokens(part) or 0
    return total


def _without_images(message: dict[str, Any]) -> dict[str, Any]:
    """The message with its picture blocks dropped, so the conversation is text."""
    content = message.get("content")
    if not isinstance(content, list):
        return message
    kept = [block for block in content if not is_image_part(block)]
    if len(kept) == len(content):
        return message
    return {**message, "content": kept}


def _cut(message: dict[str, Any], cut: tuple[str, ...]) -> dict[str, Any]:
    """The message without the recalled text, wherever the text sits in it.

    What is left of the scratch around the recalled segments -- its tag, its
    separators -- stays: it is the host's overhead, and the host's own words
    are the conversation's.
    """
    texts = [t for t in cut if t]
    if not texts:
        return message
    content = message.get("content")
    if isinstance(content, str):
        return {**message, "content": _cut_text(content, texts)}
    if isinstance(content, list):
        return {**message, "content": [_cut_block(b, texts) for b in content]}
    return message


def _cut_text(text: str, texts: list[str]) -> str:
    for one in texts:
        text = text.replace(one, "")
    return text


def _cut_block(block: Any, texts: list[str]) -> Any:
    if isinstance(block, dict) and isinstance(block.get("text"), str):
        return {**block, "text": _cut_text(block["text"], texts)}
    return block


def _text_tokens(text: str) -> int:
    """The tokens of one segment's text, or none when it has none."""
    if not text:
        return 0
    return estimate_prompt_tokens([{"role": "user", "content": text}])
