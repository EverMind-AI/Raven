"""Regression tests for duplicate results in persisted tool history."""

import asyncio
import json
from copy import deepcopy

import httpx
import pytest

from raven.providers.anthropic_messages_provider import convert_messages
from raven.providers.tool_calls import convert_context_for_model
from raven.utils.messages import INTERRUPTED_TOOL_RESULT


def assistant(*ids):
    return {
        "role": "assistant",
        "content": None,
        "tool_calls": [
            {"id": call_id, "type": "function", "function": {"name": "read", "arguments": "{}"}} for call_id in ids
        ],
    }


def tool(call_id, content):
    return {"role": "tool", "tool_call_id": call_id, "content": content}


def test_anthropic_pairs_parallel_calls_and_repeated_ids_across_turns():
    call_id = "toolu_first"
    history = [
        {"role": "user", "content": "Read two files."},
        assistant(call_id, "toolu_second"),
        tool(call_id, "first file"),
        tool(call_id, "duplicated result"),
        tool("toolu_second", "second file"),
        assistant(call_id),
        tool(call_id, "third file"),
        tool(call_id, "duplicated result on resume"),
    ]
    original = deepcopy(history)
    _, messages = convert_messages(history)
    calls = [b["id"] for msg in messages for b in msg["content"] if b["type"] == "tool_use"]
    results = [b for msg in messages for b in msg["content"] if b["type"] == "tool_result"]
    assert len(set(calls)) == 3
    assert [b["tool_use_id"] for b in results] == calls
    assert [b["content"][0]["text"] for b in results] == ["first file", "second file", "third file"]
    assert history == original


def test_two_calls_with_same_stored_id_consume_two_results():
    history = [
        assistant("parallel", "parallel"),
        tool("parallel", "first call"),
        tool("parallel", "second call"),
        tool("parallel", "surplus result"),
    ]
    request = convert_context_for_model(history)
    first, second = (call["id"] for call in request[0]["tool_calls"])
    assert first != second
    assert request[1:] == [tool(first, "first call"), tool(second, "second call")]


def test_responses_aliases_keep_distinct_item_ids():
    history = [
        assistant("call_1|fc_one", "call_1|fc_two"),
        tool("call_1|fc_one", "first"),
        tool("call_1|fc_one", "duplicate exact ID"),
        tool("call_1", "second"),
        tool("call_1", "duplicate bare ID"),
        tool("standalone", "unique fragment result"),
        tool("standalone", "duplicate fragment result"),
    ]
    request = convert_context_for_model(history, split_responses_ids=True)
    first, second = (call["id"].partition("|")[0] for call in request[0]["tool_calls"])
    assert first != second
    assert request[0]["tool_calls"][0]["id"] == first + "|fc_one"
    assert request[0]["tool_calls"][1]["id"] == second + "|fc_two"
    assert request[1:] == [tool(first, "first"), tool(second, "second"), tool("standalone", "unique fragment result")]


def test_mixed_stored_ids_resolve_a_bare_alias_after_the_bare_call_is_consumed():
    history = [
        assistant("call_1", "call_1|fc_two"),
        tool("call_1", "first"),
        tool("call_1", "second"),
        tool("call_1", "duplicate"),
    ]
    request = convert_context_for_model(history, split_responses_ids=True)
    first, second = (call["id"].partition("|")[0] for call in request[0]["tool_calls"])
    assert first != second
    assert request[0]["tool_calls"][0]["id"] == first
    assert request[0]["tool_calls"][1]["id"] == second + "|fc_two"
    assert request[1:] == [tool(first, "first"), tool(second, "second")]


def test_bare_results_claim_ambiguous_pending_calls_in_order():
    history = [
        assistant("call_1|fc_one", "call_1|fc_two"),
        tool("call_1", "first"),
        tool("call_1", "second"),
        tool("call_1", "duplicate"),
    ]
    request = convert_context_for_model(history, split_responses_ids=True)
    first, second = (call["id"].partition("|")[0] for call in request[0]["tool_calls"])
    assert first != second
    assert request[0]["tool_calls"][0]["id"] == first + "|fc_one"
    assert request[0]["tool_calls"][1]["id"] == second + "|fc_two"
    assert request[1:] == [tool(first, "first"), tool(second, "second")]


