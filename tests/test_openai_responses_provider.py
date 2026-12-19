"""The Responses adapter streams its SSE body instead of replaying one reply.

DeepSeek's Responses route goes through ``OpenAIResponsesProvider``, which had
no ``chat_stream``: the base fallback consumed the whole SSE body and handed the
turn one terminal delta, so a chat answer appeared all at once when the call
ended. These pin the real streaming path -- one ``ChatDelta`` per
``response.output_text.delta`` -- without a live endpoint.
"""

from __future__ import annotations

import json
from functools import partial
from typing import Any

import httpx
import pytest

from raven.providers import openai_responses_provider as mod
from raven.providers.base import GenerationSettings
from raven.providers.replay import responses_destination_identity


@pytest.mark.parametrize(("region", "host"), [("minimax", "api.minimax.io"), ("minimax_cn_api", "api.minimax.cn")])
@pytest.mark.parametrize("effort", [None, "minimal", "low", "medium", "high", "xhigh", "max"])
@pytest.mark.asyncio
async def test_minimax_m4_region_and_effort_on_the_wire(monkeypatch, region, host, effort):
    from raven.config.schema import Config
    from raven.providers.factory import make_provider

    model = f"{region.replace('_', '-')}/MiniMax-M4"
    config = Config.model_validate(
        {"providers": {region: {"apiKey": "test"}}, "agents": {"defaults": {"model": model}}}
    )
    provider = make_provider(config)
    requests = []

    def respond(request):
        requests.append(request)
        return httpx.Response(200, text='data: {"type":"response.completed","response":{"status":"completed"}}\n\n')

    monkeypatch.setattr(mod.httpx, "AsyncClient", partial(httpx.AsyncClient, transport=httpx.MockTransport(respond)))
    image = "https://example.test/image.png"
    messages = [
        {"role": "user", "content": [{"type": "image_url", "image_url": {"url": image}}]},
        {"role": "assistant", "tool_calls": [{"id": "call_1", "function": {"name": "lookup", "arguments": "{}"}}]},
        {"role": "tool", "tool_call_id": "call_1", "content": "found"},
    ]
    tools = [{"type": "function", "function": {"name": "lookup", "parameters": {"type": "object"}}}]
    deltas = [d async for d in provider.chat_stream(messages, tools=tools, reasoning_effort=effort)]

    assert deltas[-1].finish_reason == "stop"
    (request,) = requests
    assert str(request.url) == f"https://{host}/v1/responses"
    body = json.loads(request.content)
    assert body["model"] == "MiniMax-M4"
    if effort is None:
        assert "reasoning" not in body
    else:
        assert body["reasoning"] == {"effort": effort}
    assert body["input"][0]["content"][0] == {"type": "input_image", "image_url": image, "detail": "auto"}
    call, result = body["input"][1:]
    assert call["type"] == "function_call" and call["name"] == "lookup"
    assert result == {"type": "function_call_output", "call_id": call["call_id"], "output": "found"}
    assert body["tools"][0]["name"] == "lookup"
    assert body["tool_choice"] == "auto"


class _SSEResponse:
    """An httpx response stand-in that answers with a fixed SSE body."""

    status_code = 200

    def __init__(self, events: list[dict[str, Any]]) -> None:
        self._events = events

    async def aiter_lines(self):
        for event in self._events:
            yield f"data: {json.dumps(event)}"
            yield ""

    async def aread(self) -> bytes:
        return b""


class _StreamContext:
    def __init__(self, response: _SSEResponse) -> None:
        self._response = response

    async def __aenter__(self) -> _SSEResponse:
        return self._response

    async def __aexit__(self, *exc: object) -> bool:
        return False


def _client_for(events: list[dict[str, Any]]):
    class _Client:
        def __init__(self, *args: object, **kwargs: object) -> None:
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *exc: object) -> bool:
            return False

        def stream(self, *args: object, **kwargs: object) -> _StreamContext:
            return _StreamContext(_SSEResponse(events))

    return _Client


