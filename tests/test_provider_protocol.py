"""Tests for model wire protocol defaults and explicit overrides."""

import json
from copy import deepcopy
from dataclasses import replace

import httpx
import pytest
from loguru import logger

from raven.config.schema import Config
from raven.providers.anthropic_messages_provider import AnthropicMessagesProvider, convert_messages
from raven.providers.factory import make_provider
from raven.providers.litellm_provider import LiteLLMProvider
from raven.providers.openai_responses_provider import OpenAIResponsesProvider
from raven.providers.protocol import effective_protocol
from raven.providers.wire import wire_model


def _config(model: str, *, override: str | None = None) -> Config:
    custom = {
        "apiKey": "test-key",
        "apiBase": "https://openrouter.ai/api/v1",
        "models": [model],
    }
    if override is not None:
        custom["modelProtocols"] = {model: override}
    return Config.model_validate(
        {
            "agents": {"defaults": {"model": model, "provider": "custom"}},
            "providers": {"custom": custom},
        }
    )


def _provider_config(provider: str, model: str, *, override: str | None = None) -> Config:
    key = "sk-or-test" if provider == "openrouter" else "test-key"
    section = {"apiKey": key, "models": [model]}
    if override is not None:
        section["modelProtocols"] = {model: override}
    return Config.model_validate(
        {
            "agents": {"defaults": {"model": model, "provider": provider}},
            "providers": {provider: section},
        }
    )


def test_model_protocol_defaults_and_overrides() -> None:
    config = _config("openai/gpt-5.6-sol")
    assert effective_protocol(config.providers.custom, "openai/gpt-5.6-sol") == "responses"
    assert effective_protocol(config.providers.custom, "anthropic/claude-opus-5") == "anthropic"
    assert effective_protocol(config.providers.custom, "google/gemini-3") == "chat"
    assert (
        effective_protocol(_config("openai/gpt-5.6-sol", override="chat").providers.custom, "openai/gpt-5.6-sol")
        == "chat"
    )


@pytest.mark.parametrize("model", ["gemini-2.5-flash", "unknown", "llama-4", "o3", None])
def test_unlisted_models_default_to_chat(model):
    assert effective_protocol(None, model) == "chat"
    assert effective_protocol({}, model) == "chat"


@pytest.mark.parametrize(
    "model",
    [
        "qwen3.8-max",
        "Qwen/Qwen3-Coder",
        "seed-2.0",
        "doubao-seed-2-0-pro",
        "MiniMax-M3",
        "deepseek-chat",
        "deepseek/deepseek-v4-pro",
        "openai/gpt-5",
        "kimi-k3",
        "openrouter/moonshotai/kimi-k2.5",
    ],
)
def test_response_series_defaults_preserve_manual_choices(model):
    assert effective_protocol(None, model) == "responses"
    for protocol in ("chat", "responses", "anthropic"):
        assert effective_protocol({"protocol": protocol}, model) == protocol
        assert effective_protocol({"model_protocols": {model: protocol}}, model) == protocol


def test_claude_default_and_explicit_protocol_priority():
    assert effective_protocol(None, "anthropic/claude-opus-5") == "anthropic"
    assert effective_protocol({"protocol": "chat"}, "claude-opus-5") == "chat"
    assert effective_protocol({"protocol": "responses"}, "claude-opus-5") == "responses"
    assert isinstance(make_provider(_config("anthropic/claude-opus-5")), AnthropicMessagesProvider)


def test_factory_selects_protocol_adapter() -> None:
    assert isinstance(make_provider(_config("openai/gpt-5.6-sol")), OpenAIResponsesProvider)
    assert isinstance(make_provider(_config("anthropic/claude-opus-5")), AnthropicMessagesProvider)
    assert isinstance(make_provider(_config("openai/gpt-5.6-sol", override="chat")), LiteLLMProvider)


def test_openrouter_selects_native_protocol_adapters() -> None:
    response = make_provider(_provider_config("openrouter", "openrouter/openai/gpt-5.6-sol"))
    messages = make_provider(_provider_config("openrouter", "openrouter/anthropic/claude-opus-5"))

    assert isinstance(response, OpenAIResponsesProvider)
    assert isinstance(messages, AnthropicMessagesProvider)
    assert response.wire_model_id("openrouter/openai/gpt-5.6-sol") == "openai/gpt-5.6-sol"
    assert messages.wire_model_id("openrouter/anthropic/claude-opus-5") == "anthropic/claude-opus-5"


def test_native_clients_strip_their_storage_prefix() -> None:
    assert wire_model("openai/gpt-5.6-sol", client_provider="openai") == "gpt-5.6-sol"
    assert wire_model("anthropic/claude-opus-5", client_provider="anthropic") == "claude-opus-5"


def _anthropic_sse(*events: dict) -> bytes:
    return "".join(f"event: {e['type']}\ndata: {json.dumps(e)}\n\n" for e in events).encode()


async def test_anthropic_stream_carries_thinking_blocks_and_tool_calls() -> None:
    """A thinking turn that ends in a tool call used to raise inside the stream
    consumer: the terminal delta handed ``thinking_blocks`` to a ChatDelta that
    had no such field, so every claude turn with extended thinking died with
    ``unexpected keyword argument`` and the page showed only the words said before
    the tool call."""
    from raven.providers.anthropic_messages_provider import consume_message_stream

    body = _anthropic_sse(
        {"type": "message_start", "message": {"usage": {"input_tokens": 12}}},
        {
            "type": "content_block_start",
            "index": 0,
            "content_block": {"type": "thinking", "thinking": "", "signature": ""},
        },
        {"type": "content_block_delta", "index": 0, "delta": {"type": "thinking_delta", "thinking": "fetch first"}},
        {"type": "content_block_delta", "index": 0, "delta": {"type": "signature_delta", "signature": "sig-1"}},
        {"type": "content_block_stop", "index": 0},
        {"type": "content_block_start", "index": 1, "content_block": {"type": "text", "text": ""}},
        {"type": "content_block_delta", "index": 1, "delta": {"type": "text_delta", "text": "Looking it up."}},
        {"type": "content_block_stop", "index": 1},
        {
            "type": "content_block_start",
            "index": 2,
            "content_block": {"type": "tool_use", "id": "toolu_1", "name": "web_fetch", "input": {}},
        },
        {
            "type": "content_block_delta",
            "index": 2,
            "delta": {"type": "input_json_delta", "partial_json": '{"url": "https://ex'},
        },
        {
            "type": "content_block_delta",
            "index": 2,
            "delta": {"type": "input_json_delta", "partial_json": 'ample.com"}'},
        },
        {"type": "content_block_stop", "index": 2},
        {"type": "message_delta", "delta": {"stop_reason": "tool_use"}, "usage": {"output_tokens": 30}},
        {"type": "message_stop"},
    )
    deltas = [d async for d in consume_message_stream(httpx.Response(200, content=body), timeout=5.0)]

    terminal = deltas[-1]
    assert terminal.finish_reason == "tool_calls"
    assert terminal.thinking_blocks == [{"type": "thinking", "thinking": "fetch first", "signature": "sig-1"}]
    assert "".join(d.content or "" for d in deltas) == "Looking it up."
    fragments = [d.tool_call_delta["tool_calls"][0] for d in deltas if d.tool_call_delta]
    assert fragments[0]["function"]["name"] == "web_fetch"
    assert "".join(f["function"]["arguments"] for f in fragments) == '{"url": "https://example.com"}'


async def test_stream_accumulator_keeps_the_thinking_blocks_for_the_next_turn() -> None:
    """The signed blocks must come back on the response the loop stores, or the
    next Anthropic request replays a tool_use turn without its thinking and is
    refused."""
    from raven.contracts.llm_provider import ChatDelta
    from raven.providers.streaming import stream_llm_call

    blocks = [{"type": "thinking", "thinking": "plan", "signature": "sig"}]

    class _Stub:
        generation = None

        async def chat_stream(self, **_kwargs):
            yield ChatDelta(content=None, reasoning_content="plan")
            yield ChatDelta(content="done", thinking_blocks=None)
            yield ChatDelta(content=None, finish_reason="stop", usage={"output_tokens": 3}, thinking_blocks=blocks)

    response = await stream_llm_call(_Stub(), messages=[{"role": "user", "content": "hi"}], tools=None, model="m")
    assert response.content == "done"
    assert response.thinking_blocks == blocks
    assert response.reasoning_content == "plan"


def test_anthropic_parse_message_ignores_the_response_id() -> None:
    """The non-streaming parser handed ``response_id`` to LLMResponse, a field the
    contract does not have, so every Visual Domain Selector call on a claude model
    failed and the selector degraded to its full catalog."""
    from raven.providers.anthropic_messages_provider import parse_message

    response = parse_message(
        {
            "id": "msg_1",
            "stop_reason": "end_turn",
            "usage": {"input_tokens": 3, "output_tokens": 2},
            "content": [{"type": "text", "text": "ok"}],
        }
    )
    assert response.content == "ok" and response.finish_reason == "stop"


def test_anthropic_requests_end_on_the_user_side() -> None:
    """A hook note appended after the last exchange is a trailing assistant
    message; claude models refuse that as prefill, so it crosses as user text."""
    from raven.providers.anthropic_messages_provider import convert_messages

    _, converted = convert_messages(
        [
            {"role": "user", "content": "draw the poster"},
            {"role": "assistant", "content": "starting"},
            {"role": "user", "content": "go on"},
            {"role": "assistant", "content": "<task_state>items: 1, 2</task_state>"},
        ]
    )
    assert [m["role"] for m in converted] == ["user", "assistant", "user"]
    assert converted[-1]["content"][-1]["text"] == "<task_state>items: 1, 2</task_state>"


def _anthropic_body(**overrides):
    from raven.providers.anthropic_messages_provider import build_request_body

    kwargs = dict(
        model="claude-opus-5",
        messages=[{"role": "user", "content": "write the page"}],
        tools=None,
        max_tokens=None,
        temperature=None,
        reasoning_effort="high",
        tool_choice=None,
        stream=True,
    )
    kwargs.update(overrides)
    return build_request_body(**kwargs)


