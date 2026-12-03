"""When a repeated tool failure is a stuck loop, and what to say about it.

The agent loop injects a change-approach nudge after the same tool fails the
same way several turns running. Two judgements decide whether that helps: which
failures are deterministic enough to count at all (a 429 clears itself), and
what counts as "the same failure" (two different errors mean the model is still
adapting). Both live here rather than in the loop, which only does the counting.
"""

from __future__ import annotations

import json
import re

# Failure markers a plain retry would likely clear — these must NOT count toward
# the tool-failure-loop streak (nudging on a 429 that self-heals is just noise).
_TRANSIENT_FAILURE_MARKERS = (
    "429",
    "rate limit",
    "timed out",
    "timeout",
    "no healthy upstream",
    "502",
    "503",
)
# Successful-but-empty results: the tool ran fine and just found nothing. A
# repeated empty search is legitimate exploration, not a stuck dead call, so it
# must NOT count toward the failure streak.
_EMPTY_SUCCESS_MARKERS = ("no matches found", "no files found")


def _envelope_payload(text: str) -> dict | None:
    """The parsed JSON object at the top of ``text``, or ``None`` if this is not one."""
    if not text.lstrip().startswith("{"):
        return None
    try:
        # No non-dict case to guard: JSON has one shape that opens with a brace, so a
        # payload that both starts with "{" and parses is an object.
        return json.loads(text)
    except (TypeError, ValueError):
        return None


def _payload_error(payload: dict) -> str | None:
    """The top-level ``error`` of an envelope payload, or ``None`` when it carries none."""
    error = payload.get("error")
    return error.strip() if isinstance(error, str) and error.strip() else None


def _envelope_error(text: str) -> str | None:
    """The top-level ``error`` of a JSON envelope, or ``None`` if this is not one.

    One parse, two readers: :func:`is_hard_tool_failure` decides whether an envelope
    counts, and :func:`failure_class` decides what it counts AS. Splitting that decision
    across two different tests is what let the first of them start counting envelopes
    while the second still read them as undifferentiated text.
    """
    payload = _envelope_payload(text)
    return _payload_error(payload) if payload is not None else None


def failure_class(model_text: str) -> str:
    """Which kind of failure this is, for streak accounting.

    Coarse on purpose: the streak asks "is the model repeating the same dead
    call", and two different errors from one tool mean it is still adapting.
    Counting them together fires the nudge at a model that is working through
    a problem, which is the opposite of what the nudge is for.

    A JSON envelope is classified by its own ``error`` string rather than by the
    ladder below, which cannot see into one: the whole payload starts with ``{`` and
    spells the key ``"error":``, so every envelope failure falls through to ``other``
    and a blocked URL, a spent key and a reader's HTTP status all become one streak.
    Two of those in a row would fire the nudge at a model that changed both its cause
    and its approach, which is the case this function exists to keep apart.

    The envelope class is the error text itself, not a bucket, and that is the one
    place coarseness buys nothing. Coarseness is for model-facing prose, which varies
    without meaning anything; an envelope's ``error`` is written by the tool from a
    small fixed vocabulary, so equal strings really are the same failure and different
    ones really are different.

    That vocabulary is a convention its producers keep, not something this module can
    enforce: nothing here can stop a tool interpolating an exception into ``error``,
    and a writer that does splits one repeated cause into a class per host, so the
    streak never reaches the nudge. The variable parts a page brings with it -- the
    URL, the host, the exception's own text -- therefore belong in the envelope's other
    keys, and this one carries only what a reader could enumerate. The failure mode is
    the mirror of the one above: there, distinct causes counted as one; here, one cause
    counts as many.
    """
    if (error := _envelope_error(model_text)) is not None:
        return f"envelope:{' '.join(error.lower().split())[:120]}"
    low = model_text[:200].lower()
    if "[truncated]" in low:
        return "truncated"
    if "[incomplete arguments]" in low:
        # Its own class, not "truncated": the cause is undecided, and the nudge
        # that fires on a streak has to stay undecided with it.
        return "incomplete_arguments"
    if "[invalid arguments]" in low:
        # Its own class, not "schema": a model that sent malformed JSON and
        # then sent a well-formed call missing a field has changed what it is
        # doing, which is the distinction this key exists to make.
        return "invalid_arguments"
    if "invalid parameters" in low:
        return "schema"
    if "not found" in low or "is not available" in low:
        # Both spellings of a name that did not resolve. ``ToolRegistry``
        # answers a miss with "is not available", because it cannot tell a
        # hallucinated name from a tool whose MCP server was unloaded mid-turn
        # and will not accuse the model of either.
        return "not_found"
    if "permission" in low or "denied" in low:
        return "denied"
    if "timed out" in low:
        return "timeout"
    return "other"


