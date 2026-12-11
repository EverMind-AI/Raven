"""The stream's test for a thought that repeats itself, and the stop it leads to."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from raven.agent.loop import recovery
from raven.providers.base import ChatDelta
from raven.providers.reasoning_loop import LOOP_WINDOW_CHARS, REASONING_LOOP, reasoning_loops
from raven.providers.streaming import stream_llm_call

# The shape of the measured loop: one line whose slot changes, until the ceiling.
_LOOP = "".join(f'Need maybe mention "section {i}" from shattered.io. Good.\n' for i in range(400))
_PROSE = Path(recovery.__file__).read_text(encoding="utf-8")


def test_a_templated_line_repeated_is_a_loop():
    assert reasoning_loops(_LOOP)


def test_prose_and_code_are_no_loop_at_any_length():
    assert not any(reasoning_loops(_PROSE[:end]) for end in range(LOOP_WINDOW_CHARS, len(_PROSE), 500))


def test_a_thought_shorter_than_the_window_is_never_judged():
    assert not reasoning_loops(_LOOP[: LOOP_WINDOW_CHARS - 1])


class _Thinking:
    """A provider whose stream thinks in ``pieces`` and then says ``answer``; it counts what it sent.

    ``inline`` puts the pieces in ``content`` -- the shape a model that thinks in
    ``<think>`` tags writes -- instead of the structured reasoning field.
    """

    def __init__(self, pieces: list[str], answer: str = "", inline: bool = False) -> None:
        self.pieces = pieces
        self.answer = answer
        self.inline = inline
        self.sent = 0
        self.closed = False

    async def chat_stream(self, **_kwargs: Any):
        try:
            for piece in self.pieces:
                self.sent += 1
                if self.inline:
                    yield ChatDelta(content=piece)
                else:
                    yield ChatDelta(content=None, reasoning_content=piece)
            if self.answer:
                yield ChatDelta(content=self.answer)
            yield ChatDelta(content=None, finish_reason="length")
        finally:
            self.closed = True


def _pieces(text: str, size: int = 200) -> list[str]:
    return [text[i : i + size] for i in range(0, len(text), size)]


@pytest.mark.asyncio
async def test_a_looping_thought_is_stopped_before_the_ceiling():
    provider = _Thinking(_pieces(_LOOP * 4))

    response = await stream_llm_call(provider, messages=[{"role": "user", "content": "x"}], tools=None, model="m")

    assert response.finish_reason == REASONING_LOOP
    assert response.content == "" and not response.tool_calls
    assert provider.sent < len(provider.pieces) // 2, "the stream was read past the loop"
    assert provider.closed, "the upstream stream was left open"
    assert recovery.looped(response)


@pytest.mark.asyncio
async def test_an_ordinary_thought_runs_to_its_answer():
    provider = _Thinking(_pieces(_PROSE), answer="the answer")

    response = await stream_llm_call(provider, messages=[{"role": "user", "content": "x"}], tools=None, model="m")

    assert response.finish_reason == "length"
    assert response.content == "the answer"
    assert provider.sent == len(provider.pieces)


@pytest.mark.asyncio
async def test_an_inline_thinking_loop_is_stopped_before_the_ceiling():
    """A model that thinks in ``<think>`` content gets the same stop as one that uses the field.

    The opener sits in the first piece and the loop never closes it, the way a
    reply to an output ceiling is cut; the pieces stream as ``content``, so
    before the fix every piece read as the answer and the watch never judged.
    """
    provider = _Thinking(_pieces(f"<think>\n{_LOOP * 4}"), inline=True)

    response = await stream_llm_call(provider, messages=[{"role": "user", "content": "x"}], tools=None, model="m")

    assert response.finish_reason == REASONING_LOOP
    assert provider.sent < len(provider.pieces) // 2, "the stream was read past the loop"
    assert provider.closed, "the upstream stream was left open"
    assert recovery.looped(response)


@pytest.mark.asyncio
async def test_an_inline_loop_is_stopped_when_the_tags_split_across_pieces():
    """The tag reader carries a tag a chunk boundary cuts in half.

    ``_pieces`` cuts every 200 characters, so ``<think>`` and a later
    ``</think>`` land whole pieces apart and the opener itself is split in
    the middle of the first piece.
    """
    body = f"Sure. <think>{_LOOP * 4}</think>\nHere is the answer.\n"
    provider = _Thinking(_pieces(body, size=97), inline=True)

    response = await stream_llm_call(provider, messages=[{"role": "user", "content": "x"}], tools=None, model="m")

    assert response.finish_reason == REASONING_LOOP
    assert provider.sent < len(provider.pieces) // 2, "the stream was read past the loop"


@pytest.mark.asyncio
async def test_an_inline_reply_with_no_think_tags_runs_unchecked():
    """Content without a think tag is the answer, so the stop never fires on it."""
    provider = _Thinking(_pieces(_PROSE), inline=True)

    response = await stream_llm_call(provider, messages=[{"role": "user", "content": "x"}], tools=None, model="m")

    assert response.finish_reason == "length"
    assert provider.sent == len(provider.pieces)