def test_anthropic_default_output_ceiling_leaves_room_for_the_file() -> None:
    """Every request went out with max_tokens 4096 unless the operator set one: a
    poster's HTML was cut at the ceiling on every write."""
    body = _anthropic_body(model="claude-haiku-4-5")
    assert body["max_tokens"] == 64000
    assert _anthropic_body(model="claude-haiku-4-5", max_tokens=4096)["max_tokens"] == 4096
    assert _anthropic_body()["max_tokens"] == 64000


def test_anthropic_sends_the_effort_as_a_label_not_a_token_count() -> None:
    """Raven sizes no thinking budget. The effort goes out as the name the caller
    gave it and whoever serves the model decides what it buys -- the table that used
    to translate it here was half of a 16384 ceiling that no longer applies."""
    labelled = _anthropic_body(model="claude-haiku-4-5", reasoning_effort="high")
    assert labelled["reasoning"] == {"effort": "high"} and "thinking" not in labelled
    assert _anthropic_body(model="z-ai/glm-5.3-flash", reasoning_effort="max")["reasoning"] == {"effort": "max"}
    assert "reasoning" not in _anthropic_body(model="claude-haiku-4-5", reasoning_effort=None)


def test_anthropic_keeps_the_temperature_beside_a_labelled_effort() -> None:
    """Only Anthropic's own thinking request refuses a temperature. A pinned effort
    used to send one of those on every model, so pinning a tier silently dropped the
    repository's temperature and the tiers differed by more than the pin."""
    labelled = _anthropic_body(model="z-ai/glm-5.3-flash", reasoning_effort="high", temperature=0.95)
    assert labelled["reasoning"] == {"effort": "high"} and labelled["temperature"] == 0.95
    adaptive = _anthropic_body(model="anthropic/claude-opus-5", reasoning_effort="high", temperature=0.95)
    assert adaptive["thinking"] == {"type": "adaptive"} and "temperature" not in adaptive


def test_anthropic_thinks_adaptively_on_the_models_that_require_it() -> None:
    """Claude 4.7 and later take depth as ``output_config.effort`` beside
    ``thinking.type: "adaptive"``. The model id decides, prefixed or not."""
    adaptive = _anthropic_body(model="anthropic/claude-opus-5", reasoning_effort="xhigh")
    assert adaptive["thinking"] == {"type": "adaptive"} and adaptive["output_config"] == {"effort": "xhigh"}
    assert "temperature" not in adaptive
    assert _anthropic_body(model="claude-fable-5-1", reasoning_effort="minimal")["output_config"] == {"effort": "low"}
    assert "thinking" not in _anthropic_body(model="claude-opus-5", reasoning_effort=None)


def test_anthropic_repairs_the_thinking_mode_a_400_complains_about() -> None:
    """An id the family regex cannot read is guessed wrong half the time; the
    400 names the mode the model wants, and the body is rewritten for one retry."""
    from raven.providers.anthropic_messages_provider import rewrite_on_400

    body = _anthropic_body(model="claude-3-7-sonnet-latest", reasoning_effort="high")
    body["thinking"], body["output_config"] = {"type": "enabled", "budget_tokens": 4096}, {"effort": "high"}
    assert rewrite_on_400(body, 'thinking.type.enabled is not supported on this model; use thinking.type: "adaptive"')
    assert body["thinking"] == {"type": "adaptive"} and body["output_config"] == {"effort": "high"}

    level = _anthropic_body(model="claude-sonnet-5", reasoning_effort="xhigh")
    assert rewrite_on_400(level, "output_config.effort: xhigh is not a valid effort level for this model")
    assert "output_config" not in level and level["thinking"] == {"type": "adaptive"}
    assert not rewrite_on_400(level, "something else entirely")


_VERDICT_TOOLS = [
    {
        "type": "function",
        "function": {
            "name": "review_verdict",
            "description": "Record the verdict.",
            "parameters": {"type": "object", "properties": {"pass": {"type": "boolean"}}, "required": ["pass"]},
        },
    }
]
_FORCED_VERDICT = {"type": "function", "function": {"name": "review_verdict"}}
_FORCED_TOOL_REFUSAL = 'tool_choice: type "tool" and "any" are not supported for this model.'


def test_anthropic_repairs_a_forced_tool_choice_a_400_refuses() -> None:
    """A model can refuse a call it is forced to make, and the 400 says so.
    The tool stays on offer under ``auto``; only a forced choice is rewritten."""
    from raven.providers.anthropic_messages_provider import rewrite_on_400

    for choice, forced_type in ((_FORCED_VERDICT, "tool"), ("required", "any")):
        body = _anthropic_body(
            model="claude-sonnet-5-5", reasoning_effort="low", tools=_VERDICT_TOOLS, tool_choice=choice
        )
        assert body["tool_choice"]["type"] == forced_type
        assert rewrite_on_400(body, _FORCED_TOOL_REFUSAL) == "tool_choice"
        assert body["tool_choice"] == {"type": "auto"} and body["tools"][0]["name"] == "review_verdict"

    already_auto = _anthropic_body(tools=_VERDICT_TOOLS, tool_choice="auto")
    assert rewrite_on_400(already_auto, _FORCED_TOOL_REFUSAL) is None
    no_tools = _anthropic_body()
    assert "tool_choice" not in no_tools and rewrite_on_400(no_tools, _FORCED_TOOL_REFUSAL) is None

    unrelated = _anthropic_body(tools=_VERDICT_TOOLS, tool_choice=_FORCED_VERDICT)
    assert rewrite_on_400(unrelated, "something else entirely") is None
    assert unrelated["tool_choice"]["type"] == "tool"


@pytest.mark.parametrize("streaming", [True, False])
async def test_a_forced_tool_choice_the_model_refuses_is_retried_under_auto(monkeypatch, streaming) -> None:
    """The research reviewer forces ``review_verdict``; on a model that refuses that,
    every review failed open and the report shipped unreviewed. Both call sites
    (``chat`` and ``chat_stream``) answer the 400 with one retry under ``auto``."""
    from raven.providers import anthropic_messages_provider as mod

    seen: list[dict] = []

    def handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content)
        seen.append(body)
        if body["tool_choice"]["type"] in {"tool", "any"}:
            return httpx.Response(
                400,
                json={"type": "error", "error": {"type": "invalid_request_error", "message": _FORCED_TOOL_REFUSAL}},
            )
        if streaming:
            return httpx.Response(200, content=_stream_ok("pass"))
        return httpx.Response(
            200,
            json={
                "type": "message",
                "role": "assistant",
                "content": [{"type": "text", "text": "pass"}],
                "stop_reason": "end_turn",
                "usage": {"input_tokens": 3, "output_tokens": 1},
            },
        )

    real_client = httpx.AsyncClient
    monkeypatch.setattr(
        mod.httpx, "AsyncClient", lambda *_a, **_kw: real_client(transport=httpx.MockTransport(handler))
    )
    monkeypatch.setattr(mod, "resolve_max_output_tokens", lambda *args, **kwargs: 64_000)
    provider = AnthropicMessagesProvider(
        api_key="k", api_base="https://api.anthropic.com/v1", default_model="claude-sonnet-5-5"
    )
    asked = dict(tools=_VERDICT_TOOLS, tool_choice=_FORCED_VERDICT, reasoning_effort="low")
    messages = [{"role": "user", "content": "review this draft"}]

    if streaming:
        deltas = [d async for d in provider.chat_stream(messages, **asked)]
        text, finish = "".join(d.content or "" for d in deltas), deltas[-1].finish_reason
    else:
        response = await provider.chat(messages, **asked)
        text, finish = response.content, response.finish_reason

    assert [b["tool_choice"]["type"] for b in seen] == ["tool", "auto"]
    assert seen[1]["tools"] == seen[0]["tools"]
    assert text == "pass" and finish == "stop"
    assert provider._ceilings == {}


def test_anthropic_answers_a_refused_effort_label_with_litellms_number() -> None:
    """A vendor that takes no label has to be answered in tokens, and the number is
    litellm's -- the only place in this transport where a budget is a number at all.
    Half the ceiling at most, and no temperature beside it."""
    from raven.providers.anthropic_messages_provider import rewrite_on_400

    body = _anthropic_body(model="claude-haiku-4-5", reasoning_effort="max", temperature=0.95)
    assert body["reasoning"] == {"effort": "max"} and body["temperature"] == 0.95
    assert rewrite_on_400(body, "reasoning: Extra inputs are not permitted") == "thinking"
    budget = body["thinking"]["budget_tokens"]
    assert "reasoning" not in body and "temperature" not in body
    assert 1024 <= budget <= body["max_tokens"] // 2

    adaptive = _anthropic_body(model="anthropic/claude-opus-5", reasoning_effort="max")
    assert rewrite_on_400(adaptive, "thinking.type: adaptive is not supported on this model")
    assert adaptive["thinking"]["budget_tokens"] <= adaptive["max_tokens"] // 2


def test_anthropic_records_what_a_request_asks_for_without_the_key() -> None:
    """The trace kept the conversation and nothing about the request, so a truncated
    turn could not be attributed to a ceiling, an effort or a backend pin. The record
    carries the parameters and never the credentials."""
    provider = AnthropicMessagesProvider(
        api_key="sk-or-v1-secret",
        api_base="https://openrouter.ai/api/v1",
        default_model="z-ai/glm-5.3-flash",
        model_overrides={"glm-5.3-flash": {"extra_body": {"provider": {"order": ["Z.AI"]}}}},
    )
    provider.generation = replace(provider.generation, reasoning_effort="high", temperature=0.95)
    record = provider.request_generation(model="z-ai/glm-5.3-flash")
    assert record["reasoning_effort"] == "high" and record["reasoning"] == {"effort": "high"}
    assert record["temperature"] == 0.95 and isinstance(record["max_tokens"], int)
    assert record["provider_fence"] == {"order": ["Z.AI"]}
    blob = json.dumps(record)
    assert "secret" not in blob and "openrouter.ai" not in blob and "Authorization" not in blob

    provider.generation = replace(provider.generation, reasoning_effort=None)
    assert provider.request_generation(model="z-ai/glm-5.3-flash")["reasoning_effort"] is None