def is_hard_tool_failure(result: object) -> bool:
    """True for a deterministic tool failure (recurs on an identical retry).

    False for success or a transient/retryable error. Used to decide whether a
    repeated identical tool call is a stuck loop worth breaking.
    """
    s = str(result)
    low = s.lower()
    if any(m in low for m in _TRANSIENT_FAILURE_MARKERS):
        return False
    if s.strip().rstrip(".").lower() in _EMPTY_SUCCESS_MARKERS:
        return False
    # A JSON envelope carrying a top-level ``error``. ``web_fetch`` returns one for
    # every deterministic failure it has -- a spent API quota, a rejected URL, a reader
    # HTTP error -- and none of them are caught by the textual tests below, because the
    # payload starts with ``{`` and spells the key ``"error":`` rather than ``error:``.
    # That made this predicate, the only tool-failure circuit breaker in the loop, blind
    # to the entire reader path. Worse than not firing: a failed fetch read as a success
    # and reset the streak ``web_search`` had already accumulated. Transient markers are
    # tested above, so a 429 or a timeout inside the envelope still reads as retryable;
    # a producer that knows its failure clears on a retry can also mark the envelope
    # ``retryable``. Only an explicit ``true`` counts, so an unmarked envelope keeps the
    # deterministic verdict and this stays a narrowing, never a blanket relaxation.
    payload = _envelope_payload(s)
    if payload is not None and _payload_error(payload) is not None:
        return payload.get("retryable") is not True
    m = re.search(r"Exit code:\s*(-?\d+)", s)
    if m:
        return m.group(1) != "0"
    # Real not-found failures (file / dir / path / old_text) all start with
    # "Error:" or carry a non-zero exit code, so those are already covered; a
    # bare "not found" scan would only risk flagging successful output that
    # merely mentions the phrase.
    return s.lstrip().startswith("Error") or "error:" in low[:80]


def loop_break_nudge(tool: str, n: int, failure: str = "other", *, suggest_find_skill: bool = False) -> str:
    """Injected when the same tool fails deterministically N times running, so
    the model stops repeating a dead approach instead of adapting.

    Keyed on the failure class as well as the tool, because "change approach"
    is not always somewhere to go. A repeated truncation is a payload that
    keeps outrunning the output limit, and the tool that produced it -- the one
    that writes files -- has no counterpart to switch to; the same turn's
    ``truncation_hint`` has already told the model to call it again in pieces.
    Sending it elsewhere contradicts that. Sending it back with less does not.
    """
    if failure == "truncated":
        return (
            f"[loop] `{tool}` has been cut off at the output limit {n} times in a row. "
            "Splitting it further is the way through, but the pieces are still too big -- "
            "make the next one substantially smaller rather than resending this one."
        )
    if failure == "incomplete_arguments":
        return (
            f"[loop] `{tool}` has come back unparseable {n} times in a row, and which of the "
            "two causes it is has not been established. Change both: send a substantially "
            "smaller payload, and check the argument shape against the tool's schema."
        )
    hint = (
        " If an established method for this kind of task may exist, call "
        "find_skill('<task keywords>') once before the next attempt."
        if suggest_find_skill
        else ""
    )
    return (
        f"[loop] `{tool}` has failed {n} times in a row with the same kind of error. "
        "Stop repeating it. The error text above names the actual cause -- read it "
        "and change approach: a different tool, command, or strategy. Do not call it "
        f"again unchanged.{hint}"
    )
