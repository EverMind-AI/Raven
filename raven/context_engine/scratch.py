"""Turn scratch — the per-turn block of recall that rides a user message.

Recalled memory and routed skills change with every query. Rendered into the
system prompt they sit ahead of the whole conversation in every provider's
cache prefix, so each turn discards everything cached behind them. Rendered at
the end of the turn's user message instead, they leave the system prompt
byte-identical across turns, so its cache entry and the tools' are read back on
the next turn.

The block is filed with the turn, beside the user's words and never in them
(``content`` stays what the user said), and the history projection replays it
byte for byte, so the next turn's prefix through it matches what was sent. The
assembler records on the envelope exactly what it appended
(``TURN_SCRATCH_KEY``), its parts and the key of every recalled item it
carried; ``_save_turn`` cuts the recorded text out of ``content`` and files it
with what followed it. Growth is bounded at recall: an item whose key a
replayed user row already carries is not sent again, so the filed form is the
deduplicated one.
"""

from __future__ import annotations

import hashlib
from collections.abc import Sequence
from typing import Any

from raven.utils.wire import RECALLED_ITEMS_KEY, TURN_SCRATCH_KEY

# Same bracketed-sentence shape as ContextBuilder._RUNTIME_CONTEXT_TAG: it tells
# the model what it is reading. What is cut on the way to disk is the recorded
# text (TURN_SCRATCH_KEY), not this literal.
TURN_SCRATCH_TAG = "[Turn Scratch — recalled for the turn it was asked in; what earlier turns recalled still applies and is not repeated]"

# Tags earlier versions filed; the tag cut still recognises them.
LEGACY_TURN_SCRATCH_TAGS = ("[Turn Scratch — recalled for this turn only, not conversation history]",)

_PART_SEP = "\n\n---\n\n"


def render_turn_scratch(parts: Sequence[str]) -> str:
    """Join segment texts into one tagged block, or ``""`` when there is none."""
    body = _PART_SEP.join(part for part in parts if part)
    return f"{TURN_SCRATCH_TAG}\n\n{body}" if body else ""


def append_turn_scratch(content: Any, scratch: str) -> Any:
    """Append ``scratch`` to a user message's content, keeping its shape.

    A string stays a string. Converting it to a one-element block list would be
    irreversible downstream: ``prompt_cache.strip`` only unwraps content that is
    exactly one text block, and "content must be a string" is among the
    commonest ways an OpenAI-compatible endpoint refuses a request.
    """
    if not scratch:
        return content
    if isinstance(content, str):
        return f"{content}\n\n{scratch}"
    if isinstance(content, list):
        return [*content, {"type": "text", "text": scratch}]
    return content


def mark_turn_scratch(message: dict[str, Any], scratch: str) -> dict[str, Any]:
    """Append ``scratch`` to ``message`` and record on it exactly what was appended.

    The record (``TURN_SCRATCH_KEY``) is what every reader strips by. Cutting at
    the first sight of the tag would also cut a user who pasted a log carrying
    it, or a later message that quotes one; the recorded text is only ever on
    the envelope the assembler built.
    """
    if not scratch:
        return message
    message["content"] = append_turn_scratch(message.get("content"), scratch)
    message[TURN_SCRATCH_KEY] = scratch
    return message


def cut_turn_scratch(content: Any, scratch: str | None) -> Any | None:
    """``content`` without the ``scratch`` that was appended to it.

    Only that exact text is removed: its last occurrence after a blank line in a
    string (a hook note appended after it stays), or the text block that is
    exactly it.
    A string marked for caching on the way out arrives as one text block, so a
    block carrying the string-shaped suffix is cut the same way. ``None`` when
    nothing else is left, which is the caller's cue to skip the message rather
    than record an empty one.
    """
    if not scratch:
        return content
    suffix = f"\n\n{scratch}"
    if isinstance(content, str):
        return _cut_text(content, scratch, suffix)
    if isinstance(content, list):
        kept: list[Any] = []
        changed = False
        for block in content:
            text = block.get("text") if isinstance(block, dict) else None
            if text == scratch:
                changed = True
            elif isinstance(text, str) and suffix in text:
                changed = True
                rest = _cut_text(text, scratch, suffix)
                if rest is not None:
                    kept.append({**block, "text": rest})
            else:
                kept.append(block)
        if not changed:
            return content
        return kept or None
    return content


def strip_turn_scratch(message: dict[str, Any] | Any) -> Any | None:
    """The content of ``message`` without the scratch recorded on it.

    A message the assembler did not mark is returned as it is.
    """
    if not isinstance(message, dict):
        return None
    return cut_turn_scratch(message.get("content"), message.get(TURN_SCRATCH_KEY))