def test_every_wrapper_forwards_the_question_of_what_a_rung_sends() -> None:
    """The thinking-only step-down asks the provider the loop holds, which in
    production is a wrapper.

    The base answer -- every label is its own request -- is the wrong answer for
    the Anthropic wire, and answering it here would leave the step-down re-sending
    an unchanged request exactly where the collapse was measured. Pinned the way
    ``wire_model_id`` and ``supports_assistant_prefill`` are pinned: by naming
    the wrappers, so a new one cannot inherit the default silently.
    ``reasoning_destination`` is pinned beside it: inheriting the base self
    answer would name the wrapper instead of the adapter whose wire replays the
    reasoning.
    """
    from raven.providers.base import LLMProvider
    from raven.providers.endpoint_rotor import EndpointRotorProvider
    from raven.providers.lazy import LazyProvider
    from raven.providers.per_model_provider import PerModelProvider
    from raven.providers.resolving_provider import ResolvingProvider

    for wrapper in (LazyProvider, PerModelProvider, ResolvingProvider, EndpointRotorProvider):
        assert "reasoning_wire_keys" in wrapper.__dict__, (
            f"{wrapper.__name__} would answer LLMProvider's label-only default, "
            "which says two collapsed rungs are two different requests"
        )
        assert "reasoning_destination" in wrapper.__dict__, (
            f"{wrapper.__name__} would inherit LLMProvider's self answer, "
            "which names the wrapper instead of the adapter whose reasoning is replayed"
        )

    inner = AnthropicMessagesProvider(api_key="k", default_model="claude-opus-5")
    lazy = LazyProvider.__new__(LazyProvider)
    lazy._provider = inner
    assert lazy.reasoning_wire_keys("claude-opus-5", "low") == inner.reasoning_wire_keys("claude-opus-5", "low")
    assert lazy.reasoning_wire_keys("claude-opus-5", "minimal") == lazy.reasoning_wire_keys("claude-opus-5", "low")
    assert LLMProvider.reasoning_wire_keys(inner, "claude-opus-5", "minimal") != LLMProvider.reasoning_wire_keys(
        inner, "claude-opus-5", "low"
    ), "the base default really does read the two rungs as different requests"


def test_anthropic_replays_only_signed_thinking_blocks() -> None:
    """A stream cut at the output ceiling ends inside the thinking, so the block
    carries no signature; sent back, the API refused it as a modified thinking
    block and the next turn died."""
    from raven.providers.anthropic_messages_provider import convert_messages

    _, converted = convert_messages(
        [
            {"role": "user", "content": "go"},
            {
                "role": "assistant",
                "content": "",
                "thinking_blocks": [
                    {"type": "thinking", "thinking": "cut off here", "signature": ""},
                    {"type": "thinking", "thinking": "settled", "signature": "sig-2"},
                    {"type": "redacted_thinking", "data": ""},
                ],
                "tool_calls": [{"id": "c1", "type": "function", "function": {"name": "read_file", "arguments": "{}"}}],
            },
            {"role": "tool", "tool_call_id": "c1", "content": "ok"},
        ]
    )
    replayed = [b for b in converted[1]["content"] if b["type"] in {"thinking", "redacted_thinking"}]
    assert replayed == [{"type": "thinking", "thinking": "settled", "signature": "sig-2"}]


async def test_anthropic_retries_once_at_the_ceiling_the_model_names(monkeypatch) -> None:
    """The default ceiling suits the current models; an older one refuses it and
    names its own limit, which is the one number the retry needs."""
    from raven.providers import anthropic_messages_provider as mod

    seen: list[dict] = []

    def handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content)
        seen.append(body)
        if body["max_tokens"] > 8192:
            return httpx.Response(
                400,
                json={
                    "type": "error",
                    "error": {
                        "type": "invalid_request_error",
                        "message": f"max_tokens: {body['max_tokens']} > 8192, which is the maximum allowed number "
                        "of output tokens for claude-3-5-sonnet-20241022",
                    },
                },
            )
        return httpx.Response(
            200,
            content=_anthropic_sse(
                {"type": "message_start", "message": {"usage": {"input_tokens": 3}}},
                {"type": "content_block_start", "index": 0, "content_block": {"type": "text", "text": ""}},
                {"type": "content_block_delta", "index": 0, "delta": {"type": "text_delta", "text": "fits"}},
                {"type": "content_block_stop", "index": 0},
                {"type": "message_delta", "delta": {"stop_reason": "end_turn"}, "usage": {"output_tokens": 1}},
                {"type": "message_stop"},
            ),
        )

    transport = httpx.MockTransport(handler)
    real_client = httpx.AsyncClient
    monkeypatch.setattr(mod.httpx, "AsyncClient", lambda *_a, **_kw: real_client(transport=transport))
    # An owner that knows nothing about this model, so the request starts at the claude fallback.
    monkeypatch.setattr(mod, "resolve_max_output_tokens", lambda *args, **kwargs: 64_000)
    provider = AnthropicMessagesProvider(
        api_key="k", api_base="https://api.anthropic.com/v1", default_model="claude-3-5-sonnet-20241022"
    )

    deltas = [d async for d in provider.chat_stream([{"role": "user", "content": "hi"}], reasoning_effort="high")]
    again = [d async for d in provider.chat_stream([{"role": "user", "content": "hi again"}], reasoning_effort="high")]

    # The refusal is earned once: the ceiling it named is remembered for the model.
    assert [b["max_tokens"] for b in seen] == [64000, 8192, 8192]
    assert seen[1]["reasoning"] == {"effort": "high"}
    assert "".join(d.content or "" for d in deltas) == "fits" and deltas[-1].finish_reason == "stop"
    assert again[-1].finish_reason == "stop"
    assert deltas[-1].max_tokens == again[-1].max_tokens == 8192


def _stream_ok(text: str) -> bytes:
    return _anthropic_sse(
        {"type": "message_start", "message": {"usage": {"input_tokens": 3}}},
        {"type": "content_block_start", "index": 0, "content_block": {"type": "text", "text": ""}},
        {"type": "content_block_delta", "index": 0, "delta": {"type": "text_delta", "text": text}},
        {"type": "content_block_stop", "index": 0},
        {"type": "message_delta", "delta": {"stop_reason": "end_turn"}, "usage": {"output_tokens": 1}},
        {"type": "message_stop"},
    )


def test_anthropic_fills_the_required_limit_from_model_metadata(monkeypatch) -> None:
    from raven.providers import rates

    monkeypatch.setattr(rates, "declared_max_output_tokens", lambda *args, **kwargs: 96_000)
    provider = AnthropicMessagesProvider(api_key="k", default_model="claude-opus-4-1")
    common = dict(messages=[{"role": "user", "content": "hi"}], tools=None, model=None, tool_choice=None, stream=True)

    body = provider._body(max_tokens=None, temperature=0.1, reasoning_effort="high", **common)
    pinned = provider._body(max_tokens=2048, temperature=0.1, reasoning_effort=None, **common)

    assert body["max_tokens"] == 96_000
    assert pinned["max_tokens"] == 2048


@pytest.mark.parametrize("pinned", [None, 8192])
def test_anthropic_required_limit_fits_a_small_custom_window(monkeypatch, pinned) -> None:
    from raven.providers import rates
    from raven.providers.binding import ModelBinding, use_binding

    monkeypatch.setattr(rates, "declared_max_output_tokens", lambda *args, **kwargs: None)
    provider = AnthropicMessagesProvider(api_key="k", default_model="custom-model")
    binding = ModelBinding(provider=provider, model="custom-model", configured_window=8192)

    with use_binding(binding):
        body = provider._body(
            model=None,
            messages=[{"role": "user", "content": "hi"}],
            tools=None,
            max_tokens=pinned,
            temperature=0.1,
            reasoning_effort=None,
            tool_choice=None,
            stream=True,
        )

    assert body["max_tokens"] == 4096


def test_anthropic_declared_limit_is_bounded_by_the_configured_window(monkeypatch) -> None:
    """A pinned window is the operator's statement about the endpoint. A declared
    ceiling above half of it cannot leave room for a prompt whatever the request
    asks, so the mandatory field follows the same half-window bound the fallback
    uses."""
    from raven.providers import rates
    from raven.providers.binding import ModelBinding, use_binding

    monkeypatch.setattr(rates, "declared_max_output_tokens", lambda *args, **kwargs: 96_000)
    provider = AnthropicMessagesProvider(api_key="k", default_model="claude-opus-4-1")

    with use_binding(ModelBinding(provider=provider, model="claude-opus-4-1", configured_window=32_768)):
        body = provider._body(
            model=None,
            messages=[{"role": "user", "content": "hi"}],
            tools=None,
            max_tokens=None,
            temperature=0.1,
            reasoning_effort=None,
            tool_choice=None,
            stream=True,
        )
        generation = provider.request_generation()

    assert body["max_tokens"] == 16_384
    assert generation["max_tokens"] == generation["output_ceiling"] == 16_384


async def test_anthropic_fallback_keeps_the_configured_window(monkeypatch) -> None:
    from raven.providers import rates
    from raven.providers.binding import ModelBinding, use_binding
    from raven.providers.lazy import LazyProvider

    monkeypatch.setattr(rates, "declared_max_output_tokens", lambda *args, **kwargs: None)
    monkeypatch.setattr(rates, "resolve_context_window", lambda *args, **kwargs: None)
    seen: list[tuple[str, int]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content)
        seen.append((body["model"], body["max_tokens"]))
        if body["model"] == "custom-primary":
            return httpx.Response(404, json={"error": {"message": "model not found"}})
        return httpx.Response(
            200,
            json={"content": [{"type": "text", "text": "ok"}], "stop_reason": "end_turn"},
        )

    real_client = httpx.AsyncClient
    transport = httpx.MockTransport(handler)
    monkeypatch.setattr(httpx, "AsyncClient", lambda **kwargs: real_client(transport=transport, **kwargs))
    inner = AnthropicMessagesProvider(
        api_key="test", api_base="https://example.test/v1", default_model="custom-primary"
    )
    provider = LazyProvider(lambda: inner, inner.default_model, inner.generation)
    with use_binding(ModelBinding(provider, inner.default_model, configured_window=32_768)):
        response = await provider.chat_with_retry(
            [{"role": "user", "content": "hi"}], model=inner.default_model, fallback_models=["custom-fallback"]
        )
        generation = provider.request_generation(model="custom-fallback")

    assert response.content == "ok"
    assert seen == [("custom-primary", 16_384), ("custom-fallback", 16_384)]
    assert response.max_tokens == generation["max_tokens"] == 16_384