@pytest.mark.asyncio
async def test_output_text_deltas_are_yielded_as_they_arrive(monkeypatch):
    events = [
        {"type": "response.created"},
        {"type": "response.output_text.delta", "delta": "Hello"},
        {"type": "response.output_text.delta", "delta": ", "},
        {"type": "response.output_text.delta", "delta": "world"},
        {
            "type": "response.completed",
            "response": {
                "status": "completed",
                "usage": {"input_tokens": 3, "output_tokens": 4, "total_tokens": 7},
            },
        },
    ]
    monkeypatch.setattr(mod.httpx, "AsyncClient", _client_for(events))
    provider = mod.OpenAIResponsesProvider(api_key="k", default_model="deepseek/deepseek-flash")

    deltas = [d async for d in provider.chat_stream(messages=[{"role": "user", "content": "hi"}])]

    assert [d.content for d in deltas if d.content] == ["Hello", ", ", "world"]
    assert deltas[-1].finish_reason == "stop"
    assert deltas[-1].usage["total_tokens"] == 7


@pytest.mark.asyncio
async def test_tool_calls_ride_the_terminal_delta(monkeypatch):
    events = [
        {
            "type": "response.output_item.added",
            "item": {
                "type": "function_call",
                "call_id": "call_1",
                "id": "fc_1",
                "name": "search",
                "arguments": "",
            },
        },
        {"type": "response.function_call_arguments.delta", "call_id": "call_1", "delta": '{"q"'},
        {"type": "response.function_call_arguments.delta", "call_id": "call_1", "delta": ': "x"}'},
        {
            "type": "response.output_item.done",
            "item": {
                "type": "function_call",
                "call_id": "call_1",
                "id": "fc_1",
                "name": "search",
                "arguments": '{"q": "x"}',
            },
        },
        {"type": "response.completed", "response": {"status": "completed"}},
    ]
    monkeypatch.setattr(mod.httpx, "AsyncClient", _client_for(events))
    provider = mod.OpenAIResponsesProvider(api_key="k", default_model="deepseek/deepseek-flash")

    deltas = [d async for d in provider.chat_stream(messages=[{"role": "user", "content": "hi"}])]

    assert [d.content for d in deltas if d.content] == []
    call = deltas[-1].tool_call_delta["tool_calls"][0]
    assert call["index"] == 0
    assert call["function"]["name"] == "search"
    assert json.loads(call["function"]["arguments"]) == {"q": "x"}
    assert deltas[-1].finish_reason == "stop"


@pytest.mark.asyncio
async def test_a_refusal_streams_as_the_reply_it_is(monkeypatch):
    events = [
        {"type": "response.refusal.delta", "delta": "I can't help"},
        {"type": "response.refusal.delta", "delta": " with that."},
        {"type": "response.completed", "response": {"status": "completed"}},
    ]
    monkeypatch.setattr(mod.httpx, "AsyncClient", _client_for(events))
    provider = mod.OpenAIResponsesProvider(api_key="k", default_model="deepseek/deepseek-flash")

    deltas = [d async for d in provider.chat_stream(messages=[{"role": "user", "content": "hi"}])]

    shown = [d for d in deltas if d.content]
    assert "".join(d.content for d in shown) == "I can't help with that."
    assert all(d.finish_reason == "refusal" for d in shown)
    assert deltas[-1].finish_reason == "refusal"


@pytest.mark.asyncio
async def test_an_error_event_ends_the_stream_as_an_error_delta(monkeypatch):
    events = [
        {"type": "response.output_text.delta", "delta": "half"},
        {"type": "error", "code": "server_is_overloaded", "message": "try later"},
    ]
    monkeypatch.setattr(mod.httpx, "AsyncClient", _client_for(events))
    provider = mod.OpenAIResponsesProvider(api_key="k", default_model="deepseek/deepseek-flash")

    deltas = [d async for d in provider.chat_stream(messages=[{"role": "user", "content": "hi"}])]

    assert deltas[0].content == "half"
    assert "server_is_overloaded" in (deltas[-1].content or "")
    assert deltas[-1].finish_reason == "error"
    assert deltas[-1].error_classification is not None


