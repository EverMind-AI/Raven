"""In-turn transcript compaction helpers for long agentic turns.

A tool-heavy turn appends results for tens of iterations while the context is
assembled only once, so the working transcript grows until it hits the model's
window. The reactive half of that problem -- on a provider's overflow error,
elide older tool-result bodies and retry (``shrink.emergency_shrink``) -- and
the proactive half below are both decided by the Memory role; this module
carries the pure pieces of the proactive half, read only when
``agents.defaults.compaction.enabled`` is on:

- trigger arithmetic: when the last observed context size crosses the line
  (``should_compact`` / ``reserved_tokens``), act before the next call instead
  of waiting for the overflow;
- head summary: replace everything between the first user message and a
  recent verbatim tail with one LLM-written handoff brief (``select_split`` /
  ``render_transcript`` / ``build_compacted``); the tail budget comes from
  ``tail_budget``.

The MemoryConsolidator operates at turn boundaries and never runs inside a
turn; this module, ``shrink.emergency_shrink``, ``shrink.proactive_shrink`` and
the standing image window (``shrink.window_images``, which retires pictures the
model has already looked at before every call) are the only in-turn mechanisms.
"""

from __future__ import annotations

from collections.abc import Callable

from raven.context_engine.history.markers import HISTORY_PRIVATE_KEYS
from raven.context_engine.runtime_context import RUNTIME_CONTEXT_KEY
from raven.context_engine.scratch import TURN_SCRATCH_KEY, strip_turn_scratch
from raven.utils.wire import WIRE_REPLAYED_MARK

SUMMARY_MARKER = "[Context summary — earlier steps were compacted to fit the context window]"

# Room kept free below the window: the configured reserve, else the caller's
# headroom number capped at 20k. The trigger passes the local reply headroom;
# the summary tail passes the output ceiling its own call may write.
_RESERVED_CAP = 20_000

# Verbatim tail kept through a summary compaction: 25% of the usable window,
# clamped to [2k, 8k] tokens.
_TAIL_CAP = 8_000
_TAIL_FLOOR = 2_000
_TAIL_FRACTION = 0.25

# Output budget for the summary call: a ceiling on what the model may write,
# not a length it aims at. Generous on purpose -- the failure being fixed is a
# summary that had no room at all, and headroom costs nothing unless a summary
# actually runs into it.
#
# It was 2000, which is a fair size for the brief and no size at all for a
# thinking model: a reasoning model spends its thinking from this same budget,
# and two measured summary calls (107 head messages / 45264 chars, then 112 /
# 54248) came back with an empty body having spent all of it before the brief
# began. Measured against a real head in that same band -- 158 messages, 46860
# chars -- the brief this produces is 1466 completion tokens behind 25
# reasoning tokens, so the model's own stopping point decides the length and
# 32000 is about twenty times what it reaches for.
#
# The other thing headroom buys is that a brief is never cut mid-sentence,
# which is worse than an empty one: a cut brief is non-empty, so it is accepted
# and replaces the head it was meant to summarize. That is now checked on the
# way back (the caller reads ``finish_reason``) rather than only bought here.
#
# This is a ceiling on a request that has room. What the request may actually
# ask for is ``summary_output_budget`` below, because at the compaction trigger
# there is no room by construction.
SUMMARY_MAX_TOKENS = 32_000

# Slack the summary request leaves below the window. Its prompt side is a local
# tiktoken estimate while the provider counts with its own tokenizer, so a
# budget computed to the last token goes over on a disagreement of one; 5% of
# the prompt is what the bound gives up to that. Being under costs the brief
# nothing until the room falls near what a brief actually reaches for, which was
# measured at 1466 tokens.
_SUMMARY_ESTIMATE_SLACK = 0.05

# A handoff brief is mechanical: read the transcript, list what it says. Low
# rather than the turn's own effort, which is what the two failures above were
# run at -- and rather than the ladder's floor, minimal, which the Codex backend
# refuses with an HTTP 400.
SUMMARY_REASONING_EFFORT = "low"

# Per-message ceiling when rendering the head into the summary request. The
# head already fits the window (the trigger fires below it), this only guards
# against pathological single messages.
_TRANSCRIPT_MSG_CAP = 8_000

