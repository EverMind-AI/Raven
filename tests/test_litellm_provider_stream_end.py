"""How a LiteLLM stream ends, and what ``stream_llm_call`` does with that.

LiteLLM's ``CustomStreamWrapper`` answers an upstream that closed the connection
without a terminal chunk with a fabricated ``finish_reason="stop"``, keeping the
reason it actually received (None) beside it -- but on 1.112.1 it does that only
for a stream that closed before any chunk was *processed*: its clean-EOF guard
sits behind a flag the first processed chunk sets. A stream that delivered one
and then closed raises ``MidStreamFallbackError`` instead. Both shapes are
measured here by driving the library's own wrapper over a scripted upstream, so
the attribute names the provider reads are bound to the real API rather than to a
stub.

The provider stamps a fabricated stop ``finish_synthesized`` so a cut reply never
reads as a finished one, and ``stream_llm_call`` decides what happens next: a cut
with words in it raises, and is handed back as a ``stream_cut`` reply to a caller
that can continue it or else reaches the turn; a cut with nothing in it never
raises at all and comes back as a retryable verdict. What the last test here pins
is that the empty case is answered rather than raised -- see
``test_a_stream_that_closed_before_its_first_chunk_keeps_the_librarys_made_up_stop``
for why, and for what raising it would cost.
"""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any

import pytest

from raven.providers.litellm_provider import LiteLLMProvider


def _chunk(content: str | None = None, finish_reason: str | None = None) -> Any:
    delta = SimpleNamespace(content=content, tool_calls=None, reasoning_content=None)
    return SimpleNamespace(choices=[SimpleNamespace(delta=delta, finish_reason=finish_reason)], usage=None)


def _usage_chunk(prompt_tokens: int = 7, completion_tokens: int = 2) -> Any:
    return SimpleNamespace(
        choices=[],
        usage=SimpleNamespace(
            prompt_tokens=prompt_tokens,
            completion_tokens=completion_tokens,
            total_tokens=prompt_tokens + completion_tokens,
        ),
    )


class _Wrapper:
    """A stand-in for LiteLLM's CustomStreamWrapper: iterates chunks and remembers
    the finish reason the upstream sent, if any."""

    def __init__(
        self, chunks: list[Any], received_finish_reason: str | None, intermittent_finish_reason: str | None = None
    ) -> None:
        self._chunks = iter(chunks)
        self.received_finish_reason = received_finish_reason
        self.intermittent_finish_reason = intermittent_finish_reason
        self.closed = False

    def __aiter__(self) -> _Wrapper:
        return self

    async def __anext__(self) -> Any:
        try:
            return next(self._chunks)
        except StopIteration:
            raise StopAsyncIteration from None

    async def aclose(self) -> None:
        self.closed = True


async def _deltas(monkeypatch: pytest.MonkeyPatch, wrapper: _Wrapper) -> list[Any]:
    async def fake_acompletion(**_kwargs: Any) -> _Wrapper:
        return wrapper

    monkeypatch.setattr("raven.providers.litellm_provider.acompletion", fake_acompletion)
    provider = LiteLLMProvider(api_key="k", default_model="openrouter/z-ai/glm-5.3-flash")
    return [d async for d in provider.chat_stream(messages=[{"role": "user", "content": "hi"}])]


@pytest.mark.asyncio
async def test_a_stop_the_library_made_up_is_marked_synthesized(monkeypatch: pytest.MonkeyPatch) -> None:
    wrapper = _Wrapper([_chunk(content="par"), _chunk(finish_reason="stop")], received_finish_reason=None)
    deltas = await _deltas(monkeypatch, wrapper)
    assert [d.content for d in deltas] == ["par", None]
    assert deltas[-1].finish_reason == "stop"
    assert deltas[-1].finish_synthesized is True
    assert deltas[0].finish_synthesized is False
    assert wrapper.closed


@pytest.mark.asyncio
async def test_a_stop_the_upstream_sent_is_not_marked(monkeypatch: pytest.MonkeyPatch) -> None:
    wrapper = _Wrapper([_chunk(content="done"), _chunk(finish_reason="stop")], received_finish_reason="stop")
    deltas = await _deltas(monkeypatch, wrapper)
    assert deltas[-1].finish_reason == "stop"
    assert deltas[-1].finish_synthesized is False


