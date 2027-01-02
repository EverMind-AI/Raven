"""Prompt token estimation: a provider's own counter first, tiktoken as the fallback.

``tiktoken`` is imported here and nowhere else in ``raven.utils``, so a leaf that
wants a safe filename does not pay for an encoding table.
"""

import contextlib
import json
import re
from collections import Counter
from collections.abc import Iterator, Mapping, Sequence
from contextlib import contextmanager
from contextvars import ContextVar
from typing import Any

import tiktoken

from raven.utils.image_store import image_tokens
from raven.utils.images import estimate_content_part_tokens
from raven.utils.wire import TURN_SCRATCH_FIELD, WIRE_AFTER_FIELD, WIRE_CONTENT_FIELD

# A cl100k regex piece cannot cross a newline followed by non-whitespace.
# These boundaries preserve full-prompt tokenization, unlike message boundaries.
_ENCODING_NAME = "cl100k_base"
_TOKEN_BOUNDARY = re.compile(r"(?<=[\r\n])(?=\S)")

# tiktoken's merge loop is quadratic in the length of one regex piece, and an
# unbroken run of one character (padding, a row of ``=``, base64 of zeros, a
# page of blank lines) is one piece: 200,000 of them hold the event loop for
# about twenty seconds. A run of space or non-space longer than this is counted
# in slices of it, which moves the count by a token or two a slice, either way.
# Space is cl100k's: Python's ``\s`` also takes U+001C..U+001F, which cl100k
# glues to the text around them, so those four go with the non-space runs.
_RUN_SLICE = 1_000
_RUN = re.compile(r"[^\S\x1c-\x1f]+|[\S\x1c-\x1f]+")


def encoding() -> tiktoken.Encoding:
    """The cl100k encoding the estimator counts with, without the Python copy of its ranks.

    tiktoken's registered encoding keeps that copy beside the one its core
    encodes with and reads it only to pickle an encoding outside the registry --
    a registered one pickles by name -- so it is dropped once loaded, about
    20 MiB. LiteLLM's import drops the same copy (``litellm_setup``); this drops
    it in a process that never imports LiteLLM.
    """
    enc = tiktoken.get_encoding(_ENCODING_NAME)
    if hasattr(enc, "_mergeable_ranks"):
        with contextlib.suppress(AttributeError):
            del enc._mergeable_ranks
    return enc


def _encoded_len(encoding: tiktoken.Encoding, text: str) -> int:
    """``len(encoding.encode(text))``, with any run past ``_RUN_SLICE`` counted in slices."""
    if len(text) <= _RUN_SLICE:
        return len(encoding.encode(text))
    long_runs = [m for m in _RUN.finditer(text) if m.end() - m.start() > _RUN_SLICE]
    if not long_runs:
        return len(encoding.encode(text))
    total = 0
    pos = 0
    for m in long_runs:
        if m.start() > pos:
            total += len(encoding.encode(text[pos : m.start()]))
        total += sum(
            len(encoding.encode(text[i : min(i + _RUN_SLICE, m.end())])) for i in range(m.start(), m.end(), _RUN_SLICE)
        )
        pos = m.end()
    if pos < len(text):
        total += len(encoding.encode(text[pos:]))
    return total


class _PromptTokenCache:
    def __init__(self) -> None:
        self.counts: Counter[str] = Counter()
        self.costs: dict[str, int] = {}
        self.total = 0
        self.initial_payload: str | None = None

    def clear(self) -> None:
        self.counts.clear()
        self.costs.clear()
        self.total = 0
        self.initial_payload = None

    def count(self, payload: str, encoding: tiktoken.Encoding) -> int:
        if not self.counts:
            if self.initial_payload is None:
                self.total = _encoded_len(encoding, payload)
                self.initial_payload = payload
                return self.total
            if payload == self.initial_payload:
                return self.total
            self.initial_payload = None
            self.total = 0
        counts = Counter(_TOKEN_BOUNDARY.split(payload))
        costs: dict[str, int] = {}
        total = self.total
        for part, count in self.counts.items():
            total -= max(0, count - counts[part]) * self.costs[part]
        for part, count in counts.items():
            cost = self.costs.get(part)
            if cost is None:
                cost = _encoded_len(encoding, part)
            total += max(0, count - self.counts[part]) * cost
            costs[part] = cost
        self.counts, self.costs, self.total = counts, costs, total
        return total