async def test_a_400_that_named_no_ceiling_teaches_none(monkeypatch) -> None:
    """A summary-shaped call pins max_tokens=2048; the model answers that its
    thinking mode is the other one. That repair leaves the pin in place, and
    remembering the pin as the model's ceiling clamped every later request to
    2048 -- a 31x reduction, silently. Only a ceiling complaint teaches."""
    from raven.providers import anthropic_messages_provider as mod

    seen: list[dict] = []

    def handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content)
        seen.append(body)
        if "reasoning" in body:
            return httpx.Response(
                400,
                json={
                    "type": "error",
                    "error": {"type": "invalid_request_error", "message": "reasoning: Extra inputs are not permitted"},
                },
            )
        return httpx.Response(200, content=_stream_ok("ok"))

    transport = httpx.MockTransport(handler)
    real_client = httpx.AsyncClient
    monkeypatch.setattr(mod.httpx, "AsyncClient", lambda *_a, **_kw: real_client(transport=transport))
    monkeypatch.setattr(mod, "resolve_max_output_tokens", lambda *args, **kwargs: 64_000)
    provider = AnthropicMessagesProvider(
        api_key="k", api_base="https://api.anthropic.com/v1", default_model="claude-sonnet-4-5"
    )

    short = [
        d
        async for d in provider.chat_stream(
            [{"role": "user", "content": "curate"}], max_tokens=2048, reasoning_effort="high"
        )
    ]
    ordinary = [
        d async for d in provider.chat_stream([{"role": "user", "content": "build the page"}], reasoning_effort="high")
    ]

    assert short[-1].finish_reason == "stop" and ordinary[-1].finish_reason == "stop"
    # The ordinary turn earns the same effort 400 once, then goes through -- at
    # the owner's number, not the earlier pin.
    assert [b["max_tokens"] for b in seen] == [2048, 2048, 64000, 64000]
    assert seen[1]["thinking"]["type"] == "enabled" and "reasoning" not in seen[1]
    assert provider._ceilings == {}


def test_anthropic_sends_no_temperature_to_a_model_that_thinks_by_default() -> None:
    """Claude 4.7 and later think adaptively unless told otherwise, and a
    thinking request accepts no temperature but the default; the repository's
    0.1 on the ordinary request (no reasoning effort configured) was refused."""
    from raven.providers.anthropic_messages_provider import rewrite_on_400

    quiet = _anthropic_body(model="anthropic/claude-opus-5", reasoning_effort=None, temperature=0.1)
    assert "temperature" not in quiet and "thinking" not in quiet
    older = _anthropic_body(model="claude-haiku-4-5", reasoning_effort=None, temperature=0.1)
    assert older["temperature"] == 0.1
    assert rewrite_on_400(older, "temperature may only be set to 1 when thinking is enabled") == "temperature"
    assert "temperature" not in older


async def test_the_anthropic_transport_lets_the_cache_optimizer_place_breakpoints() -> None:
    """The base default says no provider caches; this transport must say yes
    for a Claude model, or the strategy places no marks and every request of a
    150k-token design session is billed uncached."""
    from raven.token_wise.cache_optimizer import CacheOptimizer

    provider = AnthropicMessagesProvider(
        api_key="k",
        api_base="https://openrouter.ai/api/v1",
        default_model="openrouter/claude-opus-5",
        provider_name="openrouter",
    )
    assert provider.supports_prompt_caching("openrouter/claude-opus-5") is True
    assert provider.supports_prompt_caching("openrouter/gpt-5.6-sol") is False

    optimizer = CacheOptimizer(supports_caching=provider.supports_prompt_caching)
    messages = [{"role": "system", "content": "rules"}, {"role": "user", "content": "hi"}]
    tools = [
        {
            "type": "function",
            "function": {"name": "noop", "description": "n", "parameters": {"type": "object", "properties": {}}},
        }
    ]
    messages, tools, model = await optimizer.before_llm_call(messages, tools, "openrouter/claude-opus-5")
    body = provider._body(
        messages=messages,
        tools=tools,
        model=model,
        max_tokens=64,
        temperature=0.7,
        reasoning_effort=None,
        tool_choice=None,
        stream=False,
    )
    assert json.dumps(body).count("cache_control") == 3


async def test_tail_breakpoints_survive_the_anthropic_conversion() -> None:
    """The optimizer marks the last block of the last two messages. On a turn
    that only called a tool the marked text block is empty and dropped, and a
    tool result is wrapped in a tool_result block; both used to lose the mark,
    which left every iteration of a tool loop cached only up to the system
    prompt (16.8k of a 150k prefix in production)."""
    from raven.token_wise.cache_optimizer import CacheOptimizer

    messages = [
        {"role": "system", "content": "rules"},
        {"role": "user", "content": "go"},
        {
            "role": "assistant",
            "content": "",
            "tool_calls": [{"id": "toolu_1", "type": "function", "function": {"name": "exec", "arguments": "{}"}}],
        },
        {"role": "tool", "tool_call_id": "toolu_1", "content": [{"type": "text", "text": "ok"}]},
    ]
    marked, _, _ = await CacheOptimizer(supports_caching=lambda _m: True).before_llm_call(
        messages, None, "openrouter/claude-opus-5"
    )
    system, wire = convert_messages(marked)
    assert "cache_control" in system[-1]
    assistant, tool_result = wire[-2], wire[-1]
    assert assistant["content"][-1]["type"] == "tool_use" and "cache_control" in assistant["content"][-1]
    assert tool_result["content"][-1]["type"] == "tool_result" and "cache_control" in tool_result["content"][-1]
    assert not any("cache_control" in inner for inner in tool_result["content"][-1]["content"])

    # The marked turn must render exactly like the same turn once the mark has
    # moved on, or the cached prefix breaks at every iteration.
    _, unmarked = convert_messages(messages)
    assert [b for b in assistant["content"] if "cache_control" not in b] == unmarked[-2]["content"][:-1]
    assert {k: v for k, v in assistant["content"][-1].items() if k != "cache_control"} == unmarked[-2]["content"][-1]


async def test_a_messages_stream_cut_after_its_first_delta_is_not_asked_again(monkeypatch):
    """The messages adapter catches a connection that died mid-answer and reports
    it as a terminal error delta instead of raising -- the tree's only producer of
    that shape, and the one the rule about rendered output used to miss. The call
    comes back with the failure's own account and a verdict spent of its retry, so
    the caller's ladder does not draw the same answer from the top again."""
    from raven.providers.streaming import stream_llm_call

    async def cut_after_two_deltas():
        yield _anthropic_sse(
            {"type": "message_start", "message": {"usage": {"input_tokens": 3}}},
            {"type": "content_block_start", "index": 0, "content_block": {"type": "text", "text": ""}},
            {"type": "content_block_delta", "index": 0, "delta": {"type": "text_delta", "text": "the first "}},
            {"type": "content_block_delta", "index": 0, "delta": {"type": "text_delta", "text": "half"}},
        )
        raise httpx.ReadError("connection reset by peer")

    asked: list[httpx.Request] = []

    def handler(request):
        asked.append(request)
        return httpx.Response(200, content=cut_after_two_deltas())

    real_client = httpx.AsyncClient
    monkeypatch.setattr(httpx, "AsyncClient", lambda **kw: real_client(transport=httpx.MockTransport(handler), **kw))
    provider = AnthropicMessagesProvider(
        api_key="test", api_base="https://api.anthropic.com", provider_name="claude", default_model="test"
    )
    seen: list[str] = []

    async def on_delta(text: str) -> None:
        seen.append(text)

    response = await stream_llm_call(
        provider,
        messages=[{"role": "user", "content": "hi"}],
        tools=None,
        model="test",
        on_token_delta=on_delta,
        retry_delays=(0.0, 0.0),
    )

    assert seen == ["the first ", "half"]
    assert len(asked) == 1, "the helper's own reconnect budget was not spent on it"
    assert response.finish_reason == "error"
    assert response.error_classification is not None
    assert response.error_classification.retryable is False
    assert (response.content or "").startswith("Error calling LLM (")
    assert "the first half" not in (response.content or "")


async def test_a_200_error_body_is_an_upstream_error(monkeypatch) -> None:
    """An overloaded endpoint can answer HTTP 200 with an error object where a
    message belongs. Parsed as a reply it had no content and no stop reason, so it
    read as an empty response and the loop repaired a healthy request instead of
    waiting the upstream out."""
    from raven.providers import anthropic_messages_provider as mod

    def handler(request):
        return httpx.Response(
            200, json={"type": "error", "error": {"type": "overloaded_error", "message": "Overloaded"}}
        )

    real_client = httpx.AsyncClient
    monkeypatch.setattr(
        mod.httpx, "AsyncClient", lambda *_a, **kw: real_client(transport=httpx.MockTransport(handler), **kw)
    )
    monkeypatch.setattr(mod, "resolve_max_output_tokens", lambda *args, **kwargs: 64_000)
    provider = AnthropicMessagesProvider(
        api_key="k", api_base="https://api.anthropic.com/v1", default_model="claude-sonnet-5-5"
    )

    response = await provider.chat([{"role": "user", "content": "hi"}], model="claude-sonnet-5-5")

    assert response.finish_reason == "error"
    assert response.error_classification is not None
    assert response.error_classification.retryable is True
    assert "overloaded_error" in (response.content or "")