@pytest.mark.asyncio
async def test_a_usage_snapshot_after_the_terminal_chunk_still_arrives(monkeypatch: pytest.MonkeyPatch) -> None:
    """The pull that follows the terminal chunk is the adapter's own cleanup.

    OpenAI-compatible routes put the usage snapshot in a chunk of its own after
    ``finish_reason``. That pull is still part of the reply and has to reach the
    consumer, which is what the post-settle tail window exists for.
    """
    wrapper = _Wrapper(
        [_chunk(content="hello"), _chunk(finish_reason="stop"), _usage_chunk()],
        received_finish_reason="stop",
    )
    deltas = await _deltas(monkeypatch, wrapper)
    assert [d.content for d in deltas] == ["hello", None, None]
    assert deltas[1].finish_reason == "stop"
    assert deltas[2].usage is not None
    assert deltas[2].usage["prompt_tokens"] == 7
    assert deltas[2].usage["completion_tokens"] == 2


@pytest.mark.asyncio
async def test_a_wrapper_without_the_attribute_is_trusted(monkeypatch: pytest.MonkeyPatch) -> None:
    wrapper = _Wrapper([_chunk(finish_reason="stop")], received_finish_reason="stop")
    del wrapper.received_finish_reason
    deltas = await _deltas(monkeypatch, wrapper)
    assert deltas[-1].finish_synthesized is False