@pytest.mark.parametrize("bare_first", [False, True])
def test_a_replayed_placeholder_and_real_result_can_use_different_forms_of_the_same_id(bare_first):
    bare, full = "call_1", "call_1|fc_one"
    history = [
        assistant(bare),
        tool(bare, "earlier call"),
        assistant(full),
        tool(bare if bare_first else full, [{"type": "text", "text": INTERRUPTED_TOOL_RESULT}]),
        tool(full if bare_first else bare, "real result"),
    ]
    request = convert_context_for_model(history, split_responses_ids=True)
    second = request[2]["tool_calls"][0]["id"].partition("|")[0]
    assert second != bare
    assert request[1] == tool(bare, "earlier call")
    assert request[3:] == [tool(second, "real result")]


def test_a_live_rewrite_leaves_the_tool_open_until_its_result_is_filed(tmp_path):
    from raven.session.manager import SessionManager, read_session_file

    manager = SessionManager(tmp_path)
    session = manager.get_or_create("tui:fixture")
    session.record({"role": "user", "content": "Read the file."})
    manager.save(session)
    session.record(assistant("in-progress", "parallel"))
    session.record(tool("parallel", "parallel result"))
    # The same save can rewrite a previously filed message.
    session._refile_rows = True
    manager.save(session, in_progress=True)
    assert [m["content"] for m in session.get_history() if m["role"] == "tool"] == ["parallel result"]

    reopened = read_session_file(manager.session_path(session.key), session.key)
    assert reopened is not None
    assert [m["content"] for m in reopened.get_history() if m["role"] == "tool"] == [
        "parallel result",
        INTERRUPTED_TOOL_RESULT,
    ]

    session.record(tool("in-progress", "file text"))
    manager.save(session)
    reopened = read_session_file(manager.session_path(session.key), session.key)
    assert reopened is not None
    assert reopened.get_history() == session.get_history()
    assert [m["content"] for m in session.get_history() if m["role"] == "tool"] == ["parallel result", "file text"]


@pytest.mark.parametrize("shortened_first", [False, True])
def test_openrouter_http_payload_contains_one_result_per_tool_use(monkeypatch, shortened_first):
    from raven.providers.litellm_provider import LiteLLMProvider

    # A stored provider ID and its shortened wire ID can both appear in history.
    call_id = "toolu_retained_long_id"
    normalized = LiteLLMProvider._normalize_tool_call_id(call_id)
    history = [
        {"role": "user", "content": "Read the file."},
        assistant(call_id),
        tool(normalized if shortened_first else call_id, INTERRUPTED_TOOL_RESULT),
        tool(call_id, "file text"),
        tool(normalized, "duplicate shortened ID"),
    ]
    original = deepcopy(history)
    provider = LiteLLMProvider(
        api_key="fixture",
        api_base="https://openrouter.ai/api/v1",
        default_model="openrouter/anthropic/claude-opus-4.6",
        provider_name="openrouter",
    )
    sent = []

    async def respond(self, request, **kwargs):
        sent.append(json.loads(request.content))
        body = {
            "id": "fixture",
            "created": 1,
            "model": "anthropic/claude-opus-4.6",
            "object": "chat.completion",
            "choices": [{"index": 0, "finish_reason": "stop", "message": {"role": "assistant", "content": "OK"}}],
            "usage": {"prompt_tokens": 3, "completion_tokens": 1, "total_tokens": 4},
        }
        if sent[-1].get("stream"):
            body["object"] = "chat.completion.chunk"
            choice = body["choices"][0]
            choice["delta"] = choice.pop("message")
            return httpx.Response(
                200,
                request=request,
                headers={"Content-Type": "text/event-stream"},
                text="data: " + json.dumps(body) + "\n\ndata: [DONE]\n\n",
            )
        return httpx.Response(200, request=request, json=body)

    monkeypatch.setattr(httpx.AsyncClient, "send", respond)

    async def exercise():
        response = await provider.chat_with_retry(history)
        assert response.content == "OK"
        chunks = [chunk async for chunk in provider.chat_stream(history)]
        assert any(chunk.content == "OK" for chunk in chunks)

    asyncio.run(exercise())
    assert history == original
    assert [request.get("stream", False) for request in sent] == [False, True]
    for request in sent:
        calls = [c["id"] for row in request["messages"] for c in row.get("tool_calls") or []]
        results = [r for r in request["messages"] if r["role"] == "tool"]
        assert calls == [normalized]
        assert [(r["tool_call_id"], r["content"]) for r in results] == [(normalized, "file text")]
