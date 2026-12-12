"""Telling a thought that has started repeating itself from one still going somewhere.

A model can fall into a loop inside its reasoning and keep writing one templated line
until the output ceiling stops it, minutes later and with nothing to show. The stream
is the only place that can stop it sooner, so this answers one question for it, on the
tail of the thought so far: does that stretch repeat itself? Repetition is judged by
how well the stretch compresses, which catches a template whose slot changes from line
to line as well as a line repeated verbatim.

The thought is read from the structured reasoning field when the backend has one, and
from inside ``<think>`` tags in the content when it has not: a model that thinks inline
would otherwise set ``answering`` on its first chunk and run to the ceiling unchecked.
The deltas still pass through untouched -- the classification is on the side, for the
watch only.
"""

from __future__ import annotations

import re
import zlib
from collections.abc import AsyncGenerator
from contextlib import aclosing

from loguru import logger

from raven.providers.base import ChatDelta

#: The finish of a call stopped while its thought was repeating itself, before any answer or tool call.
REASONING_LOOP = "reasoning_loop"

#: What the step is asked again with once a looping thought is dropped; re-fed, the thought is continued.
LOOP_REDIRECT_NOTE = (
    "Your last reasoning went in circles and was discarded. Do not reason it through again: take "
    "the next step now. If what you have gathered answers the task, write the answer; otherwise "
    "call the one tool you still need."
)
#: How many times one turn asks a step again after its thought looped.
MAX_LOOP_REDIRECTS = 1

# Measured on 2026-11-26: four MiroThinker-2.0 loops ("Need maybe mention X from Y.
# Good." to the 32768-token ceiling) compressed to 0.04-0.13 of their bytes over this
# window, while 18 ordinary thoughts and 49 delivered reports never went below 0.34.
LOOP_WINDOW_CHARS = 8000
LOOP_CHECK_EVERY_CHARS = 1000
LOOP_MAX_COMPRESSION = 0.15


def reasoning_loops(thought: str) -> bool:
    """Whether the last ``LOOP_WINDOW_CHARS`` of ``thought`` repeat themselves."""
    if len(thought) < LOOP_WINDOW_CHARS:
        return False
    tail = thought[-LOOP_WINDOW_CHARS:].encode("utf-8", errors="replace")
    return len(zlib.compress(tail, 6)) / len(tail) < LOOP_MAX_COMPRESSION


class LoopWatch:
    """Reads a thought as it streams and says when to stop it, checking every ``LOOP_CHECK_EVERY_CHARS``."""

    def __init__(self) -> None:
        self._parts: list[str] = []
        self._chars = 0
        self._check_at = LOOP_WINDOW_CHARS

    def stop(self, piece: str, *, answering: bool) -> bool:
        """Take ``piece`` of the thought; True when the thought now loops and no answer has begun."""
        self._parts.append(piece)
        self._chars += len(piece)
        if answering or self._chars < self._check_at:
            return False
        self._check_at = self._chars + LOOP_CHECK_EVERY_CHARS
        if not reasoning_loops("".join(self._parts)):
            return False
        logger.warning("the model's reasoning is repeating itself after {} chars; stopping the call", self._chars)
        return True


#: The inline think spellings, the same shape ``raven.providers.reasoning`` pairs.
_THINK_NAME = r"(?:think|thinking|reasoning)"
_NAMESPACE = r"(?:[a-z][\w.-]{0,15}:)?"
_OPENER_RE = re.compile(rf"<{_NAMESPACE}(?P<name>{_THINK_NAME})>", re.IGNORECASE)
# The same case folding as the tag grammar, so a cut mid-tag holds whatever a
# complete tag would still accept (a Kelvin-sign namespace char folds in too).
_HELD_BACK_RE = re.compile(r"</?(?:[a-z][\w.:-]*)?", re.IGNORECASE)
_CLOSING_TAG_TAIL_RE = re.compile(rf"</{_NAMESPACE}{_THINK_NAME}>\Z", re.IGNORECASE)
_HOLD_LIMIT = 40


def _closer_re(name: str) -> re.Pattern[str]:
    return re.compile(rf"</(?:[a-z][\w.-]{{0,15}}:)?{re.escape(name)}>", re.IGNORECASE)


_CLOSERS: dict[str, re.Pattern[str]] = {}


