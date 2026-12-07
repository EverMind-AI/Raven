"""Local reply headroom for context assembly and overflow recovery."""

from __future__ import annotations

import threading

DEFAULT_MIN_REPLY_HEADROOM_TOKENS = 4_096
"""The floor, before anything has been learned."""

DEFAULT_OVERFLOW_BACKOFF_TOKENS = 8_192
"""Extra room added per context refusal."""

_lock = threading.Lock()
_required: dict[str, int] = {}


def required_headroom(model: str) -> int:
    """What refusals have taught us this model needs. ``0`` until one lands."""
    return _required.get(model or "", 0)


def reply_headroom(
    model: str,
    *,
    window: int,
    minimum: int = DEFAULT_MIN_REPLY_HEADROOM_TOKENS,
) -> int:
    """Tokens of ``window`` that this turn must not fill with prompt.

    Clamped to the window itself: a hand-configured window smaller than the
    floor would otherwise hand out a negative prompt bound.
    """
    return max(0, min(max(minimum, required_headroom(model)), max(0, window)))


def max_prompt_tokens(
    model: str,
    *,
    window: int,
    minimum: int = DEFAULT_MIN_REPLY_HEADROOM_TOKENS,
) -> int:
    """The prompt bound this policy implies. Never below 1."""
    return max(1, window - reply_headroom(model, window=window, minimum=minimum))


def learn_from_overflow(
    model: str,
    *,
    window: int,
    prompt_tokens: int,
    step: int = DEFAULT_OVERFLOW_BACKOFF_TOKENS,
    required_limit: int | None = None,
) -> int:
    """Reserve more than the room the refused request left, up to half the window.

    ``required_limit`` is the output limit the refused request carried, when known.
    When the refused prompt left less room than that, the reservation reaches
    the limit in one step instead of walking up by ``step``. None keeps the
    step-only learning when no limit is known.
    """
    key = model or ""
    room_left = window - prompt_tokens
    with _lock:
        previous = _required.get(key, 0)
        if room_left <= 0:
            return previous
        if required_limit is not None and room_left < required_limit:
            proposed = max(previous + step, required_limit)
        else:
            proposed = max(previous, room_left) + step
        learned = min(proposed, window // 2)
        _required[key] = learned
        return learned


def reset() -> None:
    """Forget every learned value. For tests -- the table is process state."""
    with _lock:
        _required.clear()


__all__ = [
    "DEFAULT_MIN_REPLY_HEADROOM_TOKENS",
    "DEFAULT_OVERFLOW_BACKOFF_TOKENS",
    "learn_from_overflow",
    "max_prompt_tokens",
    "reply_headroom",
    "required_headroom",
    "reset",
]