def strip_turn_scratch_by_tag(content: Any) -> Any | None:
    """Fallback for content that can no longer carry the mark: a recorded request.

    Cuts a string from the last tag that follows a blank line, or drops the text
    blocks that begin with the tag. Wider than :func:`cut_turn_scratch` --
    a tag the user pasted goes too -- so it is for comparisons where both sides
    pass through it, never for what is written down.
    """
    tags = (TURN_SCRATCH_TAG, *LEGACY_TURN_SCRATCH_TAGS)
    if isinstance(content, str):
        cut = max((content.rfind(f"\n\n{tag}") for tag in tags), default=-1)
        if cut < 0:
            return None if content.startswith(tags) else content
        return content[:cut] or None
    if isinstance(content, list):
        kept = [block for block in content if not _is_scratch_block(block)]
        if len(kept) == len(content):
            return content
        return kept or None
    return content


def recall_item_key(source: str, text: str) -> str:
    """Stable key of one recalled item, namespaced by the source that produced it."""
    return hashlib.sha256(f"{source}\n{text}".encode()).hexdigest()[:16]


def told_items(messages: list[dict[str, Any]]) -> frozenset[str]:
    """Item keys the user rows already told the model about.

    Reads the filed key only, never ``content``: text a user quotes must not
    count as recalled.
    """
    told: set[str] = set()
    for message in messages:
        if message.get("role") == "user":
            told.update(message.get(RECALLED_ITEMS_KEY) or ())
    return frozenset(told)


def turn_scratch_tail(content: Any, scratch: str) -> int:
    """What follows ``scratch`` in ``content`` before the cut.

    Characters for a string, blocks for a list; ``0`` when the scratch ends it
    or is not there.
    """
    if not scratch:
        return 0
    if isinstance(content, str):
        _, sep, tail = content.rpartition(f"\n\n{scratch}")
        return len(tail) if sep else 0
    if isinstance(content, list):
        for index in range(len(content) - 1, -1, -1):
            block = content[index]
            if isinstance(block, dict) and block.get("text") == scratch:
                return len(content) - index - 1
    return 0


def insert_turn_scratch(content: Any, scratch: str, tail: int = 0) -> Any:
    """Put ``scratch`` back ``tail`` characters (or blocks) before the end of ``content``.

    The inverse of :func:`cut_turn_scratch` for a string and for a block list
    where the scratch is its own text block.
    """
    if not scratch:
        return content
    if content is None:
        return scratch
    if isinstance(content, str):
        at = len(content) - tail
        return f"{content[:at]}\n\n{scratch}{content[at:]}"
    if isinstance(content, list):
        at = len(content) - tail
        return [*content[:at], {"type": "text", "text": scratch}, *content[at:]]
    return content


def split_turn_scratch(scratch: str, lengths: list[list[Any]]) -> list[list[str]]:
    """Rebuild ``[source, text]`` parts from a filed scratch and its ``[source, length]`` list.

    Follows the :func:`render_turn_scratch` layout. ``[]`` when the lengths do
    not rebuild ``scratch`` exactly.
    """
    head = next(
        (f"{tag}\n\n" for tag in (TURN_SCRATCH_TAG, *LEGACY_TURN_SCRATCH_TAGS) if scratch.startswith(f"{tag}\n\n")),
        None,
    )
    if not lengths or head is None:
        return []
    body = scratch[len(head) :]
    parts: list[list[str]] = []
    pos = 0
    for index, entry in enumerate(lengths):
        if not (isinstance(entry, (list, tuple)) and len(entry) == 2):
            return []
        source, length = entry
        if not isinstance(source, str) or not isinstance(length, int) or isinstance(length, bool) or length < 1:
            return []
        if index and not body.startswith(_PART_SEP, pos):
            return []
        pos += len(_PART_SEP) if index else 0
        text = body[pos : pos + length]
        if len(text) != length:
            return []
        parts.append([source, text])
        pos += length
    return parts if pos == len(body) else []


def _cut_text(text: str, scratch: str, suffix: str) -> str | None:
    if text == scratch:
        return None
    head, sep, tail = text.rpartition(suffix)
    if not sep:
        return text
    rest = head + tail
    return rest if rest.strip() else None


def _is_scratch_block(block: Any) -> bool:
    return (
        isinstance(block, dict)
        and isinstance(block.get("text"), str)
        and block["text"].startswith((TURN_SCRATCH_TAG, *LEGACY_TURN_SCRATCH_TAGS))
    )


__all__ = [
    "LEGACY_TURN_SCRATCH_TAGS",
    "TURN_SCRATCH_KEY",
    "TURN_SCRATCH_TAG",
    "append_turn_scratch",
    "cut_turn_scratch",
    "insert_turn_scratch",
    "mark_turn_scratch",
    "recall_item_key",
    "render_turn_scratch",
    "split_turn_scratch",
    "strip_turn_scratch",
    "strip_turn_scratch_by_tag",
    "told_items",
    "turn_scratch_tail",
]
