"""The reasoning a replayed request carries, and how each destination replays it.

A stored assistant row may hold the thought twice: as ``reasoning_content``,
the text an OpenAI-shaped chat completion sends, and as ``thinking_blocks``,
which Anthropic accepts as signed thinking blocks and a Responses destination
stores as its own reasoning items, encrypted content included. Which one rides
the wire is a property of the destination, not of the row, and an ordinary
model switch changes it: history recorded beside DeepSeek carries text, a
Claude turn carries signed blocks, and a Responses turn carries reasoning items
that only the endpoint that minted them may verify back.

This module owns that choice. A sender projects every assistant row through
the destination's replay projection before sending, and the window measurement
projects the same rows through the same projection before counting, so the
Reasoning row is what the request actually carried rather than a second copy of
the thought.

An Anthropic destination -- named by the registry, by ``claude`` in the id, or
by an ``anthropic/`` wire prefix -- replays the signed and redacted blocks and
nothing else: the API refuses an unsigned block as modified thinking, and text
has no place in an assistant turn it accepts. A Responses destination replays
its own reasoning items, those tagged with the destination identity that minted
them (provider name, normalized API base, gateway and wire model), and ignores
the text beside them; the measurement charges the complete item fields that are
serialized. The Codex adapter speaks the same Responses wire but deliberately
stores and replays no reasoning at all, so it projects to the no-reasoning
carrier rather than the text one. Every other destination sends the text and
drops the blocks.
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from typing import Any

from raven.providers.registry import find_by_model, normalize_provider_name

TEXT = "reasoning_content"
BLOCKS = "thinking_blocks"
RESPONSES = "responses_reasoning_items"
NO_REASONING = "none"

#: The reasoning a row may carry, under either wire spelling.
REASONING_KEYS = (TEXT, BLOCKS)

#: The mark a stored Responses reasoning item carries for its destination.
_REPLAY_TAG = "_raven_provider"


@dataclass(frozen=True)
class ReplayDestination:
    """Where a replayed thought is going and which shape that destination sends."""

    carrier: str
    origin: str | None = None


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


def is_responses_destination(provider: Any) -> bool:
    """Whether ``provider`` replays the Responses reasoning items it mints.

    ``OpenAICodexProvider`` also sends the Responses wire, but it deliberately
    neither stores nor replays reasoning, so it opts out and projects to the
    no-reasoning carrier: classifying it as a Responses or text destination
    would charge a thought the Codex request never sends.
    """
    if getattr(provider, "replays_responses_reasoning", None) is not None:
        return bool(provider.replays_responses_reasoning)
    if normalize_provider_name(getattr(provider, "provider_name", None)) == "openai_codex":
        return False
    return getattr(provider, "api_protocol", None) == "responses"


def _replays_no_reasoning(provider: Any) -> bool:
    """Whether ``provider`` sends no reasoning in later requests.

    A Responses-wire adapter opts out with ``replays_responses_reasoning``
    false: it keeps no reasoning items and the wire carries no
    ``reasoning_content`` field, so neither shape is replayed or charged. A
    Codex-named adapter without the explicit flag is one of those too.
    """
    flag = getattr(provider, "replays_responses_reasoning", None)
    if flag is not None:
        return flag is False
    return normalize_provider_name(getattr(provider, "provider_name", None)) == "openai_codex"


def responses_destination_identity(provider: Any, model: str | None = None) -> str:
    """The identity a Responses reasoning item is minted for and replayed to.

    Provider name, normalized API base, gateway and resolved wire model make
    one destination: a section whose address or route moved between turns no
    longer matches the items minted by the endpoint it left.
    """
    if not model:
        get_default = getattr(provider, "get_default_model", None)
        model = get_default() if callable(get_default) else None
    name = normalize_provider_name(getattr(provider, "provider_name", None))
    base = getattr(provider, "api_base", None) or getattr(provider, "default_api_base", None)
    base = base.strip().rstrip("/") if isinstance(base, str) else ""
    gateway = getattr(provider, "_gateway", None)
    gateway_name = normalize_provider_name(getattr(gateway, "name", None)) if gateway is not None else ""
    wire = ""
    if model:
        resolve = getattr(provider, "wire_model_id", None)
        if callable(resolve):
            try:
                resolved = resolve(model)
            except Exception:  # noqa: BLE001 - an adapter that cannot say is identified by its stored id
                resolved = None
            wire = resolved if isinstance(resolved, str) else model
        else:
            wire = model
    return json.dumps(
        {"api_base": base, "gateway": gateway_name, "provider": name, "wire_model": wire},
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
    )


def _replay_adapter(provider: Any, model: str | None) -> Any:
    """The concrete provider behind a wrapper, when the wrapper can name it."""
    if provider is None:
        return None
    ask = getattr(provider, "reasoning_destination", None)
    if callable(ask):
        try:
            answer = ask(model)
        except Exception:  # noqa: BLE001 - a wrapper that cannot resolve keeps its own answer
            answer = None
        if answer is not None:
            return answer
    return provider


def destination_for(provider: Any, model: str | None) -> ReplayDestination | None:
    """The replay projection a request through ``provider`` for ``model`` uses.

    None when neither is known: a measurement of a prompt that was assembled
    but never sent follows the row's own shape. The provider may name a wire id
    its model string does not (a gateway prefix), and that is the spelling the
    sender itself resolves, so it is asked before the family is decided. A
    Responses destination is identified by ``is_responses_destination`` and
    projects through the destination identity that minted its items; an
    adapter that replays no reasoning sends neither shape.
    """
    if provider is None and not model:
        return None
    if not model:
        get_default = getattr(provider, "get_default_model", None)
        model = get_default() if callable(get_default) else None
    if not model:
        return None
    adapter = _replay_adapter(provider, model)
    if adapter is not None and _replays_no_reasoning(adapter):
        return ReplayDestination(NO_REASONING)
    if adapter is not None and is_responses_destination(adapter):
        return ReplayDestination(RESPONSES, responses_destination_identity(adapter, model))
    resolved = None
    wire = getattr(adapter, "wire_model_id", None) if adapter is not None else None
    if callable(wire):
        try:
            resolved = wire(model)
        except Exception:  # noqa: BLE001 - an adapter that cannot say is measured by its id
            resolved = None
    return ReplayDestination(reasoning_carrier(model, resolved if isinstance(resolved, str) else None))


def carrier_for(provider: Any, model: str | None) -> str | None:
    """The carrier a request through ``provider`` for ``model`` sends.

    None when neither is known: a measurement of a prompt that was assembled
    but never sent follows the row's own shape.
    """
    destination = destination_for(provider, model)
    return destination.carrier if destination is not None else None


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


def tag_responses_reasoning(items: list[dict[str, Any]], origin: str) -> list[dict[str, Any]]:
    """Tag complete reasoning items with the destination identity that minted them."""
    return [{**item, _REPLAY_TAG: origin} for item in items if isinstance(item, dict)]


def responses_reasoning_items(message: dict[str, Any], origin: str | None) -> list[dict[str, Any]]:
    """The Responses reasoning items ``message`` replays to ``origin``.

    Only items minted for the same destination identity go back: a vendor's
    encrypted content is not another endpoint's to verify. The internal origin
    tag is stripped before the item reaches the request body or the estimate.
    """
    if not origin:
        return []
    blocks = message.get(BLOCKS)
    if not isinstance(blocks, list):
        return []
    return [
        {key: value for key, value in block.items() if key != _REPLAY_TAG}
        for block in blocks
        if isinstance(block, dict) and block.get("type") == "reasoning" and block.get(_REPLAY_TAG) == origin
    ]


def replayed_reasoning(message: dict[str, Any], carrier: str | None, *, origin: str | None = None) -> dict[str, Any]:
    """The reasoning ``message`` sends under ``carrier``, ready to send or measure.

    ``carrier`` None measures an unsent prompt -- a test, or a prompt assembled
    but never called -- and follows the row's own shape: the replayable blocks
    when it carries a block list, else the text. A Responses carrier replays
    only the items tagged for ``origin`` and keeps their complete fields. A
    destination that replays no reasoning sends nothing under either spelling.
    A blank thought is no thought and contributes nothing under either carrier.
    """
    if carrier == NO_REASONING:
        return {}
    if carrier == RESPONSES:
        replay = responses_reasoning_items(message, origin)
        return {BLOCKS: replay} if replay else {}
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
