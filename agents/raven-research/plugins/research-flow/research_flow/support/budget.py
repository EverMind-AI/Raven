"""Token accounting shared by the flow's budget-aware gates.

``usage_tokens`` reads one response's reported usage, including prompt cache,
tolerating ``LLMResponse``-shaped objects and plain dicts, and answering 0 for
anything it cannot read. The budget note and the spin breaker both size their
decisions from it.
"""

from __future__ import annotations

from raven.providers.usage import normalize_usage

# normalize_usage reads int counters only; coerce them like the plain path does.
_COUNTERS = (
    "prompt_tokens",
    "completion_tokens",
    "total_tokens",
    "cache_read_input_tokens",
    "cache_creation_input_tokens",
)


def usage_tokens(response: object) -> int:
    usage = getattr(response, "usage", None)
    if usage is None and isinstance(response, dict):
        usage = response.get("usage")
    if not isinstance(usage, dict):
        return 0
    if usage.get("prompt_tokens_include_cache") is False:
        try:
            counts = {key: int(usage.get(key) or 0) for key in _COUNTERS}
        except (TypeError, ValueError):
            return 0
        return normalize_usage({**usage, **counts})["total_tokens"]
    try:
        prompt = int(usage.get("prompt_tokens", 0) or 0)
        completion = int(usage.get("completion_tokens", 0) or 0)
    except (TypeError, ValueError):
        return 0
    return prompt + completion


__all__ = ["usage_tokens"]