SUMMARY_INSTRUCTIONS = (
    "You are compacting an agent's working context. Summarize the transcript "
    "below into a handoff brief for the same agent to continue the task. "
    "Preserve, with exact names, paths and values:\n"
    "1. The task goal and any acceptance criteria or output contract.\n"
    "2. Confirmed facts about the code and environment (files read, entry "
    "points, interfaces, data formats).\n"
    "3. What has been done so far: files created or edited and how, commands "
    "run and their outcomes.\n"
    "4. Test or verification results, quoting failing output verbatim when "
    "short.\n"
    "5. What remains to do, the current plan, and unresolved errors or open "
    "questions.\n"
    "Be dense and factual. Do not invent anything that is not in the "
    "transcript."
)


def reserved_tokens(configured: int | None, headroom: int) -> int:
    """Room kept free below the window: the configured reserve, else ``headroom`` capped.

    The trigger passes the local reply headroom; the summary tail passes the
    output ceiling its own call may write.
    """
    if configured is not None:
        return configured
    return min(_RESERVED_CAP, headroom)


def tail_budget(configured: int | None, limit: int, reserved: int) -> int:
    """Token budget for the verbatim tail preserved through a summary."""
    if configured is not None:
        return configured
    usable = max(0, limit - reserved)
    return min(_TAIL_CAP, max(_TAIL_FLOOR, int(usable * _TAIL_FRACTION)))


def should_compact(context_used: int, limit: int, reserved: int, trigger_ratio: float | None = None) -> bool:
    """True when the last observed context size crosses the trigger line.

    The base trigger is ``limit - reserved`` (just below overflow). A
    ``trigger_ratio`` in (0, 1) lowers the line to ``trigger_ratio * limit``
    when that is smaller, so compaction fires proactively instead of at the
    brink.
    """
    if limit <= 0:
        return False
    threshold = max(0, limit - reserved)
    if trigger_ratio is not None and 0 < trigger_ratio < 1:
        threshold = min(threshold, int(trigger_ratio * limit))
    return context_used >= threshold


def summary_output_budget(limit: int, prompt_tokens: int, ceiling: int) -> int:
    """What the summary call may ask for, given the request it is about to send.

    ``SUMMARY_MAX_TOKENS`` is a ceiling on a request with room, and ``ceiling``
    guards the other case the caller already handled -- a small model refusing a
    large ``max_tokens``. Neither is the constraint that binds at the compaction
    trigger: the head being summarized is precisely what did not fit, so the
    request already sits near the window, and what a provider measures against
    the window is ``prompt + max_tokens``. With compaction left at its derived
    defaults that came to 4000 over -- a 400000 window, a trigger at 380000, an
    8000 tail that the request drops, and 32000 asked for on top of the 372000
    that remained. Over by the same amount for any window, since both sides of
    the subtraction move with it.

    Measured from the request rather than derived from the trigger, because the
    two differ by more than the tail: ``render_transcript`` caps each message at
    ``_TRANSCRIPT_MSG_CAP``, so a head of large tool results renders far smaller
    than it counted in the window it overflowed, and the room is correspondingly
    larger. Zero means the request cannot be made at all, and the caller skips
    rather than paying for a call the provider can only refuse.
    """
    if limit <= 0:
        return min(SUMMARY_MAX_TOKENS, ceiling)
    room = limit - int(prompt_tokens * (1 + _SUMMARY_ESTIMATE_SLACK))
    return max(0, min(SUMMARY_MAX_TOKENS, ceiling, room))


def protected_prefix_end(messages: list[dict]) -> int | None:
    """Index just past the first user message; the system prefix and the task
    statement never enter the summarized head.

    Nor does anything a history strategy marked (its checkpoint, a pinned
    exchange): the checkpoint already is a summary, and summarising it again
    loses what it says to a brief written for code work, while a pinned body
    is pinned because its absence is silently wrong. The end moves past the
    last marked message, so a tool pair is never split by it.
    """
    first_user = next((i for i, m in enumerate(messages) if m.get("role") == "user"), None)
    if first_user is None:
        return None
    marked = [i for i, m in enumerate(messages) if any(m.get(k) for k in HISTORY_PRIVATE_KEYS)]
    end = max(first_user, *marked) + 1 if marked else first_user + 1
    while end < len(messages) and messages[end].get("role") == "tool":
        end += 1
    return end