def test_a_missing_stop_reason_reads_unknown() -> None:
    """A body that carries a reply and no stop_reason never said how it ended, and
    saying ``stop`` for it is what made a cut reply indistinguishable from a
    finished one."""
    from raven.providers.anthropic_messages_provider import parse_message

    response = parse_message(
        {"content": [{"type": "text", "text": "partial"}], "usage": {"input_tokens": 3, "output_tokens": 1}}
    )

    assert response.content == "partial"
    assert response.finish_reason == "unknown"


def test_context_window_exceeded_stop_reason_reads_length() -> None:
    """``model_context_window_exceeded`` is a cut, like ``max_tokens``; passed through
    raw it never matched ``flag_truncation``'s ``length`` and a cut reply read as complete."""
    from raven.providers.anthropic_messages_provider import parse_message
    from raven.providers.truncation import flag_truncation

    response = parse_message(
        {
            "content": [{"type": "text", "text": "partial"}],
            "stop_reason": "model_context_window_exceeded",
            "usage": {"input_tokens": 3, "output_tokens": 1},
        }
    )

    assert response.finish_reason == "length"
    assert response.truncation_reason == "context_window"
    _, truncated = flag_truncation(
        finish_reason=response.finish_reason,
        usage=response.usage,
        tool_calls=response.tool_calls,
        truncation_reason=response.truncation_reason,
    )
    assert truncated is True


@pytest.mark.parametrize("stop_reason", ["max_tokens", "model_context_window_exceeded"])
def test_a_cut_tool_call_reads_length(stop_reason: str) -> None:
    """A reply cut at a ceiling must not report ``tool_calls``: the last call may be
    half-written, and ``flag_truncation`` only refuses it when the finish is ``length``.
    The streaming path already reports ``length`` beside tool calls; both paths agree."""
    from raven.providers.anthropic_messages_provider import parse_message
    from raven.providers.truncation import flag_truncation

    response = parse_message(
        {
            "content": [
                {"type": "text", "text": "calling"},
                {"type": "tool_use", "id": "toolu_1", "name": "read_file", "input": {"path": "a"}},
            ],
            "stop_reason": stop_reason,
            "usage": {"input_tokens": 3, "output_tokens": 1},
        }
    )

    assert response.finish_reason == "length"
    expected_reason = "context_window" if stop_reason == "model_context_window_exceeded" else None
    assert response.truncation_reason == expected_reason
    _, truncated = flag_truncation(
        finish_reason=response.finish_reason,
        usage=response.usage,
        tool_calls=response.tool_calls,
        truncation_reason=response.truncation_reason,
    )
    assert truncated is True
    assert response.tool_calls[-1].run_meta is not None
    assert response.tool_calls[-1].run_meta.truncation is not None
    assert response.tool_calls[-1].run_meta.truncation.reason == expected_reason


def test_a_completed_tool_call_still_reads_tool_calls() -> None:
    """The cut-finish exception must not swallow the ordinary case: a reply that
    carries calls under a plain ``end_turn`` still reports ``tool_calls``."""
    from raven.providers.anthropic_messages_provider import parse_message

    response = parse_message(
        {
            "content": [{"type": "tool_use", "id": "toolu_1", "name": "read_file", "input": {"path": "a"}}],
            "stop_reason": "end_turn",
            "usage": {"input_tokens": 3, "output_tokens": 1},
        }
    )

    assert response.finish_reason == "tool_calls"
    assert response.tool_calls


async def test_context_window_exceeded_reads_length_from_a_stream() -> None:
    """The mapping answers for both response paths; a streamed cut must read
    ``length`` too, or the last tool call it carries is dispatched."""
    from raven.providers.anthropic_messages_provider import consume_message_stream

    body = _anthropic_sse(
        {"type": "message_start", "message": {"usage": {"input_tokens": 3}}},
        {"type": "content_block_start", "index": 0, "content_block": {"type": "text", "text": ""}},
        {"type": "content_block_delta", "index": 0, "delta": {"type": "text_delta", "text": "partial"}},
        {
            "type": "message_delta",
            "delta": {"stop_reason": "model_context_window_exceeded"},
            "usage": {"output_tokens": 1},
        },
        {"type": "message_stop"},
    )
    deltas = [d async for d in consume_message_stream(httpx.Response(200, content=body), timeout=5.0)]

    assert deltas[-1].finish_reason == "length"
    assert deltas[-1].truncation_reason == "context_window"


def test_context_window_exceeded_keeps_its_raw_reason_in_the_log() -> None:
    """``length`` is what downstream reads, but it no longer says the window -- not the
    output ceiling -- ran out, and the two need different fixes; the log keeps that."""
    from loguru import logger

    from raven.providers.anthropic_messages_provider import parse_message

    records: list[str] = []
    sink_id = logger.add(lambda message: records.append(message.record["message"]), level="WARNING")
    try:
        parse_message(
            {
                "content": [{"type": "text", "text": "partial"}],
                "stop_reason": "model_context_window_exceeded",
                "usage": {"input_tokens": 3, "output_tokens": 1},
            }
        )
    finally:
        logger.remove(sink_id)

    assert any("model_context_window_exceeded" in record for record in records)


async def test_message_stop_without_a_stop_reason_reads_unknown() -> None:
    """``message_stop`` closes the stream, it does not say why the model stopped;
    that is ``message_delta``'s ``stop_reason``. A stream that closes without one
    was reported as a normal end."""
    from raven.providers.anthropic_messages_provider import consume_message_stream

    body = _anthropic_sse(
        {"type": "message_start", "message": {"usage": {"input_tokens": 3}}},
        {"type": "content_block_start", "index": 0, "content_block": {"type": "text", "text": ""}},
        {"type": "content_block_delta", "index": 0, "delta": {"type": "text_delta", "text": "half an answ"}},
        {"type": "message_stop"},
    )
    deltas = [d async for d in consume_message_stream(httpx.Response(200, content=body), timeout=5.0)]

    assert "".join(d.content or "" for d in deltas) == "half an answ"
    assert deltas[-1].finish_reason == "unknown"


async def test_a_refusal_stop_reason_passes_through() -> None:
    """``refusal`` is the model's own decision not to answer. Mapped to ``stop`` it
    would read as a reply that happened to be short."""
    from raven.providers.anthropic_messages_provider import consume_message_stream, parse_message

    whole = parse_message(
        {
            "content": [{"type": "text", "text": "I can't help with that."}],
            "stop_reason": "refusal",
            "usage": {"input_tokens": 3, "output_tokens": 6},
        }
    )
    assert whole.finish_reason == "refusal"
    assert whole.content == "I can't help with that."

    body = _anthropic_sse(
        {"type": "message_start", "message": {"usage": {"input_tokens": 3}}},
        {"type": "content_block_start", "index": 0, "content_block": {"type": "text", "text": ""}},
        {"type": "content_block_delta", "index": 0, "delta": {"type": "text_delta", "text": "I can't help with that."}},
        {"type": "message_delta", "delta": {"stop_reason": "refusal"}, "usage": {"output_tokens": 6}},
        {"type": "message_stop"},
    )
    deltas = [d async for d in consume_message_stream(httpx.Response(200, content=body), timeout=5.0)]

    assert deltas[-1].finish_reason == "refusal"


@pytest.mark.parametrize("protocol", ["responses", "messages", "messages_stream"])
@pytest.mark.parametrize(
    "name,endpoint",
    [
        ("openrouter", "https://openrouter.ai/api/v1"),
        ("custom", "https://gateway.example/v1"),
    ],
)
@pytest.mark.parametrize(
    "cost,expected_cost", [(0.84, 0.84), (0, 0), (None, None), (-1, None), (True, None), ("0.84", None)]
)
async def test_native_routes_preserve_reported_usage(monkeypatch, protocol, name, endpoint, cost, expected_cost):
    from raven.agent.loop.main import AgentLoop
    from raven.providers.anthropic_messages_provider import AnthropicMessagesProvider
    from raven.providers.openai_responses_provider import OpenAIResponsesProvider
    from raven.providers.streaming import stream_llm_call

    def without_missing_cost(value):
        if isinstance(value, dict):
            return {key: without_missing_cost(item) for key, item in value.items() if key != "cost" or item is not None}
        if isinstance(value, list):
            return [without_missing_cost(item) for item in value]
        return value

    def handler(request):
        if protocol == "responses":
            events = [
                {"type": "response.output_text.delta", "delta": "ok"},
                {
                    "type": "response.completed",
                    "response": {
                        "status": "completed",
                        "usage": {
                            "input_tokens": 100,
                            "output_tokens": 5,
                            "total_tokens": 105,
                            "cost": cost,
                            "input_tokens_details": {"cached_tokens": 60, "cache_write_tokens": 10},
                        },
                    },
                },
            ]
            return httpx.Response(200, content=_anthropic_sse(*without_missing_cost(events)))
        usage = {
            "input_tokens": 30,
            "output_tokens": 5,
            "cache_read_input_tokens": 60,
            "cache_creation_input_tokens": 10,
            "cost": cost,
        }
        if protocol == "messages":
            return httpx.Response(
                200,
                json={
                    "content": [{"type": "text", "text": "ok"}],
                    "stop_reason": "end_turn",
                    "usage": without_missing_cost(usage),
                },
            )
        events = [
            {"type": "message_start", "message": {"usage": {**usage, "cost": None}}},
            {"type": "content_block_delta", "index": 0, "delta": {"type": "text_delta", "text": "ok"}},
            {
                "type": "message_delta",
                "delta": {"stop_reason": "end_turn"},
                "usage": {"output_tokens": 5, "cost": cost},
            },
            {"type": "message_stop"},
        ]
        return httpx.Response(200, content=_anthropic_sse(*without_missing_cost(events)))

    real_client = httpx.AsyncClient
    monkeypatch.setattr(httpx, "AsyncClient", lambda **kw: real_client(transport=httpx.MockTransport(handler), **kw))
    provider_class = OpenAIResponsesProvider if protocol == "responses" else AnthropicMessagesProvider
    provider = provider_class(api_key="test", api_base=endpoint, provider_name=name, default_model="test")
    if protocol == "messages_stream":
        response = await stream_llm_call(
            provider, messages=[{"role": "user", "content": "hi"}], tools=None, model="test"
        )
    else:
        response = await provider.chat(messages=[{"role": "user", "content": "hi"}], model="test")
    assert response.finish_reason == "stop", response.content
    snap = AgentLoop._build_usage_snapshot(response, "test", "session")
    assert snap.cost_usd == expected_cost
    assert (snap.input_tokens, snap.output_tokens, snap.cache_read_tokens, snap.cache_write_tokens) == (30, 5, 60, 10)


