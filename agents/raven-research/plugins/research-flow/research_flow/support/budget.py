"""Token accounting shared by the flow's budget-aware gates.

``usage_tokens`` reads one response's reported usage, including prompt cache,
tolerating ``LLMResponse``-shaped objects and plain dicts, and answering 0 for
anything it cannot read. The budget note and the spin breaker both size their
decisions from it.
"""

from __future__ import annotations

# Same window reading as the agent loop (``_shared.py:_window_reading``): the
# counters are summed and a reported ``total_tokens`` is ignored, so a provider
# whose total leaves the cache out cannot undercount the window here.
# A cache counter that cannot be read (wrong type, numeric junk, non-finite)
# (or negative, or boolean) counts as 0 on its own instead of blinding the
# whole reading.
_CACHE_COUNTERS = ("cache_read_input_tokens", "cache_creation_input_tokens")


def _optional_int(value: object) -> int:
    if isinstance(value, bool):
        return 0
    try:
        return max(int(value or 0), 0)
    except (TypeError, ValueError, OverflowError):
        return 0


def usage_tokens(response: object) -> int:
    usage = getattr(response, "usage", None)
    if usage is None and isinstance(response, dict):
        usage = response.get("usage")
    if not isinstance(usage, dict):
        return 0
    try:
        used = int(usage.get("prompt_tokens", 0) or 0) + int(usage.get("completion_tokens", 0) or 0)
    except (TypeError, ValueError, OverflowError):
        return 0
    # Same reading as the agent loop (_shared.py, recovery.py): only an explicit
    # falsy flag means prompt_tokens excludes the cache.
    if not usage.get("prompt_tokens_include_cache", True):
        used += sum(_optional_int(usage.get(key)) for key in _CACHE_COUNTERS)
    return used


__all__ = ["usage_tokens"]