@pytest.mark.asyncio
async def test_a_stream_without_a_terminal_event_reads_unknown(monkeypatch):
    events = [{"type": "response.output_text.delta", "delta": "cut"}]
    monkeypatch.setattr(mod.httpx, "AsyncClient", _client_for(events))
    provider = mod.OpenAIResponsesProvider(api_key="k", default_model="deepseek/deepseek-flash")

    deltas = [d async for d in provider.chat_stream(messages=[{"role": "user", "content": "hi"}])]

    assert deltas[0].content == "cut"
    assert deltas[-1].finish_reason == "unknown"


@pytest.mark.asyncio
async def test_the_stream_watchdog_uses_the_idle_and_first_byte_budgets(monkeypatch):
    seen: list[tuple[float, float]] = []

    async def fake_iter(response, timeout, first_byte=0.0):
        seen.append((timeout, first_byte))
        for event in ():
            yield event

    monkeypatch.setattr(mod.httpx, "AsyncClient", _client_for([]))
    monkeypatch.setattr(mod, "_iter_sse", fake_iter)
    provider = mod.OpenAIResponsesProvider(api_key="k", default_model="deepseek/deepseek-flash")
    provider.generation = GenerationSettings(timeout=600, stream_idle_timeout=7, first_byte_timeout=3)

    deltas = [d async for d in provider.chat_stream(messages=[{"role": "user", "content": "hi"}])]

    assert seen == [(7, 3)], "the stream must read the idle budget and the first-byte budget it was given"
    assert deltas[-1].finish_reason == "unknown"


def test_responses_tools_default_strict_false_and_preserve_explicit_strict():
    provider = mod.OpenAIResponsesProvider(api_key="k", default_model="openai/gpt-4.1")
    tools = [
        {
            "type": "function",
            "function": {
                "name": "search",
                "description": "Search docs",
                "parameters": {
                    "type": "object",
                    "properties": {
                        "query": {"type": "string"},
                        "limit": {"type": "integer"},
                    },
                    "required": ["query"],
                },
            },
        },
        {
            "type": "function",
            "function": {
                "name": "strict_lookup",
                "description": "Strict lookup",
                "strict": True,
                "parameters": {
                    "type": "object",
                    "properties": {"id": {"type": "string"}},
                    "required": ["id"],
                    "additionalProperties": False,
                },
            },
        },
        {
            "type": "function",
            "function": {
                "name": "explicit_non_strict",
                "description": "Explicit false",
                "strict": False,
                "parameters": {"type": "object", "properties": {}},
            },
        },
    ]

    _, body, _ = provider._build_request(
        messages=[{"role": "user", "content": "hi"}],
        tools=tools,
        stored_model="openai/gpt-4.1",
        max_tokens=None,
        temperature=0.7,
        reasoning_effort=None,
        tool_choice=None,
    )

    assert body["tools"][0]["strict"] is False
    assert body["tools"][1]["strict"] is True
    assert body["tools"][2]["strict"] is False


def _reasoning_item() -> dict[str, Any]:
    return {
        "type": "reasoning",
        "id": "rs_1",
        "status": "completed",
        "content": [{"type": "reasoning_text", "text": "Thinking"}],
        "summary": [],
        "encrypted_content": "enc-1",
    }


@pytest.mark.asyncio
async def test_reasoning_deltas_stream_and_the_item_rides_the_terminal_delta(monkeypatch):
    item = _reasoning_item()
    events = [
        {"type": "response.output_item.added", "item": {**item, "status": "in_progress", "content": []}},
        {"type": "response.reasoning_text.delta", "delta": "Think"},
        {"type": "response.reasoning_text.delta", "delta": "ing"},
        {"type": "response.output_item.done", "item": item},
        {"type": "response.output_text.delta", "delta": "42"},
        {"type": "response.completed", "response": {"status": "completed"}},
    ]
    monkeypatch.setattr(mod.httpx, "AsyncClient", _client_for(events))
    provider = mod.OpenAIResponsesProvider(
        api_key="k", default_model="deepseek/deepseek-flash", provider_name="deepseek"
    )

    deltas = [d async for d in provider.chat_stream(messages=[{"role": "user", "content": "hi"}])]

    assert [d.reasoning_content for d in deltas if d.reasoning_content] == ["Think", "ing"]
    assert [d.content for d in deltas if d.content] == ["42"]
    origin = responses_destination_identity(provider, "deepseek/deepseek-flash")
    assert deltas[-1].thinking_blocks == [{**item, "_raven_provider": origin}]


