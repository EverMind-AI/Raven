"""Size the product's system addition against the remaining prompt allowance.

The host has already selected history. The allowance includes tools and local
reply headroom; the transcript is never shrunk to make room
for product instructions -- when they do not fit, they are truncated, and when
not even the truncation marker and the guidance fit, the turn is ended with the
fix named. The splice itself (and taking the previous iteration's addition back
out) is the participant adapter's job; this module only answers what the
addition should say.
"""

from __future__ import annotations

from collections.abc import Sequence
from typing import Any

from raven.context_engine.headroom import reply_headroom
from raven.contracts.participant import Answer, Intake
from raven.providers.binding import active_binding
from raven.utils.tokens import estimate_prompt_tokens_with_reading

_TRUNCATED = (
    "\n\n[Repository instructions truncated to fit the context window. "
    "Read the relevant instruction files before changing code.]"
)
_NO_SYSTEM_MESSAGE = (
    "Raven-Code could not find a system message for repository instructions and the workspace safety note."
)
_UNFIT = (
    "Raven-Code could not fit repository instructions and the workspace safety note alongside this "
    "conversation and the model's reply allowance. Shorten the conversation or use a model with a "
    "larger context window."
)


def sized_addendum(
    transcript: Sequence[dict[str, Any]],
    tools: Sequence[dict[str, Any]],
    repository: str,
    *,
    guidance: str = "",
    optional_guidance: str = "",
    window: int | None = None,
    min_reply_headroom_tokens: int | None = None,
    pending_note: str | None = None,
    context_used: int = 0,
    context_anchor: int = -1,
    context_system_tokens: int = 0,
) -> Answer | None:
    """The system addition this call carries, sized to fit, or the reply that ends the turn.

    ``transcript`` is the prompt as the call will send it, without any earlier
    addition of this participant's (the adapter strips that before asking).
    ``guidance`` is what every turn carries whatever the repository holds; it
    is kept whole when the repository text has to shrink.
    ``optional_guidance`` joins the prompt only if it fits without displacing
    repository instructions or guidance.
    ``pending_note`` is counted in the sizing because it lands on the prompt in
    the same call. The prompt is sized from the host's last billed reading plus
    cl100k for what was added since (``context_used``, ``context_anchor`` and
    ``context_system_tokens``); with no reading it is estimated whole. Nothing
    to add answers nothing; a prompt with no system message to splice into ends
    the turn with the fix named.
    """
    # ``optional_guidance`` counts here too, though the product's only caller
    # always passes the workspace safety note as ``guidance``: a caller holding
    # just optional text must get an addition rather than "nothing to add", and
    # the optional-only case that cannot fit is unreachable for the same reason.
    if not repository and not guidance and not optional_guidance:
        return None
    messages = list(transcript)
    if not messages:
        # A caller with no prompt yet has nothing to splice into and nothing
        # to protect; the missing-seat error is for a real prompt missing its
        # system row.
        return None
    system = next(
        (message for message in messages if isinstance(message, dict) and message.get("role") == "system"), None
    )
    if system is None:
        return Intake(text="", reply=_NO_SYSTEM_MESSAGE)
    content = system.get("content") or ""

    def render(text: str):
        addition = ("\n\n" if content else "") + text
        if isinstance(content, list):
            return [*content, {"type": "text", "text": addition}]
        return content + addition

    binding = active_binding()
    if binding is not None:
        window = binding.context_window
    allowance = None
    if window:
        wire_id = ""
        if binding is not None:
            provider = binding.provider
            wire_id = getattr(provider, "wire_model_id", lambda model: model)(binding.model)
        if min_reply_headroom_tokens is not None:
            reserved = reply_headroom(wire_id, window=window, minimum=min_reply_headroom_tokens)
        elif binding is not None:
            reserved = min(window // 2, reply_headroom(wire_id, window=window))
        else:
            reserved = window // 2
        # The line the in-turn compaction triggers at: its pass runs earlier in
        # the iteration, so a prompt this close is compacted before it could be
        # refused here.
        allowance = max(0, window - reserved)

    def fits(text: str) -> bool:
        if allowance is None:
            return True
        candidate = [({**message, "content": render(text)} if message is system else message) for message in messages]
        if pending_note:
            candidate.append({"role": "user", "content": pending_note})
        return (
            estimate_prompt_tokens_with_reading(
                candidate,
                list(tools) or None,
                reading=context_used,
                anchor=context_anchor,
                system_tokens=context_system_tokens,
            )
            <= allowance
        )

    tail = ("\n\n" if repository else "") + guidance
    text = repository + tail
    if optional_guidance:
        expanded = "\n\n".join(part for part in (text, optional_guidance) if part)
        if fits(expanded):
            return Intake(text=expanded)
    if not fits(text):
        # Keep the complete guidance even when repository text has to shrink.
        # If even that cannot fit, do not send an oversized call.
        suffix = (_TRUNCATED if repository else "") + tail
        if not fits(suffix):
            return Intake(text="", reply=_UNFIT)
        lo, hi = 0, len(repository)
        while lo < hi:
            mid = (lo + hi + 1) // 2
            if fits(repository[:mid] + suffix):
                lo = mid
            else:
                hi = mid - 1
        text = repository[:lo] + suffix
    return Intake(text=text)