async def test_responses_partial_usage_preserves_cost_and_cache():
    from raven.providers.openai_codex_provider import _consume_sse
    from raven.providers.usage import responses_usage

    events = [
        {
            "type": "response.completed",
            "response": {
                "status": "completed",
                "usage": {
                    "input_tokens": 100,
                    "output_tokens": 5,
                    "cost": 0.4,
                    "input_tokens_details": {"cached_tokens": 60},
                },
            },
        },
        {
            "type": "response.done",
            "response": {
                "status": "completed",
                "usage": {
                    "cost": None,
                    "total_tokens": 105,
                    "input_tokens_details": {"cached_tokens": None},
                },
            },
        },
    ]
    sink = {}
    response = httpx.Response(200, content=_anthropic_sse(*events))
    await _consume_sse(response, 5, usage_sink=sink)
    usage = responses_usage(sink)
    assert usage["cost_usd"] == 0.4
    assert usage["cache_read_input_tokens"] == 60
    assert usage["prompt_tokens"] == 100
    assert usage["cache_creation_input_tokens"] is None


async def _replayed_deepseek_call(monkeypatch, provider_name: str) -> dict:
    """The ``function_call`` item a Responses request carries for a call DeepSeek made."""
    stored = "call_00_X7zvK6OV6d9sEe9g9NoD4128|485256fc-a47f-41be-b14f-2c4a662ddbaf"
    sent: list[dict] = []

    def handler(request: httpx.Request) -> httpx.Response:
        sent.append(json.loads(request.content))
        return httpx.Response(200, content=_anthropic_sse({"type": "response.completed", "response": {}}))

    real_client = httpx.AsyncClient
    monkeypatch.setattr(httpx, "AsyncClient", lambda **kw: real_client(transport=httpx.MockTransport(handler), **kw))
    provider = OpenAIResponsesProvider(
        api_key="test", api_base="https://api.example/v1", provider_name=provider_name, default_model="test"
    )
    await provider.chat(
        messages=[
            {"role": "user", "content": "read the skill"},
            {
                "role": "assistant",
                "content": "",
                "tool_calls": [
                    {"id": stored, "type": "function", "function": {"name": "read_skill", "arguments": "{}"}}
                ],
            },
            {"role": "tool", "tool_call_id": stored, "name": "read_skill", "content": "the skill"},
        ],
        model="test",
    )
    [call] = [item for item in sent[0]["input"] if item.get("type") == "function_call"]
    return call


def _capture_responses_requests(monkeypatch) -> list[dict]:
    """Record the JSON body of every Responses call made in the test."""
    sent: list[dict] = []

    def handler(request: httpx.Request) -> httpx.Response:
        sent.append(json.loads(request.content))
        return httpx.Response(200, content=_anthropic_sse({"type": "response.completed", "response": {}}))

    real_client = httpx.AsyncClient
    monkeypatch.setattr(httpx, "AsyncClient", lambda **kw: real_client(transport=httpx.MockTransport(handler), **kw))
    return sent


async def test_responses_model_overrides_unwrap_extra_body(monkeypatch) -> None:
    sent: list[dict] = []

    def handler(request: httpx.Request) -> httpx.Response:
        sent.append(json.loads(request.content))
        return httpx.Response(200, content=_anthropic_sse({"type": "response.completed", "response": {}}))

    real_client = httpx.AsyncClient
    monkeypatch.setattr(httpx, "AsyncClient", lambda **kw: real_client(transport=httpx.MockTransport(handler), **kw))
    provider = OpenAIResponsesProvider(
        api_key="test",
        api_base="https://api.example/v1",
        default_model="deepseek/deepseek-v4.1-flash-1017",
        model_overrides={
            "deepseek-v4.1": {
                "temperature": 0.2,
                "provider": {"order": ["DirectInfra"]},
                "extra_body": {
                    "provider": {"order": ["DeepInfra"]},
                    "reasoning": {"effort": "high"},
                },
            }
        },
    )

    await provider.chat(messages=[{"role": "user", "content": "hello"}], model=provider.default_model)

    assert sent[0]["temperature"] == 0.2
    assert sent[0]["provider"] == {"order": ["DirectInfra"]}
    assert sent[0]["reasoning"] == {"effort": "high"}
    assert "extra_body" not in sent[0]

    provider.model_overrides = {"deepseek-v4.1": {"max_output_tokens": 123}}
    await provider.chat(messages=[{"role": "user", "content": "hello again"}], model=provider.default_model)

    assert "max_output_tokens" not in sent[0]
    assert sent[1]["max_output_tokens"] == 123
    assert "extra_body" not in sent[1]


@pytest.mark.parametrize("extra_body", ["legacy-string", None, ["provider"]], ids=["string", "null", "list"])
async def test_responses_model_overrides_warn_when_extra_body_is_not_a_dict(monkeypatch, extra_body) -> None:
    sent = _capture_responses_requests(monkeypatch)
    warnings: list[str] = []
    sink_id = logger.add(lambda message: warnings.append(message.record["message"]), level="WARNING")
    try:
        provider = OpenAIResponsesProvider(
            api_key="test",
            api_base="https://api.example/v1",
            default_model="deepseek/deepseek-v4.1-flash-1017",
            model_overrides={"deepseek-v4.1": {"temperature": 0.2, "extra_body": extra_body}},
        )
        await provider.chat(messages=[{"role": "user", "content": "hello"}], model=provider.default_model)
    finally:
        logger.remove(sink_id)

    assert sent[0]["extra_body"] == extra_body
    assert sent[0]["temperature"] == 0.2
    extra_body_warnings = [message for message in warnings if "extra_body" in message]
    assert len(extra_body_warnings) == 1
    assert "not a dict" in extra_body_warnings[0]
    assert "literal field" in extra_body_warnings[0]


async def test_responses_model_overrides_accept_an_empty_extra_body_without_a_warning(monkeypatch) -> None:
    sent = _capture_responses_requests(monkeypatch)
    warnings: list[str] = []
    sink_id = logger.add(lambda message: warnings.append(message.record["message"]), level="WARNING")
    try:
        provider = OpenAIResponsesProvider(
            api_key="test",
            api_base="https://api.example/v1",
            default_model="deepseek/deepseek-v4.1-flash-1017",
            model_overrides={"deepseek-v4.1": {"temperature": 0.2, "extra_body": {}}},
        )
        await provider.chat(messages=[{"role": "user", "content": "hello"}], model=provider.default_model)
    finally:
        logger.remove(sink_id)

    assert sent[0]["temperature"] == 0.2
    assert "extra_body" not in sent[0]
    assert warnings == []


async def test_responses_adapter_fields_written_after_overrides_win(monkeypatch) -> None:
    """The adapter's late writes replace overrides for the same four fields."""
    sent = _capture_responses_requests(monkeypatch)
    tools = [
        {
            "type": "function",
            "function": {"name": "noop", "description": "nothing", "parameters": {"type": "object", "properties": {}}},
        }
    ]
    provider = OpenAIResponsesProvider(
        api_key="test",
        api_base="https://api.example/v1",
        default_model="deepseek/deepseek-v4.1-flash-1017",
        model_overrides={
            "deepseek-v4.1": {
                "prompt_cache_key": "from-override",
                "parallel_tool_calls": False,
                "extra_body": {
                    "prompt_cache_key": "from-extra-body",
                    "tools": [],
                    "tool_choice": "none",
                    "parallel_tool_calls": False,
                    "reasoning": {"effort": "high"},
                },
            }
        },
    )

    await provider.chat(
        messages=[{"role": "system", "content": "rules"}, {"role": "user", "content": "hello"}],
        tools=tools,
        model=provider.default_model,
    )

    body = sent[0]
    assert body["prompt_cache_key"] not in {"from-override", "from-extra-body"}
    assert body["tools"] == [
        {
            "type": "function",
            "name": "noop",
            "description": "nothing",
            "parameters": {"type": "object", "properties": {}},
            "strict": False,
        }
    ]
    assert body["tool_choice"] == "auto"
    assert body["parallel_tool_calls"] is True
    assert body["reasoning"] == {"effort": "high"}
    assert "extra_body" not in body


def _anthropic_merged_body(provider: AnthropicMessagesProvider, model: str = "claude-haiku-4-5") -> dict:
    return provider._body(
        messages=[{"role": "user", "content": "hello"}],
        tools=None,
        model=model,
        max_tokens=None,
        temperature=0.7,
        reasoning_effort=None,
        tool_choice=None,
        stream=False,
    )


def test_anthropic_model_overrides_unwrap_extra_body() -> None:
    provider = AnthropicMessagesProvider(
        api_key="k",
        api_base="https://api.anthropic.com/v1",
        default_model="claude-haiku-4-5",
        model_overrides={
            "claude-haiku-4-5": {
                "max_tokens": 222,
                "extra_body": {"max_tokens": 111, "metadata": {"user_id": "u"}},
            }
        },
    )

    body = _anthropic_merged_body(provider)

    assert body["max_tokens"] == 222
    assert body["metadata"] == {"user_id": "u"}
    assert "extra_body" not in body


@pytest.mark.parametrize("extra_body", ["legacy-string", None, ["provider"]], ids=["string", "null", "list"])
def test_anthropic_model_overrides_warn_when_extra_body_is_not_a_dict(extra_body) -> None:
    provider = AnthropicMessagesProvider(
        api_key="k",
        api_base="https://api.anthropic.com/v1",
        default_model="claude-haiku-4-5",
        model_overrides={"claude-haiku-4-5": {"max_tokens": 222, "extra_body": extra_body}},
    )
    warnings: list[str] = []
    sink_id = logger.add(lambda message: warnings.append(message.record["message"]), level="WARNING")
    try:
        body = _anthropic_merged_body(provider)
    finally:
        logger.remove(sink_id)

    assert body["extra_body"] == extra_body
    assert body["max_tokens"] == 222
    extra_body_warnings = [message for message in warnings if "extra_body" in message]
    assert len(extra_body_warnings) == 1
    assert "not a dict" in extra_body_warnings[0]
    assert "literal field" in extra_body_warnings[0]


