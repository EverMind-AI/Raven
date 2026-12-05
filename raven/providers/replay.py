"""The reasoning a replayed request carries, and under which message key.

A stored assistant row may hold the thought twice: as ``reasoning_content``,
the text an OpenAI-shaped chat completion sends, and as ``thinking_blocks``,
the signed blocks Anthropic accepts back. Which one rides the wire is a
property of the destination, not of the row, and an ordinary model switch
changes it: history recorded beside DeepSeek carries text, a Claude turn
carries signed blocks.

This module owns that choice. A sender projects every assistant row through
:func:`replayed_reasoning` before sending, and the window measurement projects
the same rows through the same function before counting, so the Reasoning row
is what the request actually carried rather than a second copy of the thought.

An Anthropic destination -- named by the registry, by ``claude`` in the id, or
by an ``anthropic/`` wire prefix -- replays the signed and redacted blocks and
nothing else: the API refuses an unsigned block as modified thinking, and text
has no place in an assistant turn it accepts. Every other destination sends
the text and drops the blocks.
"""

from __future__ import annotations

from typing import Any

from raven.providers.registry import find_by_model

TEXT = "reasoning_content"
BLOCKS = "thinking_blocks"

#: The reasoning a row may carry, under either wire spelling.
REASONING_KEYS = (TEXT, BLOCKS)


def is_anthropic_destination(original_model: str, resolved_model: str | None = None) -> bool:
    """Whether a request for these model spellings is bound for Anthropic.

    One rule for the decisions that must agree: whether ``thinking_blocks`` may
    ride a LiteLLM request at all, whether the request may end on an assistant
    message, and which representation the window measurement charges. The
    registry answers first; ``claude`` in the id and an ``anthropic/`` wire
    prefix catch the ids it does not know.
    """
    resolved = resolved_model or original_model
    spec = find_by_model(original_model) or find_by_model(resolved)
    return bool(
        (spec and spec.name == "anthropic") or "claude" in original_model.lower() or resolved.startswith("anthropic/")
    )


def reasoning_carrier(model: str, resolved_model: str | None = None) -> str:
    """The message key the destination replays the thought under."""
    return BLOCKS if is_anthropic_destination(model, resolved_model) else TEXT


def carrier_for(provider: Any, model: str | None) -> str | None:
    """The carrier a request through ``provider`` for ``model`` sends.

    None when neither is known: a measurement of a prompt that was assembled
    but never sent follows the row's own shape. The provider may name a wire
    id its model string does not (a gateway prefix), and that is the spelling
    the sender itself resolves, so it is asked before the family is decided.
    """
    if provider is None and not model:
        return None
    if not model:
        get_default = getattr(provider, "get_default_model", None)
        model = get_default() if callable(get_default) else None
    if not model:
        return None
    resolved = None
    wire = getattr(provider, "wire_model_id", None) if provider is not None else None
    if callable(wire):
        try:
            resolved = wire(model)
        except Exception:  # noqa: BLE001 - an adapter that cannot say is measured by its id
            resolved = None
    return reasoning_carrier(model, resolved if isinstance(resolved, str) else None)


def replayable_blocks(message: dict[str, Any]) -> list[dict[str, Any]]:
    """The thinking blocks an Anthropic destination accepts back.

    Only what the API signed goes back. A stream cut at the output ceiling
    ends inside the thinking and leaves the block unsigned; replayed, the API
    refuses it as a modified thinking block and the turn dies. A redacted
    block carries its payload in ``data`` and has no signature to check.
    """
    blocks = message.get(BLOCKS)
    if not isinstance(blocks, list):
        return []
    return [
        block
        for block in blocks
        if isinstance(block, dict)
        and (
            (block.get("type") == "thinking" and block.get("signature"))
            or (block.get("type") == "redacted_thinking" and block.get("data"))
        )
    ]


def replayed_reasoning(message: dict[str, Any], carrier: str | None) -> dict[str, Any]:
    """The reasoning ``message`` sends under ``carrier``, ready to send or measure.

    ``carrier`` None measures an unsent prompt -- a test, or a prompt assembled
    but never called -- and follows the row's own shape: the replayable blocks
    when it carries a block list, else the text. A blank thought is no thought
    and contributes nothing under either carrier.
    """
    if carrier == TEXT:
        thought = message.get(TEXT)
        return {TEXT: thought} if carries_thought(thought) else {}
    blocks = message.get(BLOCKS)
    if carrier == BLOCKS or (isinstance(blocks, list) and blocks):
        replay = replayable_blocks(message)
        return {BLOCKS: replay} if replay else {}
    thought = message.get(TEXT)
    return {TEXT: thought} if carries_thought(thought) else {}


def carries_thought(value: Any) -> bool:
    """Whether one reasoning field carries a thought worth sending or counting.

    A blank string is no thought: an empty value has nothing to attribute, and
    counting it would charge a token for whitespace the model did not spend.
    """
    if isinstance(value, str):
        return bool(value.strip())
    return bool(value)