@pytest.mark.asyncio
async def test_reasoning_summary_is_emitted_when_the_route_sends_no_raw_reasoning(monkeypatch):
    events = [
        {"type": "response.reasoning_summary_text.delta", "delta": "Summ"},
        {"type": "response.reasoning_summary_text.delta", "delta": "ary"},
        {"type": "response.completed", "response": {"status": "completed"}},
    ]
    monkeypatch.setattr(mod.httpx, "AsyncClient", _client_for(events))
    provider = mod.OpenAIResponsesProvider(api_key="k", default_model="openai/gpt-5.1")

    deltas = [d async for d in provider.chat_stream(messages=[{"role": "user", "content": "hi"}])]

    assert [d.reasoning_content for d in deltas if d.reasoning_content] == ["Summary"]


@pytest.mark.asyncio
async def test_reasoning_summary_before_raw_is_never_concatenated(monkeypatch):
    events = [
        {"type": "response.reasoning_summary_text.delta", "delta": "summ"},
        {"type": "response.reasoning_text.delta", "delta": "raw"},
        {"type": "response.completed", "response": {"status": "completed"}},
    ]
    monkeypatch.setattr(mod.httpx, "AsyncClient", _client_for(events))
    provider = mod.OpenAIResponsesProvider(
        api_key="k", default_model="deepseek/deepseek-flash", provider_name="deepseek"
    )

    response = await provider.chat(messages=[{"role": "user", "content": "hi"}])
    deltas = [d async for d in provider.chat_stream(messages=[{"role": "user", "content": "hi"}])]

    assert response.reasoning_content == "raw"
    assert "".join(d.reasoning_content for d in deltas if d.reasoning_content) == "raw"


@pytest.mark.asyncio
async def test_reasoning_raw_before_summary_is_never_concatenated(monkeypatch):
    events = [
        {"type": "response.reasoning_text.delta", "delta": "raw"},
        {"type": "response.reasoning_summary_text.delta", "delta": "summ"},
        {"type": "response.completed", "response": {"status": "completed"}},
    ]
    monkeypatch.setattr(mod.httpx, "AsyncClient", _client_for(events))
    provider = mod.OpenAIResponsesProvider(
        api_key="k", default_model="deepseek/deepseek-flash", provider_name="deepseek"
    )

    response = await provider.chat(messages=[{"role": "user", "content": "hi"}])
    deltas = [d async for d in provider.chat_stream(messages=[{"role": "user", "content": "hi"}])]

    assert response.reasoning_content == "raw"
    assert "".join(d.reasoning_content for d in deltas if d.reasoning_content) == "raw"


@pytest.mark.asyncio
async def test_reasoning_summary_before_raw_item_is_never_concatenated(monkeypatch):
    item = {
        "type": "reasoning",
        "id": "rs_1",
        "status": "completed",
        "content": [{"type": "reasoning_text", "text": "raw"}],
        "summary": [],
        "encrypted_content": "enc-1",
    }
    events = [
        {"type": "response.reasoning_summary_text.delta", "delta": "summ"},
        {"type": "response.output_item.done", "output_index": 0, "item": item},
        {"type": "response.completed", "response": {"status": "completed"}},
    ]
    monkeypatch.setattr(mod.httpx, "AsyncClient", _client_for(events))
    provider = mod.OpenAIResponsesProvider(
        api_key="k", default_model="deepseek/deepseek-flash", provider_name="deepseek"
    )

    response = await provider.chat(messages=[{"role": "user", "content": "hi"}])
    deltas = [d async for d in provider.chat_stream(messages=[{"role": "user", "content": "hi"}])]

    assert response.reasoning_content == "raw"
    assert [d.reasoning_content for d in deltas if d.reasoning_content] == ["raw"]
    origin = responses_destination_identity(provider, "deepseek/deepseek-flash")
    assert response.thinking_blocks == [{**item, "_raven_provider": origin}]
    assert deltas[-1].thinking_blocks == [{**item, "_raven_provider": origin}]