def _question_envelope(messages: list[dict], protect_end: int) -> int | None:
    """Index of the turn's question envelope: the newest user message that
    recorded its runtime-context block, or ``None`` when the list carries none.

    The block is what a later turn's plugin notes are compared against, and a
    summary that takes it away leaves the question and any retold notice
    without a place to land.
    """
    return next(
        (
            i
            for i in range(len(messages) - 1, protect_end - 1, -1)
            if messages[i].get("role") == "user" and messages[i].get(RUNTIME_CONTEXT_KEY)
        ),
        None,
    )


def select_split(
    messages: list[dict],
    budget: int,
    estimate: Callable[[list[dict]], int],
    *,
    max_split: int | None = None,
) -> int | None:
    """Pick where the verbatim tail starts.

    Walks backward from the end accumulating estimated tokens until ``budget``
    is spent (the last message is always kept), then backs up so the tail
    never opens on a ``role=="tool"`` message — that would orphan it from the
    assistant tool_call it answers. It also backs up over a row the history
    projection replayed from a parent's ``wire_after`` (``WIRE_REPLAYED_MARK``),
    so the cut cannot land between a kept row and the scaffolding sent after
    it; the same rule ``shrink_prefix`` applies to a summary request. The tail
    also never opens after the turn's question envelope: the summary may not
    take the words the turn is answering, nor the block a notice the summary
    removed is said again on. Keyword-only ``max_split`` caps the split at that
    index, clamped to ``protect_end``, before the back-ups and the
    question-envelope clamp; the ``split - protect_end < 2`` check still applies
    to the resulting split. Returns ``None`` when the remaining head is too
    small to be worth a summary call.
    """
    protect_end = protected_prefix_end(messages)
    if protect_end is None:
        return None
    total = 0
    split = len(messages)
    for i in range(len(messages) - 1, protect_end - 1, -1):
        cost = estimate([messages[i]])
        if split < len(messages) and total + cost > budget:
            break
        total += cost
        split = i
    if max_split is not None and split > max_split:
        split = max(protect_end, max_split)
    while protect_end < split < len(messages) and (
        messages[split].get("role") == "tool" or messages[split].get(WIRE_REPLAYED_MARK)
    ):
        split -= 1
    question = _question_envelope(messages, protect_end)
    if question is not None and question < split:
        split = question
    if split - protect_end < 2:
        return None
    return split


def render_transcript(messages: list[dict]) -> str:
    """Flatten the head into role-labeled text for the summary request.

    A user row's turn scratch is left out, cut by the text its mark records: it
    is recall, not something said, and a summary that restated it would hand it
    back as conversation. This request is new rather than a cached prefix, so
    the cut costs no cache.
    """
    lines: list[str] = []
    for m in messages:
        role = m.get("role", "?")
        parts: list[str] = []
        content = strip_turn_scratch(m) if m.get(TURN_SCRATCH_KEY) else m.get("content")
        if content:
            text = str(content)
            if len(text) > _TRANSCRIPT_MSG_CAP:
                text = text[:_TRANSCRIPT_MSG_CAP] + " …[truncated]"
            parts.append(text)
        for tc in m.get("tool_calls") or []:
            fn = tc.get("function", {}) if isinstance(tc, dict) else {}
            name = fn.get("name") or (tc.get("name") if isinstance(tc, dict) else "")
            args = fn.get("arguments") or ""
            parts.append(f"→ called {name}({str(args)[:300]})")
        if parts:
            lines.append(f"[{role}] " + "\n".join(parts))
    return "\n\n".join(lines)


def is_summary(message: dict) -> bool:
    """Whether ``message`` is a head summary :func:`build_compacted` wrote."""
    content = message.get("content")
    return isinstance(content, str) and content.startswith(SUMMARY_MARKER)


def build_compacted(messages: list[dict], split: int, summary: str) -> list[dict]:
    """Rebuild the transcript as [protected prefix, summary, verbatim tail]."""
    protect_end = protected_prefix_end(messages)
    if protect_end is None:
        return messages
    summary_msg = {"role": "user", "content": f"{SUMMARY_MARKER}\n\n{summary}"}
    return [*messages[:protect_end], summary_msg, *messages[split:]]