_prompt_cache: ContextVar[_PromptTokenCache | None] = ContextVar("prompt_token_cache", default=None)


@contextmanager
def reuse_prompt_tokenization() -> Iterator[None]:
    """Count the first prompt whole; index fragments only when a trim changes it."""
    token = _prompt_cache.set(_PromptTokenCache())
    try:
        yield
    finally:
        _prompt_cache.reset(token)


def estimate_prompt_tokens(
    messages: list[dict[str, Any]],
    tools: list[dict[str, Any]] | None = None,
) -> int:
    """Estimate prompt tokens with tiktoken."""
    parts: list[str] = []
    extra_tokens = 0
    for msg in messages:
        content = msg.get("content")
        if isinstance(content, str):
            parts.append(content)
        elif isinstance(content, list):
            for part in content:
                if isinstance(part, dict) and part.get("type") == "text":
                    txt = part.get("text", "")
                    if txt:
                        parts.append(txt)
                elif (image_tokens := estimate_content_part_tokens(part)) is not None:
                    extra_tokens += image_tokens
                else:
                    parts.append(json.dumps(part, ensure_ascii=False))
        elif content is not None:
            parts.append(json.dumps(content, ensure_ascii=False))

        for key in ("name", "tool_call_id"):
            value = msg.get(key)
            if isinstance(value, str) and value:
                parts.append(value)
        if msg.get("tool_calls"):
            parts.append(json.dumps(msg["tool_calls"], ensure_ascii=False))
        reasoning = msg.get("reasoning_content")
        if isinstance(reasoning, str) and reasoning:
            parts.append(reasoning)
        if msg.get("thinking_blocks"):
            parts.append(json.dumps(msg["thinking_blocks"], ensure_ascii=False))

    if tools:
        parts.append(json.dumps(tools, ensure_ascii=False))

    payload = "\n".join(parts)
    cache = _prompt_cache.get()
    if not payload:
        if cache is not None:
            cache.clear()
        return extra_tokens
    try:
        enc = encoding()
        text_tokens = _encoded_len(enc, payload) if cache is None else cache.count(payload, enc)
    except Exception:
        if cache is not None:
            cache.clear()
        text_tokens = len(payload) // 4
    return max(1, text_tokens + extra_tokens)


def estimate_message_tokens(message: dict[str, Any]) -> int:
    """Estimate prompt tokens contributed by one persisted message."""
    wire = message.get(WIRE_CONTENT_FIELD)
    content = message.get("content") if wire is None else wire
    parts: list[str] = []
    extra_tokens = image_tokens(message)
    if isinstance(content, str):
        parts.append(content)
    elif isinstance(content, list):
        for part in content:
            if isinstance(part, dict) and part.get("type") == "text":
                text = part.get("text", "")
                if text:
                    parts.append(text)
            elif (part_tokens := estimate_content_part_tokens(part)) is not None:
                extra_tokens += part_tokens
            else:
                parts.append(json.dumps(part, ensure_ascii=False))
    elif content is not None:
        parts.append(json.dumps(content, ensure_ascii=False))

    for key in ("name", "tool_call_id"):
        value = message.get(key)
        if isinstance(value, str) and value:
            parts.append(value)
    if message.get("tool_calls"):
        parts.append(json.dumps(message["tool_calls"], ensure_ascii=False))
    # The runtime lines and the turn scratch are filed beside a user message's
    # words and put back when it is replayed (raven.context_engine.runtime_context),
    # so a filed message costs them too. The scratch's parts and item keys are
    # records of it, never sent.
    for filed in (message.get("runtime_context"), message.get(TURN_SCRATCH_FIELD)):
        if isinstance(filed, str) and filed:
            parts.append(filed)
    reasoning = message.get("reasoning_content")
    if isinstance(reasoning, str) and reasoning:
        parts.append(reasoning)
    if message.get("thinking_blocks"):
        parts.append(json.dumps(message["thinking_blocks"], ensure_ascii=False))

    wire_after = message.get(WIRE_AFTER_FIELD)
    wire_tokens = 0
    if isinstance(wire_after, list):
        # Counted ungated. This function sees one row and no receiving model, and
        # the ledger keeps a price across turns while a session can switch models
        # in the middle: pricing by one model's gates would under-count under the
        # next. Over-counting a carrier a blind model is not sent is the budget's
        # safe direction.
        wire_tokens = sum(estimate_message_tokens(row) for row in wire_after if isinstance(row, dict))

    payload = "\n".join(parts)
    if not payload:
        return max(1, extra_tokens + wire_tokens)
    try:
        enc = encoding()
        text_tokens = _encoded_len(enc, payload)
    except Exception:
        text_tokens = len(payload) // 4
    return max(1, text_tokens + extra_tokens + wire_tokens)