@pytest.mark.asyncio
async def test_reasoning_items_without_ids_are_all_kept(monkeypatch):
    first = {
        "type": "reasoning",
        "status": "completed",
        "content": [{"type": "reasoning_text", "text": "one"}],
        "summary": [],
        "encrypted_content": "enc-1",
    }
    second = {
        "type": "reasoning",
        "status": "completed",
        "content": [{"type": "reasoning_text", "text": "two"}],
        "summary": [],
        "encrypted_content": "enc-2",
    }
    events = [
        {"type": "response.output_item.added", "output_index": 0, "item": {**first, "status": "in_progress"}},
        {"type": "response.output_item.added", "output_index": 1, "item": {**second, "status": "in_progress"}},
        {"type": "response.output_item.done", "output_index": 0, "item": first},
        {"type": "response.output_item.done", "output_index": 1, "item": second},
        {"type": "response.completed", "response": {"status": "completed"}},
    ]
    monkeypatch.setattr(mod.httpx, "AsyncClient", _client_for(events))
    provider = mod.OpenAIResponsesProvider(
        api_key="k", default_model="deepseek/deepseek-flash", provider_name="deepseek"
    )

    response = await provider.chat(messages=[{"role": "user", "content": "hi"}])
    deltas = [d async for d in provider.chat_stream(messages=[{"role": "user", "content": "hi"}])]

    origin = responses_destination_identity(provider, "deepseek/deepseek-flash")
    expected = [{**first, "_raven_provider": origin}, {**second, "_raven_provider": origin}]
    assert response.thinking_blocks == expected
    assert response.reasoning_content == "onetwo"
    assert deltas[-1].thinking_blocks == expected


@pytest.mark.asyncio
async def test_finished_reasoning_items_without_ids_or_output_indices_are_all_kept(monkeypatch):
    first = {
        "type": "reasoning",
        "status": "completed",
        "content": [{"type": "reasoning_text", "text": "one"}],
        "summary": [],
        "encrypted_content": "enc-1",
    }
    second = {
        "type": "reasoning",
        "status": "completed",
        "content": [{"type": "reasoning_text", "text": "two"}],
        "summary": [],
        "encrypted_content": "enc-2",
    }
    events = [
        {"type": "response.output_item.done", "item": first},
        {"type": "response.output_item.done", "item": second},
        {"type": "response.completed", "response": {"status": "completed"}},
    ]
    monkeypatch.setattr(mod.httpx, "AsyncClient", _client_for(events))
    provider = mod.OpenAIResponsesProvider(
        api_key="k", default_model="deepseek/deepseek-flash", provider_name="deepseek"
    )

    response = await provider.chat(messages=[{"role": "user", "content": "hi"}])

    origin = responses_destination_identity(provider, "deepseek/deepseek-flash")
    assert response.thinking_blocks == [
        {**first, "_raven_provider": origin},
        {**second, "_raven_provider": origin},
    ]


def test_build_request_replays_the_rows_own_reasoning_items():
    model = "deepseek/deepseek-flash"
    provider = mod.OpenAIResponsesProvider(api_key="k", default_model=model, provider_name="deepseek")
    item = {**_reasoning_item(), "_raven_provider": responses_destination_identity(provider, model)}

    _, body, _ = provider._build_request(
        messages=[
            {"role": "user", "content": "hi"},
            {"role": "assistant", "content": "42", "thinking_blocks": [item]},
        ],
        tools=None,
        stored_model=model,
        max_tokens=None,
        temperature=0.7,
        reasoning_effort=None,
        tool_choice=None,
    )

    assert [entry.get("type") for entry in body["input"]] == [None, "reasoning", "message"]
    assert body["input"][1] == {k: v for k, v in item.items() if k != "_raven_provider"}


