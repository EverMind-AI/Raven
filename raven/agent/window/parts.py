"""How the window is divided: the parts of one request's prompt.

A window is one number -- how full it is -- and a reader who asks what is
filling it needs the parts: the system prompt, what the model reasoned before
it spoke, the tool schemas, the tool traffic, the conversation, the files it
carries, the skill material the prompt carries, and what this turn recalled on
top of it. This measures the parts apart on the request that was sent, so a
page can say which of them grew.

The reasoning is a row of its own because it is a part of the request the
reader never sees in the transcript: a model that thinks before it answers is
billed for the thought, and the thought is neither the words it published nor
the calls it made. It is cut out of the conversation, never counted beside it,
so the same byte does not land in two buckets.

The tool traffic is one row: a ``tool_use`` block only exists because the
schemas were offered and an answer only exists because a call was made, so the
ask and the receipt of one transaction are counted together. A request that
reads a thousand lines of output is mostly its answers, and the row says so.

The schemas and the traffic are two rows under one Tools group: the tool
prompt is what the request offered the model, and the traffic is what the turn
spent using it. The group is their sum, derived by the card, and is not a part
here: measuring it beside them would count the same tokens twice.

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
REASONING = "reasoning"
"""The model's own thinking: ``reasoning_content`` and ``thinking_blocks`` on
the request's assistant rows.

Cut out of the conversation rather than counted beside it: a model billed for
a thought and then for the words it published paid for both, and the reader
who sees only the words cannot tell which of the two filled the window.
"""
TOOL_PROMPT = "tools"
"""The tool prompt: the schemas sent beside the messages, under the wire key
it has always had.

The card calls the row Tool prompt and groups it with the tool traffic under
Tools (:data:`TOOL_PARTS`); the key stays ``tools`` so a breakdown stored, or
read by a client, from before the rename still reads.
"""
TOOL_CALLS = "tool_calls"
"""The tool traffic: the calls the model made and the answers they got.

One row, because the two are one transaction. A skill tool's result is not in
it: that body is skill material (:data:`SKILLS`) and is counted once there.
"""
CONVERSATION = "conversation"
FILES = "files"
MEMORY = "memory"
SKILLS = "skills"

# The parts, in the order a window fills: what is fixed first, then what the
# model thought, the tools it was offered and their traffic, then the
# conversation with the files riding in it, and last the memory and the skill
# material it carries.
PARTS = (SYSTEM, REASONING, TOOL_PROMPT, TOOL_CALLS, CONVERSATION, FILES, MEMORY, SKILLS)

TOOL_PARTS = (TOOL_PROMPT, TOOL_CALLS)
"""The two rows under the Tools group, whose value is their sum.

A group is a display row, never a measurement: counting it beside its parts
would count the same tokens twice.
"""

# The reasoning a row may carry, under either wire spelling.
REASONING_KEYS = ("reasoning_content", "thinking_blocks")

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
    schemas sent beside the messages; the reasoning is what the model thought
    before it spoke; the tool traffic is the ``tool_use`` blocks the model
    wrote together with what the tools answered; the memory and the skills are
    the recalled texts, each measured on its own text; the files are the
    attachment notes recorded on the messages that carry them plus the pictures
    sent as image blocks; and the conversation is what the rest of the prompt
    is, with the skill results, the tool traffic and the reasoning taken out.

    The two tool parts are returned apart (:data:`TOOL_PARTS`): the card adds
    them under one Tools group, and the sum is the group's value.

    The traffic is one number, and it is taken out of the conversation rather
    than counted beside it. A skill tool's result is skill material and stays
    with the skills -- it is counted once, there, and not again as traffic.

    The reasoning is likewise cut out of the conversation: it reaches the
    request on the assistant row that also carries the words and the calls, and
    a row holding all three has each of them counted in its own part and none
    of them twice. A blank reasoning is no reasoning and adds nothing.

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
    traffic = _calls_tokens(talk) + (estimate_prompt_tokens(tool_results) if tool_results else 0)
    return {
        SYSTEM: estimate_prompt_tokens(system_messages) if system_messages else 0,
        REASONING: _reasoning_tokens(talk),
        TOOL_PROMPT: estimate_prompt_tokens([], tools) if tools else 0,
        TOOL_CALLS: traffic,
        CONVERSATION: estimate_prompt_tokens([_talk_only(m) for m in talk]) if talk else 0,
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


def _is_reasoning(value: Any) -> bool:
    """Whether one reasoning field carries a thought worth counting.

    A blank string is no thought: the estimator would charge a token for the
    whitespace, and a row whose reasoning is empty has nothing to attribute.
    """
    if isinstance(value, str):
        return bool(value.strip())
    return bool(value)


def _has_reasoning(message: dict[str, Any]) -> bool:
    """Whether the row carries a thought, under either wire spelling."""
    return any(_is_reasoning(message.get(key)) for key in REASONING_KEYS)


def _reasoning_only(message: dict[str, Any]) -> dict[str, Any] | None:
    """Count one representation of a row's reasoning.

    Anthropic history can carry both a text copy and the blocks. Its native
    replay uses signed thinking and redacted thinking that carries data.
    """
    blocks = message.get("thinking_blocks")
    if isinstance(blocks, list) and blocks:
        replayed = [
            block
            for block in blocks
            if isinstance(block, dict)
            and (
                (block.get("type") == "thinking" and block.get("signature"))
                or (block.get("type") == "redacted_thinking" and block.get("data"))
            )
        ]
        return {"role": "assistant", "thinking_blocks": replayed} if replayed else None
    thought = message.get("reasoning_content")
    if _is_reasoning(thought):
        return {"role": "assistant", "reasoning_content": thought}
    return None


def _talk_only(message: dict[str, Any]) -> dict[str, Any]:
    """The row's words alone: no calls, no reasoning.

    The calls are :data:`TOOL_CALLS` and the reasoning is :data:`REASONING`;
    what is left is what the people in the conversation exchanged.
    """
    if not _has_tool_calls(message) and not _has_reasoning(message):
        return message
    return {k: v for k, v in message.items() if k != "tool_calls" and k not in REASONING_KEYS}


def _calls_tokens(talk: list[dict[str, Any]]) -> int:
    """The model's tool calls, measured on the calls alone."""
    calls = [_calls_only(m) for m in talk if _has_tool_calls(m)]
    return estimate_prompt_tokens(calls) if calls else 0


def _reasoning_tokens(talk: list[dict[str, Any]]) -> int:
    """The model's reasoning, measured on the reasoning alone."""
    thoughts = [t for t in (_reasoning_only(m) for m in talk) if t]
    return estimate_prompt_tokens(thoughts) if thoughts else 0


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