CONTEXT_USED_KEY = "_context_used"
"""The private key a model call's window reading is stamped under on the row it ended at."""


def context_used_anchor(messages: Sequence[Mapping[str, Any]] | None, reading: int) -> int:
    """Index of the newest row stamped with ``reading``, or -1 when none carries it."""
    if not reading or reading <= 0 or not messages:
        return -1
    for index in range(len(messages) - 1, -1, -1):
        row = messages[index]
        if isinstance(row, Mapping) and row.get(CONTEXT_USED_KEY) == reading:
            return index
    return -1


def estimate_prompt_tokens_with_reading(
    messages: Sequence[Mapping[str, Any]],
    tools: Sequence[Mapping[str, Any]] | None = None,
    *,
    reading: int = 0,
    anchor: int = -1,
    system_tokens: int = 0,
) -> int:
    """Size a prompt from the last provider reading plus cl100k for what is new.

    ``reading`` is the provider's count for the last call -- its prompt and the
    reply it returned -- and it covers every row through ``anchor``, including
    the system message whose cl100k estimate was ``system_tokens`` (0 when the
    reading covered the transcript's current system message as it stands). Rows
    after the anchor and a rewritten system message are estimated with cl100k
    and added; the tool schemas are taken as billed. Without a reading or the
    row it was stamped on, the whole prompt is estimated.
    """
    rows = list(messages)
    if reading > 0 and 0 <= anchor < len(rows):
        added = estimate_prompt_tokens(rows[anchor + 1 :])
        system = next(
            (row for row in rows[: anchor + 1] if isinstance(row, Mapping) and row.get("role") == "system"),
            None,
        )
        if system is not None and system_tokens > 0:
            added += estimate_prompt_tokens([dict(system)]) - system_tokens
        return max(0, reading + added)
    return estimate_prompt_tokens(rows, list(tools) if tools else None)


def estimate_prompt_tokens_chain(
    provider: Any,
    model: str | None,
    messages: list[dict[str, Any]],
    tools: list[dict[str, Any]] | None = None,
) -> tuple[int, str]:
    """Estimate prompt tokens via provider counter first, then tiktoken fallback."""
    provider_counter = getattr(provider, "estimate_prompt_tokens", None)
    if callable(provider_counter):
        try:
            tokens, source = provider_counter(messages, tools, model)
            if isinstance(tokens, (int, float)) and tokens > 0:
                return int(tokens), str(source or "provider_counter")
        except Exception:
            pass

    estimated = estimate_prompt_tokens(messages, tools)
    if estimated > 0:
        return int(estimated), "tiktoken"
    return 0, "none"


__all__ = [
    "CONTEXT_USED_KEY",
    "context_used_anchor",
    "estimate_message_tokens",
    "estimate_prompt_tokens",
    "estimate_prompt_tokens_chain",
    "estimate_prompt_tokens_with_reading",
    "reuse_prompt_tokenization",
]