def test_build_request_drops_reasoning_items_from_another_endpoint():
    from raven.agent.window.parts import REASONING, measure_parts

    model = "deepseek/deepseek-flash"
    old = mod.OpenAIResponsesProvider(
        api_key="k", api_base="https://old.example/v1", default_model=model, provider_name="deepseek"
    )
    new = mod.OpenAIResponsesProvider(
        api_key="k", api_base="https://new.example/v1", default_model=model, provider_name="deepseek"
    )
    item = {**_reasoning_item(), "_raven_provider": responses_destination_identity(old, model)}
    messages = [
        {"role": "user", "content": "hi"},
        {"role": "assistant", "content": "42", "thinking_blocks": [item]},
    ]

    def body_for(provider):
        _, body, _ = provider._build_request(
            messages=messages,
            tools=None,
            stored_model=model,
            max_tokens=None,
            temperature=0.7,
            reasoning_effort=None,
            tool_choice=None,
        )
        return body

    assert [entry.get("type") for entry in body_for(old)["input"]] == [None, "reasoning", "message"]
    assert [entry.get("type") for entry in body_for(new)["input"]] == [None, "message"]
    assert measure_parts(messages, provider=old, model=model)[REASONING] > 0
    assert measure_parts(messages, provider=new, model=model)[REASONING] == 0


@pytest.mark.asyncio
async def test_chat_returns_the_reasoning_text_and_the_items(monkeypatch):
    item = _reasoning_item()
    events = [
        {"type": "response.output_item.done", "item": item},
        {"type": "response.output_text.delta", "delta": "42"},
        {"type": "response.completed", "response": {"status": "completed"}},
    ]
    monkeypatch.setattr(mod.httpx, "AsyncClient", _client_for(events))
    provider = mod.OpenAIResponsesProvider(
        api_key="k", default_model="deepseek/deepseek-flash", provider_name="deepseek"
    )

    response = await provider.chat(messages=[{"role": "user", "content": "hi"}])

    assert response.content == "42"
    assert response.reasoning_content == "Thinking"
    origin = responses_destination_identity(provider, "deepseek/deepseek-flash")
    assert response.thinking_blocks == [{**item, "_raven_provider": origin}]


@pytest.mark.asyncio
async def test_unkeyed_reasoning_item_opening_pairs_with_its_finished_form(monkeypatch):
    first = {
        "type": "reasoning",
        "status": "completed",
        "content": [{"type": "reasoning_text", "text": "one"}],
        "summary": [],
        "encrypted_content": "enc-1",
    }
    opened = {**first, "status": "in_progress", "content": []}
    events = [
        {"type": "response.output_item.added", "item": opened},
        {"type": "response.output_item.done", "item": first},
        {"type": "response.completed", "response": {"status": "completed"}},
    ]
    monkeypatch.setattr(mod.httpx, "AsyncClient", _client_for(events))
    provider = mod.OpenAIResponsesProvider(
        api_key="k", default_model="deepseek/deepseek-flash", provider_name="deepseek"
    )

    response = await provider.chat(messages=[{"role": "user", "content": "hi"}])

    origin = responses_destination_identity(provider, "deepseek/deepseek-flash")
    assert response.thinking_blocks == [{**first, "_raven_provider": origin}]
    assert response.reasoning_content == "one"


