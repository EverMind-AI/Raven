"""The stream's test for a thought that repeats itself, and the stop it leads to."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from raven.agent.loop import recovery
from raven.providers.base import ChatDelta
from raven.providers.reasoning_loop import LOOP_WINDOW_CHARS, REASONING_LOOP, _InlineThink, reasoning_loops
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
async def test_an_unclosed_thinking_opener_loop_is_stopped_before_the_ceiling():
    provider = _Thinking(_pieces(f"<thinking>\n{_LOOP * 4}"), inline=True)

    response = await stream_llm_call(provider, messages=[{"role": "user", "content": "x"}], tools=None, model="m")

    assert response.finish_reason == REASONING_LOOP
    assert provider.sent < len(provider.pieces) // 2, "the stream was read past the loop"
    assert provider.closed, "the upstream stream was left open"
    assert recovery.looped(response)


@pytest.mark.asyncio
async def test_an_unclosed_reasoning_opener_loop_is_stopped_before_the_ceiling():
    provider = _Thinking(_pieces(f"<reasoning>\n{_LOOP * 4}"), inline=True)

    response = await stream_llm_call(provider, messages=[{"role": "user", "content": "x"}], tools=None, model="m")

    assert response.finish_reason == REASONING_LOOP
    assert provider.sent < len(provider.pieces) // 2, "the stream was read past the loop"
    assert provider.closed, "the upstream stream was left open"
    assert recovery.looped(response)


@pytest.mark.asyncio
async def test_an_inline_loop_is_stopped_when_its_opener_is_split_after_less_than():
    pieces = ["<", "think>\n", *_pieces(_LOOP * 4)]
    provider = _Thinking(pieces, inline=True)

    response = await stream_llm_call(provider, messages=[{"role": "user", "content": "x"}], tools=None, model="m")

    assert response.finish_reason == REASONING_LOOP
    assert provider.sent < len(provider.pieces) // 2, "the stream was read past the loop"
    assert provider.closed, "the upstream stream was left open"


@pytest.mark.asyncio
async def test_an_inline_loop_is_stopped_when_a_mixed_case_opener_is_split_inside_its_name():
    pieces = ["<Th", "InK>\n", *_pieces(_LOOP * 4)]
    provider = _Thinking(pieces, inline=True)

    response = await stream_llm_call(provider, messages=[{"role": "user", "content": "x"}], tools=None, model="m")

    assert response.finish_reason == REASONING_LOOP
    assert provider.sent < len(provider.pieces) // 2, "the stream was read past the loop"
    assert provider.closed, "the upstream stream was left open"


@pytest.mark.asyncio
async def test_an_inline_loop_is_stopped_when_a_reasoning_opener_is_split_inside_its_name():
    pieces = ["<Rea", "soning>\n", *_pieces(_LOOP * 4)]
    provider = _Thinking(pieces, inline=True)

    response = await stream_llm_call(provider, messages=[{"role": "user", "content": "x"}], tools=None, model="m")

    assert response.finish_reason == REASONING_LOOP
    assert provider.sent < len(provider.pieces) // 2
    assert provider.closed


@pytest.mark.asyncio
async def test_an_inline_loop_is_stopped_when_a_thinking_opener_is_split_inside_its_name():
    pieces = ["<Th", "inking>\n", *_pieces(_LOOP * 4)]
    provider = _Thinking(pieces, inline=True)

    response = await stream_llm_call(provider, messages=[{"role": "user", "content": "x"}], tools=None, model="m")

    assert response.finish_reason == REASONING_LOOP
    assert provider.sent < len(provider.pieces) // 2
    assert provider.closed


@pytest.mark.asyncio
async def test_a_spoken_preamble_starts_the_answer_independent_of_chunk_boundaries():
    thought = f"<think>\n{_LOOP * 4}"
    bodies = ((f"Sure. {thought}",), ("Sure. ", "<think>\n", *_pieces(_LOOP * 4)))
    results = []

    for pieces in bodies:
        provider = _Thinking(list(pieces), inline=True)
        response = await stream_llm_call(provider, messages=[{"role": "user", "content": "x"}], tools=None, model="m")
        results.append((response.finish_reason, response.content, provider.sent, len(provider.pieces)))

    assert results[0][:2] == results[1][:2]
    assert results[0][0] == "length"
    assert results[0][1] == f"Sure. {thought}"
    assert results[0][2] == results[0][3]
    assert results[1][2] == results[1][3]


@pytest.mark.asyncio
async def test_a_short_closed_thought_does_not_hide_a_later_unclosed_loop():
    body = f"<think>short</think><think>\n{_LOOP * 4}"
    provider = _Thinking(_pieces(body), inline=True)

    response = await stream_llm_call(provider, messages=[{"role": "user", "content": "x"}], tools=None, model="m")

    assert response.finish_reason == REASONING_LOOP
    assert provider.sent < len(provider.pieces) // 2

    # Losing the first closer would keep the answer in-thought and stop early.
    answered_body = f"<think>short</think>Answer. <think>\n{_LOOP * 4}"
    answered = _Thinking(_pieces(answered_body), inline=True)
    answered_response = await stream_llm_call(
        answered, messages=[{"role": "user", "content": "x"}], tools=None, model="m"
    )

    assert answered_response.finish_reason == "length"
    assert answered_response.content == answered_body
    assert answered.sent == len(answered.pieces)


@pytest.mark.asyncio
async def test_spoken_text_after_a_closed_thought_starts_the_answer():
    body = f"<think>short</think>Here is the answer. <think>\n{_LOOP * 4}"
    provider = _Thinking(_pieces(body), inline=True)

    response = await stream_llm_call(provider, messages=[{"role": "user", "content": "x"}], tools=None, model="m")

    assert response.finish_reason == "length"
    assert response.content == body
    assert provider.sent == len(provider.pieces)


def test_a_closing_tag_run_remains_thought_until_the_closer_finishes():
    reader = _InlineThink()

    assert reader.feed("<think>short</think>after") == [(True, "short</think>"), (False, "after")]


def test_an_orphan_think_closer_is_not_reclassified_as_a_previously_spoken_run():
    reader = _InlineThink()

    assert reader.feed("spoken prefix") == [(False, "spoken prefix")]
    assert reader.feed("</think>") == [(False, "</think>")]
    assert reader.feed("<think>loop") == [(True, "loop")]


@pytest.mark.asyncio
async def test_an_inline_loop_with_mixed_case_think_tags_is_stopped():
    provider = _Thinking(_pieces(f"<THINK>\n{_LOOP * 4}"), inline=True)

    response = await stream_llm_call(provider, messages=[{"role": "user", "content": "x"}], tools=None, model="m")

    assert response.finish_reason == REASONING_LOOP
    assert provider.sent < len(provider.pieces) // 2
    assert provider.closed

    mixed = _Thinking(_pieces(f"<Think>\n{_LOOP * 4}"), inline=True)
    mixed_response = await stream_llm_call(mixed, messages=[{"role": "user", "content": "x"}], tools=None, model="m")

    assert mixed_response.finish_reason == REASONING_LOOP
    assert mixed.sent < len(mixed.pieces) // 2


class _ThinkingThenToolCall:
    def __init__(self, pieces: list[str]) -> None:
        self.pieces = pieces
        self.sent = 0
        self.closed = False

    async def chat_stream(self, **_kwargs: Any):
        try:
            yield ChatDelta(
                content=None,
                tool_call_delta={
                    "tool_calls": [
                        {
                            "id": "call_1",
                            "function": {"name": "web_search", "arguments": '{"query":"x"}'},
                        }
                    ]
                },
            )
            for piece in self.pieces:
                self.sent += 1
                yield ChatDelta(content=piece)
            yield ChatDelta(content=None, finish_reason="length")
        finally:
            self.closed = True


@pytest.mark.asyncio
async def test_an_inline_loop_after_tool_call_delta_is_not_stopped():
    provider = _ThinkingThenToolCall(_pieces(f"<think>\n{_LOOP * 4}"))

    response = await stream_llm_call(provider, messages=[{"role": "user", "content": "x"}], tools=None, model="m")

    assert response.finish_reason == "length"
    assert response.tool_calls
    assert provider.sent == len(provider.pieces)
    assert provider.closed


@pytest.mark.asyncio
async def test_an_inline_loop_and_tool_call_in_the_same_delta_is_not_stopped():
    class _OneDelta:
        def __init__(self) -> None:
            self.sent = 0
            self.closed = False

        async def chat_stream(self, **_kwargs: Any):
            try:
                self.sent += 1
                yield ChatDelta(
                    content=f"<think>\n{_LOOP * 4}",
                    tool_call_delta={
                        "tool_calls": [
                            {
                                "id": "call_1",
                                "function": {"name": "web_search", "arguments": '{"query":"x"}'},
                            }
                        ]
                    },
                )
                yield ChatDelta(content=None, finish_reason="length")
            finally:
                self.closed = True

    provider = _OneDelta()

    response = await stream_llm_call(provider, messages=[{"role": "user", "content": "x"}], tools=None, model="m")

    assert response.finish_reason == "length"
    assert response.tool_calls
    assert provider.sent == 1
    assert provider.closed


@pytest.mark.asyncio
async def test_whitespace_only_preface_before_inline_think_does_not_disable_watch():
    for preface in ("\n", " "):
        provider = _Thinking(_pieces(f"{preface}<think>\n{_LOOP * 4}"), inline=True)

        response = await stream_llm_call(provider, messages=[{"role": "user", "content": "x"}], tools=None, model="m")

        assert response.finish_reason == REASONING_LOOP
        assert provider.sent < len(provider.pieces) // 2


@pytest.mark.asyncio
async def test_a_dotted_capital_i_closer_closes_the_thought_block():
    # A dotted-capital-I closer must close the block (normalization case).
    # If the closer is not recognized, the answer stays in-thought and the
    # later unclosed looping block is watched/stopped.
    dotted = "İ"  # Latin capital letter I with dot above
    body = f"<TH{dotted}NK>short</th{dotted}nk>Here is the answer. <think>\n{_LOOP * 4}"
    provider = _Thinking(_pieces(body), inline=True)

    response = await stream_llm_call(provider, messages=[{"role": "user", "content": "x"}], tools=None, model="m")

    assert response.finish_reason == "length"
    assert response.content == body
    assert provider.sent == len(provider.pieces)

    # The dotted opener must open a watched block too: an unclosed loop of
    # the same spelling has to stop, not read as the answer.
    unclosed = _Thinking(_pieces(f"<TH{dotted}NK>\n{_LOOP * 4}"), inline=True)
    unclosed_response = await stream_llm_call(
        unclosed, messages=[{"role": "user", "content": "x"}], tools=None, model="m"
    )

    assert unclosed_response.finish_reason == REASONING_LOOP
    assert unclosed.sent < len(unclosed.pieces) // 2


@pytest.mark.asyncio
async def test_an_inline_loop_with_namespaced_think_tags_is_stopped():
    # Namespaced opener is recognized; an unclosed namespaced loop stops.
    provider = _Thinking(_pieces(f"<ns:think>\n{_LOOP * 4}"), inline=True)

    response = await stream_llm_call(provider, messages=[{"role": "user", "content": "x"}], tools=None, model="m")

    assert response.finish_reason == REASONING_LOOP
    assert provider.sent < len(provider.pieces) // 2
    assert provider.closed


@pytest.mark.asyncio
async def test_a_namespaced_closer_closes_the_thought_block():
    # A namespaced closer must end the thought so later spoken text is answer.
    # If the closer is not recognized, the answer stays in-thought and the
    # later unclosed looping block is watched/stopped.
    body = f"<ns:think>short</ns:think>Here is the answer. <think>\n{_LOOP * 4}"
    provider = _Thinking(_pieces(body), inline=True)

    response = await stream_llm_call(provider, messages=[{"role": "user", "content": "x"}], tools=None, model="m")

    assert response.finish_reason == "length"
    assert response.content == body
    assert provider.sent == len(provider.pieces)

    # The namespaced opener must open a watched block too.
    unclosed = _Thinking(_pieces(f"<ns:think>\n{_LOOP * 4}"), inline=True)
    unclosed_response = await stream_llm_call(
        unclosed, messages=[{"role": "user", "content": "x"}], tools=None, model="m"
    )

    assert unclosed_response.finish_reason == REASONING_LOOP
    assert unclosed.sent < len(unclosed.pieces) // 2


@pytest.mark.asyncio
async def test_a_namespaced_opener_closes_on_a_different_namespace():
    # Bare-name pairing ignores the prefix, like think_blocks. The closer sits
    # before the loop ceiling, so this fails if the prefix were required.
    body = f"<ns:think>short</other:think>Here is the answer. <think>\n{_LOOP * 4}"
    provider = _Thinking(_pieces(body), inline=True)

    response = await stream_llm_call(provider, messages=[{"role": "user", "content": "x"}], tools=None, model="m")

    assert response.finish_reason == "length"
    assert response.content == body
    assert provider.sent == len(provider.pieces)

    # The namespaced opener must open a watched block regardless of which
    # closer ends it.
    unclosed = _Thinking(_pieces(f"<ns:think>\n{_LOOP * 4}"), inline=True)
    unclosed_response = await stream_llm_call(
        unclosed, messages=[{"role": "user", "content": "x"}], tools=None, model="m"
    )

    assert unclosed_response.finish_reason == REASONING_LOOP
    assert unclosed.sent < len(unclosed.pieces) // 2


def test_an_inline_reader_pairs_namespaced_tags_by_bare_name():
    reader = _InlineThink()
    assert reader.feed("<ns:think>x</other:think>y") == [(True, "x</other:think>"), (False, "y")]


def test_an_orphan_closer_stream_scope_is_limited():
    """Orphan-closer (no opener) inline reasoning is not watched by this reader.

    This is a scope boundary: split_orphan_think handles the whole-text shape,
    while the streaming reader only watches text inside an explicit opener.
    """
    reader = _InlineThink()
    assert reader.feed("looping reasoning") == [(False, "looping reasoning")]
    assert reader.feed("</think>answer") == [(False, "</think>answer")]


@pytest.mark.asyncio
async def test_an_orphan_closer_starts_the_answer_and_disables_the_turns_inline_watch():
    """At the stop level an orphan closer is a spoken run: it answers the turn.

    A later unclosed inline block of the same turn is therefore not watched
    (reclassifying earlier deltas would require buffering them).
    """
    body = f"</think><think>\n{_LOOP * 4}"
    provider = _Thinking(_pieces(body), inline=True)

    response = await stream_llm_call(provider, messages=[{"role": "user", "content": "x"}], tools=None, model="m")

    assert response.finish_reason == "length"
    assert response.content == body
    assert provider.sent == len(provider.pieces)


@pytest.mark.asyncio
async def test_an_inline_reply_with_no_think_tags_runs_unchecked():
    """Content without a think tag is the answer, so the stop never fires on it.

    The body repeats the loop fixture's lines minus the tags: if spoken runs
    ever reached the watch, this repetitive prose alone would stop the call.
    """
    provider = _Thinking(_pieces(_LOOP), inline=True)

    response = await stream_llm_call(provider, messages=[{"role": "user", "content": "x"}], tools=None, model="m")

    assert response.finish_reason == "length"
    assert provider.sent == len(provider.pieces)


class _MixedDeltas:
    """A provider whose deltas each carry structured reasoning and content together."""

    def __init__(self, deltas: list[dict[str, str]]) -> None:
        self.deltas = deltas
        self.sent = 0
        self.closed = False

    async def chat_stream(self, **_kwargs: Any):
        try:
            for delta in self.deltas:
                self.sent += 1
                yield ChatDelta(content=delta.get("content"), reasoning_content=delta.get("reasoning"))
            yield ChatDelta(content=None, finish_reason="length")
        finally:
            self.closed = True


@pytest.mark.asyncio
async def test_a_delta_carrying_the_answer_beside_looping_reasoning_is_not_stopped():
    provider = _MixedDeltas([{"reasoning": _LOOP, "content": "Final answer."}])

    response = await stream_llm_call(provider, messages=[{"role": "user", "content": "x"}], tools=None, model="m")

    assert response.finish_reason == "length"
    assert response.content == "Final answer."
    assert provider.sent == len(provider.deltas)


@pytest.mark.asyncio
async def test_an_answer_delta_crossing_the_loop_window_is_not_stopped():
    provider = _MixedDeltas([{"reasoning": _LOOP[:7_999]}, {"reasoning": _LOOP[7_999:], "content": "Final answer."}])

    response = await stream_llm_call(provider, messages=[{"role": "user", "content": "x"}], tools=None, model="m")

    assert response.finish_reason == "length"
    assert response.content == "Final answer."
    assert provider.sent == len(provider.deltas)


@pytest.mark.asyncio
async def test_a_closer_and_answer_arriving_at_the_window_boundary_keep_the_answer():
    body = f"<think>{_LOOP[:7_999]}</think>Final answer."
    provider = _Thinking(_pieces(body, size=len(body) - len("Final answer.")), inline=True)

    response = await stream_llm_call(provider, messages=[{"role": "user", "content": "x"}], tools=None, model="m")

    assert response.finish_reason == "length"
    assert response.content == body
    assert provider.sent == len(provider.pieces)


@pytest.mark.asyncio
async def test_an_answer_in_the_same_delta_as_the_window_crossing_closer_is_kept():
    """The delta's spoken run counts before its thought run can stop the call.

    The thought crosses the window inside this one delta, and the answer rides
    the same delta behind the closer: dropping the delta would lose the answer
    the docstring promises for a delta carrying both.
    """
    body = f"<think>{_LOOP[:LOOP_WINDOW_CHARS]}</think>Final answer."
    provider = _Thinking([body], inline=True)

    response = await stream_llm_call(provider, messages=[{"role": "user", "content": "x"}], tools=None, model="m")

    assert response.finish_reason == "length"
    assert response.content == body
    assert provider.sent == len(provider.pieces)


@pytest.mark.asyncio
async def test_a_mixed_case_or_namespaced_closer_at_the_window_boundary_does_not_count_its_bytes():
    """A closer the tail regex only folds by case (or namespace) is still excluded.

    Counting a boundary closer's bytes would cross the window on the closer
    alone and stop the call before the answer delta is ever read.
    """
    body = f"<think>{_LOOP[:7_999]}</THINK>"
    provider = _Thinking([body, "Final answer."], inline=True)

    response = await stream_llm_call(provider, messages=[{"role": "user", "content": "x"}], tools=None, model="m")

    assert response.finish_reason == "length"
    assert response.content == body + "Final answer."
    assert provider.sent == len(provider.pieces)

    namespaced_body = f"<ns:think>{_LOOP[:7_999]}</Ns:THINK>"
    namespaced = _Thinking([namespaced_body, "Final answer."], inline=True)

    namespaced_response = await stream_llm_call(
        namespaced, messages=[{"role": "user", "content": "x"}], tools=None, model="m"
    )

    assert namespaced_response.finish_reason == "length"
    assert namespaced_response.content == namespaced_body + "Final answer."


def test_a_kelvin_sign_namespace_opener_is_recognized_and_held_when_split():
    kelvin = chr(0x212A)
    reader = _InlineThink()
    assert reader.feed(f"<{kelvin}:think>loop") == [(True, "loop")]

    split = _InlineThink()
    assert split.feed(f"<{kelvin}") == []
    assert split.feed(":think>loop") == [(True, "loop")]


def test_a_kelvin_sign_namespace_closer_is_held_when_split():
    kelvin = chr(0x212A)
    reader = _InlineThink()
    assert reader.feed(f"<{kelvin}:think>loop") == [(True, "loop")]
    assert reader.feed(f"</{kelvin}") == []
    assert reader.feed(":think>spoken") == [(True, f"</{kelvin}:think>"), (False, "spoken")]