@pytest.mark.asyncio
async def test_a_stop_gemini_sent_but_the_wrapper_only_kept_as_intermittent_is_not_marked(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """gemini and vertex_ai chunks arrive stamped `_hidden_params["is_finished"] = False`,
    so the wrapper never records their terminal "stop" as received -- only as the last
    reason a chunk carried. Reading the first alone stamped every healthy gemini reply
    as a cut, and a reasoning-only reply then waited out the loop's error ladder."""
    wrapper = _Wrapper(
        [_chunk(content="done"), _chunk(finish_reason="stop")],
        received_finish_reason=None,
        intermittent_finish_reason="stop",
    )
    deltas = await _deltas(monkeypatch, wrapper)
    assert deltas[-1].finish_reason == "stop"
    assert deltas[-1].finish_synthesized is False


def _real_wrapper(provider: str, model: str, chunks: list[Any]) -> Any:
    """LiteLLM's own CustomStreamWrapper over an async stream of chunks, so the attribute
    names the provider reads are bound to the library's real API rather than to a stub."""
    import datetime

    from litellm.litellm_core_utils.litellm_logging import Logging
    from litellm.litellm_core_utils.streaming_handler import CustomStreamWrapper

    async def upstream():
        for chunk in chunks:
            yield chunk

    logging = Logging(
        model=model,
        messages=[{"role": "user", "content": "hi"}],
        stream=True,
        call_type="acompletion",
        start_time=datetime.datetime.now(),
        litellm_call_id="test",
        function_id="test",
    )
    return CustomStreamWrapper(
        completion_stream=upstream(), model=model, custom_llm_provider=provider, logging_obj=logging
    )


def _litellm_chunk(content: str | None = None, finish_reason: str | None = None, *, not_finished: bool = False) -> Any:
    from litellm import ModelResponseStream
    from litellm.types.utils import Delta, StreamingChoices

    chunk = ModelResponseStream(
        choices=[StreamingChoices(index=0, delta=Delta(content=content), finish_reason=finish_reason)]
    )
    if not_finished:
        chunk._hidden_params["is_finished"] = False
    return chunk


@pytest.mark.asyncio
@pytest.mark.filterwarnings(
    # pydantic 2.14 warns once per schema it builds about LiteLLM's own TypedDict
    # declaring a field with the `ReadOnly` qualifier
    # (`ChatCompletionThinkingBlock.index`). The declaration is the library's, the
    # warning changes nothing here, and the suite runs without `-W error`; the
    # filter only keeps these tests' own output readable.
    "ignore:Item .* on TypedDict class .* is using the `ReadOnly` qualifier:UserWarning"
)
@pytest.mark.parametrize(
    ("provider", "model", "chunks", "synthesized"),
    [
        ("openai", "gpt-4o", [_litellm_chunk("hi"), _litellm_chunk(None, "stop")], False),
        (
            "gemini",
            "gemini/gemini-2.5-flash",
            [_litellm_chunk("hi"), _litellm_chunk(None, "stop", not_finished=True)],
            False,
        ),
        ("openai", "gpt-4o", [_litellm_chunk("hi")], True),
        ("gemini", "gemini/gemini-2.5-flash", [_litellm_chunk("hi", None, not_finished=True)], True),
    ],
    ids=["openai-finished", "gemini-finished-with-marker", "openai-cut", "gemini-cut"],
)
async def test_against_litellms_own_wrapper_only_a_missing_terminal_reason_is_a_cut(
    monkeypatch: pytest.MonkeyPatch, provider: str, model: str, chunks: list[Any], synthesized: bool
) -> None:
    """Driven through the library's real wrapper: a finished reply, openai or gemini
    with its marker, is not marked; a stream that ends without a terminal reason
    raises LiteLLM's own MidStreamFallbackError, for both providers. The names
    `received_finish_reason` and `intermittent_finish_reason` are what the provider
    reads, so a rename in LiteLLM fails here rather than silently restoring the
    bug."""
    from litellm.exceptions import MidStreamFallbackError

    wrapper = _real_wrapper(provider, model, chunks)
    assert hasattr(wrapper, "received_finish_reason") and hasattr(wrapper, "intermittent_finish_reason")

    async def fake_acompletion(**_kwargs: Any) -> Any:
        return wrapper

    monkeypatch.setattr("raven.providers.litellm_provider.acompletion", fake_acompletion)
    provider_obj = LiteLLMProvider(api_key="k", default_model=model)

    if synthesized:
        deltas: list[Any] = []
        with pytest.raises(MidStreamFallbackError, match="finish_reason"):
            async for delta in provider_obj.chat_stream(messages=[{"role": "user", "content": "hi"}]):
                deltas.append(delta)
        assert [d.content for d in deltas] == ["hi"]
        assert all(d.finish_reason is None for d in deltas)
        return

    deltas = [d async for d in provider_obj.chat_stream(messages=[{"role": "user", "content": "hi"}])]
    finals = [d for d in deltas if d.finish_reason]
    assert finals, deltas
    assert finals[-1].finish_reason == "stop"
    assert finals[-1].finish_synthesized is False


async def _deltas_before_the_cut_raises(monkeypatch: pytest.MonkeyPatch, chunks: list[Any]) -> list[Any]:
    """The deltas the provider yields before it raises for a stream cut without a
    terminal chunk, driven through the library's own wrapper."""
    from litellm.exceptions import MidStreamFallbackError

    wrapper = _real_wrapper("openai", "gpt-4o", chunks)

    async def fake_acompletion(**_kwargs: Any) -> Any:
        return wrapper

    monkeypatch.setattr("raven.providers.litellm_provider.acompletion", fake_acompletion)
    provider_obj = LiteLLMProvider(api_key="k", default_model="gpt-4o")

    deltas: list[Any] = []
    with pytest.raises(MidStreamFallbackError, match="finish_reason"):
        async for delta in provider_obj.chat_stream(messages=[{"role": "user", "content": "hi"}]):
            deltas.append(delta)
    return deltas


@pytest.mark.asyncio
@pytest.mark.filterwarnings("ignore:Item .* on TypedDict class .* is using the `ReadOnly` qualifier:UserWarning")
async def test_a_stream_that_closed_before_its_first_chunk_keeps_the_librarys_made_up_stop(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Zero upstream chunks does *not* raise on 1.112.1, though one chunk and then a
    cut does.

    The library's clean-EOF guard sits behind a flag the first *processed* chunk sets
    (``uses_openai_chat_stream``), so a stream that closed before one arrived never
    sets it and ends with a fabricated ``stop`` instead. Measured here, and this test
    is the record: the shape reaches the accumulator as an empty cut, which answers
    with a retryable error response rather than an exception.

    Making it raise was tried and reverted. ``tests/test_agent_loop_empty_recovery.py``
    has four contracts built on the response -- the loop switches to a fallback model
    before it waits, waits once on its own ladder when there is none, and ends a cut
    answer's continuation on the partial with its note instead of failing the turn --
    and a raise spends the accumulator's own reconnect-and-wait ladder first, so none
    of the three is reached. Raising is a decision about those contracts, not about
    this assertion.
    """
    wrapper = _real_wrapper("openai", "gpt-4o", [])

    async def fake_acompletion(**_kwargs: Any) -> Any:
        return wrapper

    monkeypatch.setattr("raven.providers.litellm_provider.acompletion", fake_acompletion)
    provider_obj = LiteLLMProvider(api_key="k", default_model="gpt-4o")

    deltas = [d async for d in provider_obj.chat_stream(messages=[{"role": "user", "content": "hi"}])]
    assert [(d.content, d.finish_reason, d.finish_synthesized) for d in deltas] == [(None, "stop", True)]

    # One chunk and then the same close is the shape that does raise.
    assert [d.content for d in await _deltas_before_the_cut_raises(monkeypatch, [_litellm_chunk("hi")])] == ["hi"]


@pytest.mark.asyncio
@pytest.mark.filterwarnings("ignore:Item .* on TypedDict class .* is using the `ReadOnly` qualifier:UserWarning")
@pytest.mark.parametrize(
    ("hand_back_partial", "has_content", "expected_calls"),
    [
        (True, True, 1),  # the words already seen are the answer so far
        (True, False, 1),  # nothing arrived at all: answered, not asked again
        (False, True, 1),  # no caller to continue it, and a retry would duplicate
        (False, False, 1),  # likewise: the reply was never there to cut
    ],
    ids=["words-hand-back", "empty-answered", "words-raise", "empty-answered-unwatched"],
)
async def test_stream_llm_call_contract_for_a_stream_that_ended_without_its_terminal_chunk(
    monkeypatch: pytest.MonkeyPatch,
    hand_back_partial: bool,
    has_content: bool,
    expected_calls: int,
) -> None:
    """The four combinations of "may I have the partial?" and "was there one?".

    Driven through ``stream_llm_call`` rather than the provider, because that is
    the layer that decides: a cut with words in it raises from the provider and is
    either handed back as a ``stream_cut`` reply or left to reach the turn, while a
    cut with nothing in it never raises at all (the library fabricates its stop
    first) and comes back as a retryable verdict. The reconnect count is part of
    the contract: one reconnection is the default (``max_reconnects=1``), and only
    a raising shape spends it.
    """
    from litellm.exceptions import MidStreamFallbackError

    from raven.providers.streaming import stream_llm_call

    opened: list[int] = []

    async def fake_acompletion(**_kwargs: Any) -> Any:
        # A fresh wrapper per attempt: the library's is consumed by iteration, and a
        # reused one would answer the second attempt with silence -- which is a
        # different case (a stream that opens and closes empty) with its own test.
        opened.append(1)
        return _real_wrapper("openai", "gpt-4o", [_litellm_chunk("hi")] if has_content else [])

    monkeypatch.setattr("raven.providers.litellm_provider.acompletion", fake_acompletion)
    provider_obj = LiteLLMProvider(api_key="k", default_model="gpt-4o")
    call = {
        "messages": [{"role": "user", "content": "hi"}],
        "tools": None,
        "model": "gpt-4o",
        "hand_back_partial": hand_back_partial,
        "max_reconnects": 1,
        "retry_delays": (),
    }

    if hand_back_partial and has_content:
        response = await stream_llm_call(provider_obj, **call)
        assert (response.content, response.finish_reason) == ("hi", "stream_cut")
        assert response.error_classification is None, "a handed-back answer is not a verdict"
    elif has_content:
        with pytest.raises(MidStreamFallbackError, match="finish_reason"):
            await stream_llm_call(provider_obj, **call)
    else:
        # Nothing arrived before the upstream closed, and this shape does not raise:
        # the library fabricates its stop before its clean-EOF guard can fire, so the
        # empty cut comes back as the retryable verdict the loop's fallback and wait
        # ladder are written against. See the provider-level test above.
        response = await stream_llm_call(provider_obj, **call)
        assert response.finish_reason == "error"
        assert response.error_classification is not None
        assert response.error_classification.retryable is True

    assert len(opened) == expected_calls


def test_the_declared_litellm_floor_covers_the_clean_eof_contract() -> None:
    """The stream-end behaviour asserted here needs LiteLLM 1.112, so the declared
    floor may not sit below it.

    Measured on 1.108.0: a cut stream was answered with a synthesized ``stop`` --
    no ``MidStreamFallbackError`` for this file to assert, and no clean-EOF raise
    for the provider to normalize. The floor drifted to 1.82.1 once already with
    the whole suite green, because nothing but ``uv lock --check`` compares the
    manifest with the resolution, and nothing compared it with what the tests
    argue from.
    """
    import tomllib
    from pathlib import Path

    from packaging.requirements import Requirement
    from packaging.version import Version

    manifest = tomllib.loads((Path(__file__).resolve().parents[1] / "pyproject.toml").read_text(encoding="utf-8"))
    declared = next(
        Requirement(entry) for entry in manifest["project"]["dependencies"] if Requirement(entry).name == "litellm"
    )
    lower_bounds = [Version(spec.version) for spec in declared.specifier if spec.operator in (">=", ">")]
    assert lower_bounds, f"litellm is declared without a lower bound: {declared}"
    assert min(lower_bounds) >= Version("1.112"), (
        f"pyproject declares {declared}; the clean-EOF contract these tests assert needs litellm>=1.112"
    )