@pytest.mark.asyncio
async def test_interleaved_unkeyed_reasoning_items_pair_with_their_finished_forms(monkeypatch):
    first = {
        "type": "reasoning",
        "status": "completed",
        "content": [{"type": "reasoning_text", "text": "one"}],
        "summary": [],
        "encrypted_content": "enc-1",
    }
    second = {
        "type": "reasoning",
        "status": "completed",
        "content": [{"type": "reasoning_text", "text": "two"}],
        "summary": [],
        "encrypted_content": "enc-2",
    }
    events = [
        {"type": "response.output_item.added", "item": {**first, "status": "in_progress", "content": []}},
        {"type": "response.output_item.added", "item": {**second, "status": "in_progress", "content": []}},
        {"type": "response.output_item.done", "item": first},
        {"type": "response.output_item.done", "item": second},
        {"type": "response.completed", "response": {"status": "completed"}},
    ]
    monkeypatch.setattr(mod.httpx, "AsyncClient", _client_for(events))
    provider = mod.OpenAIResponsesProvider(
        api_key="k", default_model="deepseek/deepseek-flash", provider_name="deepseek"
    )

    response = await provider.chat(messages=[{"role": "user", "content": "hi"}])

    origin = responses_destination_identity(provider, "deepseek/deepseek-flash")
    assert response.thinking_blocks == [
        {**first, "_raven_provider": origin},
        {**second, "_raven_provider": origin},
    ]
    assert response.reasoning_content == "onetwo"


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("item", "expected"),
    [
        (
            {
                "type": "reasoning",
                "id": "rs_raw",
                "status": "completed",
                "content": [{"type": "reasoning_text", "text": "raw"}],
                "summary": [{"type": "summary_text", "text": "summary"}],
                "encrypted_content": "enc-raw",
            },
            "raw",
        ),
        (
            {
                "type": "reasoning",
                "id": "rs_summary",
                "status": "completed",
                "content": [],
                "summary": [{"type": "summary_text", "text": "summary"}],
                "encrypted_content": "enc-summary",
            },
            "summary",
        ),
    ],
    ids=["raw-item", "summary-item"],
)
async def test_finished_reasoning_items_supply_text_when_no_deltas_arrive(monkeypatch, item, expected):
    events = [
        {"type": "response.output_item.done", "item": item},
        {"type": "response.completed", "response": {"status": "completed"}},
    ]
    monkeypatch.setattr(mod.httpx, "AsyncClient", _client_for(events))
    provider = mod.OpenAIResponsesProvider(
        api_key="k", default_model="deepseek/deepseek-flash", provider_name="deepseek"
    )

    response = await provider.chat(messages=[{"role": "user", "content": "hi"}])

    assert response.reasoning_content == expected


def _responses_headers(provider):
    _, _, headers = provider._build_request(
        messages=[{"role": "user", "content": "hi"}],
        tools=None,
        stored_model=provider.default_model,
        max_tokens=None,
        temperature=0.7,
        reasoning_effort=None,
        tool_choice=None,
    )
    return headers


@pytest.mark.asyncio
@pytest.mark.parametrize("stream", [False, True], ids=["chat", "stream"])
async def test_perplexity_responses_destination_carries_attribution_header(monkeypatch, stream):
    requests = []

    def respond(request):
        requests.append(request)
        return httpx.Response(200, text='data: {"type":"response.completed","response":{"status":"completed"}}\n\n')

    monkeypatch.setattr(mod.httpx, "AsyncClient", partial(httpx.AsyncClient, transport=httpx.MockTransport(respond)))
    provider = mod.OpenAIResponsesProvider(
        api_key="k",
        api_base="https://api.perplexity.ai/v1",
        default_model="sonar-pro",
        provider_name="perplexity",
        extra_headers={"X-Test": "keep"},
    )
    if stream:
        async for _ in provider.chat_stream([{"role": "user", "content": "hi"}]):
            pass
    else:
        await provider.chat([{"role": "user", "content": "hi"}])

    assert len(requests) == 1
    request = requests[0]
    assert str(request.url) == "https://api.perplexity.ai/v1/responses"
    assert request.headers.get_list("x-pplx-integration") == ["raven"]
    assert request.headers["x-test"] == "keep"


def test_responses_perplexity_attribution_preserves_caller_header_spelling():
    provider = mod.OpenAIResponsesProvider(
        api_key="k",
        api_base="https://api.perplexity.ai/v1",
        default_model="sonar-pro",
        provider_name="perplexity",
        extra_headers={"x-pplx-integration": "custom-client"},
    )

    headers = _responses_headers(provider)

    assert [name for name in headers if name.lower() == "x-pplx-integration"] == ["x-pplx-integration"]
    assert headers["x-pplx-integration"] == "custom-client"