def test_anthropic_model_overrides_accept_an_empty_extra_body_without_a_warning() -> None:
    provider = AnthropicMessagesProvider(
        api_key="k",
        api_base="https://api.anthropic.com/v1",
        default_model="claude-haiku-4-5",
        model_overrides={"claude-haiku-4-5": {"max_tokens": 222, "extra_body": {}}},
    )
    warnings: list[str] = []
    sink_id = logger.add(lambda message: warnings.append(message.record["message"]), level="WARNING")
    try:
        body = _anthropic_merged_body(provider)
    finally:
        logger.remove(sink_id)

    assert body["max_tokens"] == 222
    assert "extra_body" not in body
    assert warnings == []


def test_anthropic_learned_ceiling_clamps_an_extra_body_max_tokens() -> None:
    """The one late repair that replaces a merged value is the learned ceiling."""
    provider = AnthropicMessagesProvider(
        api_key="k",
        api_base="https://api.anthropic.com/v1",
        default_model="claude-haiku-4-5",
        model_overrides={"claude-haiku-4-5": {"extra_body": {"max_tokens": 500, "metadata": {"user_id": "u"}}}},
    )
    provider._ceilings[provider.wire_model_id("claude-haiku-4-5")] = 100

    body = _anthropic_merged_body(provider)

    assert body["max_tokens"] == 100
    assert body["metadata"] == {"user_id": "u"}
    assert "extra_body" not in body


async def test_openai_responses_replays_another_vendors_call_under_an_id_it_accepts(monkeypatch) -> None:
    """OpenAI's own endpoint polices the item id the way the Codex backend does."""
    call = await _replayed_deepseek_call(monkeypatch, "openai")

    assert call["id"].startswith("fc_")
    assert call["call_id"] == "call_00_X7zvK6OV6d9sEe9g9NoD4128"


async def test_deepseek_gets_its_own_item_id_back(monkeypatch) -> None:
    """Nothing but OpenAI refused a foreign id, and DeepSeek took its own back on
    every replay; what it does with them is its business, so they stay."""
    call = await _replayed_deepseek_call(monkeypatch, "deepseek")

    assert call["id"] == "485256fc-a47f-41be-b14f-2c4a662ddbaf"


@pytest.mark.parametrize("stream", [False, True], ids=["chat", "stream"])
async def test_model_switch_replays_paired_unique_tool_ids(monkeypatch, stream: bool) -> None:
    sent = _capture_responses_requests(monkeypatch)
    deepseek_id = "485256fc-a47f-41be-b14f-2c4a662ddbaf"
    stored_ids = [f"call_shared|{deepseek_id}", "call_shared|fc_gpt", "call_shared|fc_gpt"]
    messages = [{"role": "user", "content": "Read both files"}]
    for index, stored in enumerate(stored_ids):
        messages.extend(
            [
                {
                    "role": "assistant",
                    "tool_calls": [
                        {"id": stored, "type": "function", "function": {"name": "read_file", "arguments": "{}"}}
                    ],
                },
                {"role": "tool", "tool_call_id": stored if index < 2 else "call_shared", "content": stored},
            ]
        )
    saved = deepcopy(messages)
    routes = (
        ("deepseek", "deepseek/deepseek-flash"),
        ("custom", "custom/gpt-6.2-sol"),
        ("deepseek", "deepseek/deepseek-flash"),
    )
    for name, model in routes:
        provider = OpenAIResponsesProvider(
            api_key="test", api_base="https://api.example/v1", provider_name=name, default_model=model
        )
        if stream:
            assert [delta async for delta in provider.chat_stream(messages)][-1].finish_reason == "stop"
        else:
            assert (await provider.chat(messages)).finish_reason == "stop"

    for request in sent:
        calls = [item for item in request["input"] if item.get("type") == "function_call"]
        outputs = [item for item in request["input"] if item.get("type") == "function_call_output"]
        assert len({call["call_id"] for call in calls}) == len(stored_ids)
        assert len({call["id"] for call in calls}) == len(stored_ids)
        assert [call["call_id"] for call in calls] == [output["call_id"] for output in outputs]
        assert [output["output"] for output in outputs] == stored_ids
    assert next(item["id"] for item in sent[0]["input"] if item.get("type") == "function_call") == deepseek_id
    assert all(item["id"].startswith("fc_") for item in sent[1]["input"] if item.get("type") == "function_call")
    assert sent[2]["input"] == sent[0]["input"]
    assert messages == saved


@pytest.mark.parametrize("protocol", ["chat", "anthropic"])
@pytest.mark.parametrize("result_id", ["call_shared|fc_shared", "call_shared"], ids=["composite", "bare"])
def test_model_switch_pairs_each_occurrence_of_a_repeated_tool_id(protocol: str, result_id: str) -> None:
    stored_id = "call_shared|fc_shared"
    messages = [
        {"role": "user", "content": "Read both files"},
        {
            "role": "assistant",
            "tool_calls": [
                {"id": stored_id, "type": "function", "function": {"name": "read_file", "arguments": "{}"}},
                {"id": stored_id, "type": "function", "function": {"name": "read_file", "arguments": "{}"}},
            ],
        },
        {"role": "tool", "tool_call_id": stored_id, "content": "first"},
        {"role": "tool", "tool_call_id": result_id, "content": "second"},
    ]
    if protocol == "chat":
        converted = LiteLLMProvider._sanitize_messages(messages, require_reasoning_key=True)
        call_ids = [call["id"] for call in converted[1]["tool_calls"]]
        result_ids = [result["tool_call_id"] for result in converted[2:]]
        assert converted[1]["reasoning_content"] == " "
        assert all(len(call_id) == 9 and call_id.isalnum() for call_id in call_ids)
    else:
        _, converted = convert_messages(messages)
        call_ids = [block["id"] for block in converted[1]["content"] if block["type"] == "tool_use"]
        result_ids = [block["tool_use_id"] for block in converted[2]["content"] if block["type"] == "tool_result"]
        assert all(call_id.startswith("toolu_") for call_id in call_ids)
    assert len(set(call_ids)) == 2
    assert result_ids == call_ids


@pytest.mark.parametrize("model", ["claude-opus-5", "anthropic/claude-haiku-4-5"])
def test_anthropic_model_defaults_preserve_manual_overrides(model):
    assert effective_protocol(None, model) == "anthropic"
    assert effective_protocol(_config(model).providers.custom, model) == "anthropic"
    for protocol in ("chat", "responses"):
        config = _config(model, override=protocol)
        assert effective_protocol(config.providers.custom, model) == protocol


@pytest.mark.parametrize("model", ["glm-5.3-flash", "z-ai/GLM-5", "openrouter/z-ai/glm-5.3-flash"])
def test_a_glm_model_is_not_inferred_onto_the_anthropic_wire(model):
    """It was, for two days, and the Messages transport has to turn an effort into a
    token budget -- which the gateway serving these models ignores. Over chat the
    effort goes out as an effort. An explicit protocol still wins, as always."""
    assert effective_protocol(None, model) == "chat"
    assert isinstance(make_provider(_config(model)), LiteLLMProvider)
    config = _config(model, override="anthropic")
    assert effective_protocol(config.providers.custom, model) == "anthropic"


def test_explicit_gemini_native_protocol_does_not_fall_back():
    from raven.providers.auth import MissingCredentialsError

    config = _provider_config("gemini", "gemini/gemini-2.5-pro", override="responses")
    with pytest.raises(MissingCredentialsError, match="requires an explicit API base"):
        make_provider(config)


def test_direct_glm_uses_vendor_anthropic_endpoint_when_asked_for_it():
    """The vendor's Anthropic-compatible address is still declared and still used --
    but only when the operator names the protocol. Inferring it from the model name
    is what put every glm model on a wire that cannot carry an effort."""
    config = _provider_config("zai", "zai/glm-4.6", override="anthropic")
    provider = make_provider(config)
    assert isinstance(provider, AnthropicMessagesProvider)
    assert provider.api_base == "https://api.z.ai/api/anthropic"
    assert provider.api_protocol == effective_protocol(config.providers.get("zai"), "zai/glm-4.6")
    assert effective_protocol(_provider_config("zai", "zai/glm-4.6").providers.get("zai"), "zai/glm-4.6") == "chat"


def test_explicit_native_protocol_requires_vendor_address():
    from raven.providers.auth import MissingCredentialsError

    config = _provider_config("zai", "zai/glm-4.6", override="responses")
    with pytest.raises(MissingCredentialsError, match="requires an explicit API base"):
        make_provider(config)


def test_direct_glm_with_explicit_endpoint_uses_that_endpoint():
    config = _provider_config("zai", "zai/glm-4.6", override="anthropic")
    config.providers.get("zai").api_base = "https://vendor.example/anthropic"
    provider = make_provider(config)
    assert isinstance(provider, AnthropicMessagesProvider)
    assert provider.api_base == "https://vendor.example/anthropic"


@pytest.mark.parametrize(
    "vendor,model,base",
    [
        ("deepseek", "deepseek/deepseek-v4-pro", "https://api.deepseek.com"),
        ("volcengine", "volcengine/doubao-seed-2-0-pro", "https://ark.cn-beijing.volces.com/api/v3"),
        ("minimax", "minimax/MiniMax-M3", "https://api.minimax.io/v1"),
        ("minimax_cn_api", "minimax-cn-api/MiniMax-M3", "https://api.minimax.cn/v1"),
    ],
)
def test_response_series_use_declared_vendor_addresses(vendor, model, base):
    provider = make_provider(_provider_config(vendor, model))
    assert isinstance(provider, OpenAIResponsesProvider)
    assert provider.api_base == base


