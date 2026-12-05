"""Token accounting shared by the flow's budget-aware gates.

``usage_tokens`` reads one response's reported usage, including prompt cache,
tolerating ``LLMResponse``-shaped objects and plain dicts, and answering 0 for
anything it cannot read. The budget note and the spin breaker both size their
decisions from it.
"""

from __future__ import annotations

from raven.providers.usage import normalize_usage

# normalize_usage reads int counters only; coerce them like the plain path does.
# An unreadable optional counter (total or cache) counts as 0 on its own instead
# of blinding the whole reading.
_OPTIONAL_COUNTERS = (
    "total_tokens",
    "cache_read_input_tokens",
    "cache_creation_input_tokens",
)


def _optional_int(value: object) -> int:
    try:
        return int(value or 0)
    except (TypeError, ValueError):
        return 0


def usage_tokens(response: object) -> int:
    usage = getattr(response, "usage", None)
    if usage is None and isinstance(response, dict):
        usage = response.get("usage")
    if not isinstance(usage, dict):
        return 0
    # Same reading as the agent loop (_shared.py, recovery.py): only an explicit
    # falsy flag means prompt_tokens excludes the cache.
    if not usage.get("prompt_tokens_include_cache", True):
        try:
            counts = {
                "prompt_tokens": int(usage.get("prompt_tokens", 0) or 0),
                "completion_tokens": int(usage.get("completion_tokens", 0) or 0),
            }
        except (TypeError, ValueError):
            return 0
        counts.update({key: _optional_int(usage.get(key)) for key in _OPTIONAL_COUNTERS})
        return normalize_usage({**usage, **counts})["total_tokens"]
    try:
        prompt = int(usage.get("prompt_tokens", 0) or 0)
        completion = int(usage.get("completion_tokens", 0) or 0)
    except (TypeError, ValueError):
        return 0
    return prompt + completion


__all__ = ["usage_tokens"]