def test_responses_perplexity_attribution_skips_proxy_and_named_gateway():
    proxy = mod.OpenAIResponsesProvider(
        api_key="k",
        api_base="https://proxy.example/v1",
        default_model="sonar-pro",
        provider_name="perplexity",
    )
    gateway = mod.OpenAIResponsesProvider(
        api_key="k",
        api_base="https://api.perplexity.ai/v1",
        default_model="gpt-5",
        provider_name="openrouter",
    )

    assert not any(name.lower() == "x-pplx-integration" for name in _responses_headers(proxy))
    assert not any(name.lower() == "x-pplx-integration" for name in _responses_headers(gateway))


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "model",
    [
        "o1",
        "openai/o1-mini",
        "o3",
        "openai/o3-mini",
        "o4-mini",
        "gpt-5",
        "GPT-5",
        "openai/gpt-5-mini",
        "openai/gpt-5.1",
    ],
)
async def test_reasoning_and_gpt5_models_omit_temperature_on_the_wire(monkeypatch, model):
    requests: list[httpx.Request] = []

    def respond(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        return httpx.Response(200, text='data: {"type":"response.completed","response":{"status":"completed"}}\n\n')

    monkeypatch.setattr(mod.httpx, "AsyncClient", partial(httpx.AsyncClient, transport=httpx.MockTransport(respond)))
    provider = mod.OpenAIResponsesProvider(api_key="k", default_model=model)

    deltas = [
        d
        async for d in provider.chat_stream(
            messages=[{"role": "user", "content": "hi"}],
            max_tokens=256,
            temperature=0.7,
        )
    ]

    assert deltas[-1].finish_reason == "stop"
    (request,) = requests
    body = json.loads(request.content)
    assert "temperature" not in body
    assert body["max_output_tokens"] == 256


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "model",
    [
        "gpt-4o",
        "openai/gpt-4.1",
        "deepseek/deepseek-flash",
        "o1x",
        "gpt-50",
        "foo1",
    ],
)
async def test_standard_models_keep_temperature_on_the_wire(monkeypatch, model):
    requests: list[httpx.Request] = []

    def respond(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        return httpx.Response(200, text='data: {"type":"response.completed","response":{"status":"completed"}}\n\n')

    monkeypatch.setattr(mod.httpx, "AsyncClient", partial(httpx.AsyncClient, transport=httpx.MockTransport(respond)))
    provider = mod.OpenAIResponsesProvider(api_key="k", default_model=model)

    deltas = [
        d
        async for d in provider.chat_stream(
            messages=[{"role": "user", "content": "hi"}],
            max_tokens=256,
            temperature=0.7,
        )
    ]

    assert deltas[-1].finish_reason == "stop"
    (request,) = requests
    body = json.loads(request.content)
    assert body["temperature"] == 0.7
    assert body["max_output_tokens"] == 256


@pytest.mark.asyncio
async def test_gpt56_profile_still_omits_both_temperature_and_max_output_tokens(monkeypatch):
    requests: list[httpx.Request] = []

    def respond(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        return httpx.Response(200, text='data: {"type":"response.completed","response":{"status":"completed"}}\n\n')

    monkeypatch.setattr(mod.httpx, "AsyncClient", partial(httpx.AsyncClient, transport=httpx.MockTransport(respond)))
    provider = mod.OpenAIResponsesProvider(api_key="k", default_model="openai/gpt-5.6")

    deltas = [
        d
        async for d in provider.chat_stream(
            messages=[{"role": "user", "content": "hi"}],
            max_tokens=256,
            temperature=0.7,
        )
    ]

    assert deltas[-1].finish_reason == "stop"
    (request,) = requests
    body = json.loads(request.content)
    assert "temperature" not in body
    assert "max_output_tokens" not in body