class _InlineThink:
    """Split a content stream at the inline think tags, one chunk at a time.

    ``feed`` yields ``(in_thought, text)`` runs as the tags resolve. An opener
    puts the reader inside the block until the nearest same-name closer. A tag
    a chunk boundary cuts in half is held back -- a suffix of ``<`` with no
    ``>`` that a tag could still grow from -- and settles with the next chunk,
    so a split tag reads as one tag. Everything before an opener and after a
    closer is spoken.

    Like the whole-text ``think_blocks`` pairing, a nested same-name opener
    does not extend the block: the nearest matching closer ends the thought
    run. That is a safe streaming downgrade because it can only miss a later
    loop, never stop a real answer early.
    """

    def __init__(self) -> None:
        self._inside: str | None = None
        self._pending = ""

    def feed(self, chunk: str) -> list[tuple[bool, str]]:
        text = self._pending + chunk
        self._pending = ""
        runs: list[tuple[bool, str]] = []
        at = 0
        while at < len(text):
            if self._inside is None:
                hit = _OPENER_RE.search(text, at)
                if hit is None:
                    # A stray closer stays spoken; reclassifying earlier deltas would require buffering them.
                    break
                if hit.start() > at:
                    runs.append((False, text[at : hit.start()]))
                name = hit.group("name").lower().replace("i̇", "i")
                self._inside = name
                at = hit.end()
            else:
                closer = _CLOSERS.get(self._inside)
                if closer is None:
                    closer = _closer_re(self._inside)
                    _CLOSERS[self._inside] = closer
                hit = closer.search(text, at)
                if hit is None:
                    break
                runs.append((True, text[at : hit.end()]))
                self._inside = None
                at = hit.end()
        tail = text[at:]
        if tail:
            held = self._hold(tail)
            if held is not None:
                self._pending = held
                tail = tail[: len(tail) - len(held)]
            if tail:
                runs.append((self._inside is not None, tail))
        return runs

    def _hold(self, tail: str) -> str | None:
        """The tail suffix a later chunk could still turn into a tag, or None to emit it all."""
        at = tail.rfind("<")
        if at == -1 or len(tail) - at > _HOLD_LIMIT or ">" in tail[at + 1 :]:
            return None
        return tail[at:] if _HELD_BACK_RE.fullmatch(tail[at:]) else None


async def stop_looping_thought(stream: AsyncGenerator[ChatDelta, None]) -> AsyncGenerator[ChatDelta, None]:
    """Pass ``stream`` through, ending it on a ``REASONING_LOOP`` finish once its thought loops unanswered.

    Left alone, a looping thought runs to the output ceiling (182-200 s a call, measured).
    Ending here closes ``stream``, which lets the server stop generating. The thought
    is the reasoning field's text, or, for a model that thinks in inline ``<think>``
    tags, the content the reader finds inside them; spoken content and tool-call
    deltas start the answer as before. A delta's own spoken content counts before
    its reasoning can stop the call -- the structured reasoning field and the
    reader's inline thought runs alike -- so a delta carrying both keeps
    its answer.
    """
    watch = LoopWatch()
    reader = _InlineThink()
    answering = False
    async with aclosing(stream):
        async for delta in stream:
            answering = answering or bool(delta.tool_call_delta)
            if delta.content:
                runs = reader.feed(delta.content)
                # A delta's spoken runs count before its thought runs are judged,
                # so an answer trailing the closer in the same delta is not lost
                # when the thought before it crosses the window.
                delta_has_spoken = any(not in_thought and text.strip() for in_thought, text in runs)
                for in_thought, text in runs:
                    if not in_thought:
                        # Once spoken content starts the answer, later think tags do not reopen the watch.
                        if text.strip():
                            answering = True
                    else:
                        # The closing tag hands the reply back to the answer; its bytes are
                        # not more thought and must not push the watch past the window.
                        # The tail accepts any think-tag spelling; a mismatched name
                        # (e.g. <think>...</thinking>) is not a real closer for this
                        # block, but stripping it can only undercount (< 30 bytes) and
                        # never triggers an early stop.
                        tail = _CLOSING_TAG_TAIL_RE.search(text)
                        body = text[: tail.start()] if tail else text
                        if body and watch.stop(body, answering=answering or delta_has_spoken):
                            yield ChatDelta(content=None, finish_reason=REASONING_LOOP)
                            return
            piece = getattr(delta, "reasoning_content", None)
            if piece and watch.stop(piece, answering=answering):
                yield ChatDelta(content=None, finish_reason=REASONING_LOOP)
                return
            yield delta