@pytest.mark.parametrize(
    "vendor,model",
    [
        ("moonshot", "moonshot/kimi-k2.5"),
        ("groq", "groq/qwen/qwen3-32b"),
        ("dashscope", "dashscope/qwen-plus"),
        ("nvidia_nim", "nvidia_nim/deepseek-ai/deepseek-v3.1"),
    ],
)
def test_an_inferred_native_protocol_steps_aside_where_the_provider_has_no_address_for_it(vendor, model):
    """The family name reads as responses, and these providers declare no
    responses address; the base tree served them over chat and the inference
    turned that into a refusal on 56 curated models of a key-only config. An
    inference is not a choice, so it steps aside; the bare inference (no
    provider named) still reads responses, which is what the tables show."""
    config = _provider_config(vendor, model)
    assert effective_protocol(None, model) == "responses"
    assert effective_protocol(config.providers.get(vendor), model, vendor) == "chat"
    provider = make_provider(config)
    assert isinstance(provider, LiteLLMProvider) and provider.api_protocol == "chat"


def test_a_chosen_native_protocol_without_an_address_is_still_refused():
    """The user's own selection is final: refusing is the right answer to an
    explicit responses on a provider with nowhere to send it."""
    from raven.providers.auth import MissingCredentialsError

    with pytest.raises(MissingCredentialsError, match="requires an explicit API base"):
        make_provider(_provider_config("moonshot", "moonshot/kimi-k2.5", override="responses"))


def test_a_gateway_declaring_some_protocols_does_not_serve_the_others_at_its_default_address():
    """volcengine names a responses address only. The gateway fallback handed
    that address to an anthropic request as well, so a glm model on volcengine
    posted /v1/messages to a responses endpoint, and the picker could not warn
    because the fallback always answered. A gateway that declares nothing per
    protocol (openrouter) still serves every protocol at its one address."""
    from raven.providers.protocol import native_api_base

    assert native_api_base("volcengine", "responses") == "https://ark.cn-beijing.volces.com/api/v3"
    assert native_api_base("volcengine", "anthropic") is None
    assert native_api_base("openrouter", "responses") == "https://openrouter.ai/api/v1"
    assert native_api_base("openrouter", "anthropic") == "https://openrouter.ai/api/v1"
    config = _provider_config("volcengine", "volcengine/glm-4-7-251222")
    provider = make_provider(config)
    assert isinstance(provider, LiteLLMProvider) and provider.api_protocol == "chat"
    # The picker's half of the same-answer claim: it resolves through the same
    # call, provider named, so its entry says chat too and carries no warning.
    # Dropping the provider name at the picker alone would read anthropic here.
    entry = _picker_entry("volcengine", config)
    assert entry["protocols"]["volcengine/glm-4-7-251222"] == "chat" and entry["warning"] == ""


def _picker_entry(vendor: str, config: Config) -> dict:
    """The model picker's row for ``vendor``, built off the configured section."""
    from raven.rpc.methods.model import _build_provider_entry

    return _build_provider_entry(
        vendor,
        current_provider=None,
        providers={vendor: {"name": vendor, "configured": True}},
        section=config.providers.get(vendor),
    )


def _pool_config(vendor: str, model: str, endpoints: list[dict]) -> Config:
    return Config.model_validate(
        {
            "agents": {"defaults": {"model": model, "provider": vendor}},
            "providers": {vendor: {"endpoints": endpoints}},
        }
    )


def test_a_mixed_endpoint_pool_stays_on_chat_until_every_member_has_an_address():
    """One addressed endpoint is not permission to build a native client for the
    whole rotor: the key-only member has nowhere to send responses, and the
    rotor failed eagerly while constructing it. The inference steps aside
    unless every endpoint can be served."""
    from raven.providers.endpoint_rotor import EndpointRotorProvider

    model = "moonshot/kimi-k2.5"
    mixed = _pool_config(
        "moonshot",
        model,
        [
            {"label": "bare", "apiKey": "k1"},
            {"label": "addressed", "apiKey": "k2", "apiBase": "https://kimi.example/v1"},
        ],
    )
    assert effective_protocol(mixed.providers.get("moonshot"), model, "moonshot") == "chat"
    assert _picker_entry("moonshot", mixed)["protocols"][model] == "chat"
    provider = make_provider(mixed)
    assert isinstance(provider, EndpointRotorProvider)

    addressed = _pool_config(
        "moonshot",
        model,
        [
            {"label": "a", "apiKey": "k1", "apiBase": "https://kimi-a.example/v1"},
            {"label": "b", "apiKey": "k2", "apiBase": "https://kimi-b.example/v1"},
        ],
    )
    # The picker and the factory read the same endpoint set, so what one shows
    # is what the other builds: responses here, from every member's address.
    assert effective_protocol(addressed.providers.get("moonshot"), model, "moonshot") == "responses"
    assert _picker_entry("moonshot", addressed)["protocols"][model] == "responses"
    assert isinstance(make_provider(addressed), EndpointRotorProvider)


def test_display_resolution_logs_nothing_and_construction_logs_once():
    """The model picker resolves every catalogue row through effective_protocol;
    an INFO line per fallback there was 86 records per all-provider row build.
    The runtime decision -- a client actually built over chat -- is logged once."""
    from loguru import logger

    records: list[str] = []
    sink = logger.add(lambda message: records.append(str(message)), level="INFO")
    try:
        for vendor, model in (("dashscope", "dashscope/qwen-plus"), ("moonshot", "moonshot/kimi-k2.5")):
            section = _provider_config(vendor, model).providers.get(vendor)
            assert effective_protocol(section, model, vendor) == "chat"
        assert records == []
        make_provider(_provider_config("moonshot", "moonshot/kimi-k2.5"))
        assert sum("using chat" in r for r in records) == 1
        # An operator's own chat choice is not a stepping-aside, and the provider
        # it names is not missing an address: nothing to report.
        make_provider(_provider_config("anthropic", "anthropic/claude-opus-5", override="chat"))
        assert sum("using chat" in r for r in records) == 1
    finally:
        logger.remove(sink)


def test_gemini_defaults_to_litellm_chat_without_an_endpoint():
    provider = make_provider(_provider_config("gemini", "gemini/gemini-2.5-flash"))
    assert isinstance(provider, LiteLLMProvider)
    assert provider.api_protocol == "chat"


@pytest.mark.parametrize("protocol", ["messages", "messages_stream", "responses", "chat"])
async def test_a_reported_reasoning_count_reaches_the_usage_record(monkeypatch, protocol):
    """Every protocol reports how much of the output was thinking, and every one
    of them dropped it. Without the count a turn whose reasoning text never
    arrived is indistinguishable from a turn that did not think, which is the
    reading a 309-iteration deck run had to be diagnosed from.

    The wire shapes here are captured responses: openrouter returns
    ``completion_tokens_details.reasoning_tokens`` on chat completions and
    ``output_tokens_details.thinking_tokens`` on the messages route.
    """
    from raven.agent.loop.turn_path import TurnPathMixin
    from raven.observability import semconv
    from raven.providers.streaming import stream_llm_call

    def handler(request):
        if protocol == "responses":
            return httpx.Response(
                200,
                content=_anthropic_sse(
                    {"type": "response.output_text.delta", "delta": "ok"},
                    {
                        "type": "response.completed",
                        "response": {
                            "status": "completed",
                            "usage": {
                                "input_tokens": 256,
                                "output_tokens": 417,
                                "output_tokens_details": {"reasoning_tokens": 235},
                            },
                        },
                    },
                ),
            )
        usage = {
            "input_tokens": 256,
            "output_tokens": 417,
            "output_tokens_details": {"thinking_tokens": 235},
        }
        if protocol == "messages":
            return httpx.Response(
                200,
                json={
                    "content": [{"type": "thinking", "thinking": "inspect first"}, {"type": "text", "text": "ok"}],
                    "stop_reason": "end_turn",
                    "usage": usage,
                },
            )
        return httpx.Response(
            200,
            content=_anthropic_sse(
                {"type": "message_start", "message": {"usage": usage}},
                {"type": "content_block_start", "index": 0, "content_block": {"type": "thinking", "thinking": ""}},
                {
                    "type": "content_block_delta",
                    "index": 0,
                    "delta": {"type": "thinking_delta", "thinking": "inspect first"},
                },
                {"type": "message_delta", "delta": {"stop_reason": "end_turn"}, "usage": usage},
                {"type": "message_stop"},
            ),
        )

    if protocol == "chat":
        from types import SimpleNamespace

        provider = LiteLLMProvider(api_key="test", api_base="https://openrouter.ai/api/v1", provider_name="custom")
        response = provider._parse_response(
            SimpleNamespace(
                choices=[
                    SimpleNamespace(
                        message=SimpleNamespace(content="ok", tool_calls=None, reasoning_content="inspect first"),
                        finish_reason="stop",
                    )
                ],
                usage=SimpleNamespace(
                    prompt_tokens=256,
                    completion_tokens=417,
                    total_tokens=673,
                    completion_tokens_details=SimpleNamespace(reasoning_tokens=235),
                ),
            )
        )
    else:
        real_client = httpx.AsyncClient
        monkeypatch.setattr(
            httpx, "AsyncClient", lambda **kw: real_client(transport=httpx.MockTransport(handler), **kw)
        )
        provider_class = OpenAIResponsesProvider if protocol == "responses" else AnthropicMessagesProvider
        provider = provider_class(
            api_key="test", api_base="https://openrouter.ai/api/v1", provider_name="custom", default_model="test"
        )
        messages = [{"role": "user", "content": "hi"}]
        if protocol == "messages_stream":
            response = await stream_llm_call(provider, messages=messages, tools=None, model="test")
        else:
            response = await provider.chat(messages=messages, model="test")

    assert response.usage["reasoning_tokens"] == 235
    assert semconv.llm_output_payload(response)["usage"]["reasoning_tokens"] == 235
    assert semconv.llm_attrs(response, "custom", "test")["llm.usage.reasoning_tokens"] == 235
    assert TurnPathMixin._build_usage_snapshot(response, "test", "sess").reasoning_tokens == 235
