"""Exercise Chat transport over real loopback sockets with synthetic credentials and provider frames."""

from __future__ import annotations

import asyncio
import json
import secrets
from dataclasses import replace
from unittest.mock import AsyncMock, Mock

import aiohttp
import pytest
from aiohttp import web

from raven.node.model_gateway import ContractError, TokenUsage
from raven.providers.model_gateway import ModelGateway
from raven.providers.model_gateway.outbound import approve_endpoint
from raven.providers.model_gateway.transport import ChatTransport, UpstreamError
from tests.test_model_gateway_ingress import CHAT, GRANT, PLAN

STREAM = {**CHAT, "stream": True, "stream_options": {"include_usage": True}}
TOOLS = [{"type": "function", "function": {"name": "read_proof", "parameters": {"type": "object"}}}]
USAGE = {"prompt_tokens": 10, "completion_tokens": 4}
FRAME = {"id": "stable", "model": "internal"}
DONE = b"data: [DONE]\n\n"


def chunk(delta, finish=None, **extra):
    choice = {"index": 0, "delta": delta, "finish_reason": finish}
    return event({**FRAME, "choices": [choice], **extra})


def event(data):
    return b"data: " + json.dumps(data, ensure_ascii=False).encode() + b"\n\n"


def sse(data):
    return web.Response(body=data, content_type="text/event-stream")


def result(**extra):
    message = {"role": "assistant", "content": "internal"}
    choice = {"index": 0, "message": message, "finish_reason": "stop"}
    return {**FRAME, "choices": [choice], **extra}


@pytest.fixture
async def lab(monkeypatch):
    key = secrets.token_hex()
    received = []
    provider = AsyncMock()

    async def chat(request):
        received.append((dict(request.headers), await request.json()))
        return await provider(request)

    app = web.Application()
    app.router.add_post("/api/v1/chat/completions", chat)
    runner = web.AppRunner(app, handler_cancellation=True, access_log=None)
    await runner.setup()
    await web.TCPSite(runner, "127.0.0.1", 0).start()
    endpoint = f"http://127.0.0.1:{runner.addresses[0][1]}/api/v1"
    grant = replace(
        GRANT, plan=replace(PLAN, endpoint=endpoint, capabilities=("tools", "streaming"), max_output_tokens=64)
    )
    observe = Mock()
    transport = ChatTransport(
        lambda g: key if g == grant else "", observe=observe, local_endpoints=frozenset({endpoint})
    )
    gateway = ModelGateway(resolve={grant.target: grant}.get, infer=transport)
    url = await gateway.start() + "/chat/completions"
    token = gateway.issue(grant).agent_token()
    monkeypatch.setenv("HTTP_PROXY", "http://127.0.0.1:1")
    monkeypatch.setenv("NO_PROXY", "")
    try:
        async with aiohttp.ClientSession(headers={"Authorization": f"Bearer {token}"}) as client:
            yield client, url, provider, received, observe, key, token, gateway, grant
    finally:
        await gateway.close()
        await transport.close()
        await runner.cleanup()


async def test_non_streaming_alias_and_credentials_never_cross_boundaries(lab, caplog):
    client, url, provider, received, observe, key, token, _, grant = lab
    provider.side_effect = [
        web.json_response(result(usage=USAGE), headers={"X-Request-ID": key, "Set-Cookie": "session=" + key}),
        web.json_response(result()),
    ]
    with caplog.at_level("DEBUG"):
        for usage in (TokenUsage(10, 4), None):
            headers = {"Cookie": token, "OpenAI-Organization": token, "X-Forwarded-For": token}
            async with client.post(url, json=CHAT, headers=headers) as response:
                assert response.status == 200
                assert await response.json() == {**result(**({"usage": USAGE} if usage else {})), "model": "public"}
                assert key not in await response.text() + str(response.headers)
                observe.assert_called_with(grant, response.headers["X-Request-ID"], "completed", usage)
    assert key not in caplog.text and token not in caplog.text
    assert len(received) == 2 and token not in repr(received)
    assert len({call.args[1] for call in observe.call_args_list}) == 2
    for headers, body in received:
        assert headers["Authorization"] == f"Bearer {key}"
        assert "Cookie" not in headers
        assert body == {**CHAT, "model": "internal", "max_tokens": 64}


@pytest.mark.parametrize("options", [{}, {"parallel_tool_calls": False}])
async def test_serial_tool_route_disables_the_providers_parallel_default(lab, options):
    client, url, provider, received, *_ = lab

    async def respond(request):
        body = await request.json()
        function = {"name": "read_proof", "arguments": "{}"}
        calls = [
            {"index": i, "id": str(i), "type": "function", "function": function}
            for i in range(2 if body.get("parallel_tool_calls", True) else 1)
        ]
        return sse(chunk({"tool_calls": calls}, "tool_calls") + DONE)

    provider.side_effect = respond
    async with client.post(url, json={**STREAM, "tools": TOOLS, **options}) as response:
        assert response.status == 200
        assert (await response.read()).endswith(DONE)
    assert received[0][1]["parallel_tool_calls"] is False


@pytest.mark.parametrize(
    "provider, model, expected",
    [
        ("moonshot", "kimi-k2.5", {"temperature": 1.0}),
        ("openrouter", "moonshotai/kimi-k2.5", {"temperature": 1.0}),
        ("custom", "moonshotai.kimi-k2.5", {"temperature": 1.0}),
        ("openrouter", "qwen/qwen3", {"temperature": 0.2, "reasoning": {"enabled": False}}),
        ("openai", "gpt-4.1", {"temperature": 0.2}),
    ],
)
def test_gateway_applies_only_trusted_provider_parameters(provider, model, expected):
    from raven.providers.model_gateway.codecs.chat import chat_body

    plan = replace(PLAN, provider=provider, stored_model=f"{provider}/{model}", wire_model=model)
    grant = replace(GRANT, plan=plan)
    body = {**CHAT, "temperature": 0.2}
    result = chat_body(json.dumps(body).encode(), grant, local_token="private")
    assert result == {**body, "model": model, **expected}
    with pytest.raises(ContractError):
        chat_body(json.dumps({**body, "reasoning": {"enabled": True}}).encode(), grant, local_token="private")


async def test_sdk_tool_result_round_trips_without_empty_optional_fields(lab):
    from openai.types.chat import ChatCompletionMessage

    client, url, provider, received, *_ = lab
    call = {"id": "call_1", "type": "function", "function": {"name": "read_proof", "arguments": "{}"}}
    message = ChatCompletionMessage(role="assistant", content=None, annotations=[], tool_calls=[call]).model_dump()
    choice = {"index": 0, "message": message, "finish_reason": "tool_calls"}
    provider.return_value = web.json_response(result(choices=[choice]))
    async with client.post(url, json={**CHAT, "tools": TOOLS}) as response:
        assert response.status == 200
        assistant = (await response.json())["choices"][0]["message"]
        assert assistant == {"role": "assistant", "content": None, "tool_calls": [call]}
    history = [
        *CHAT["messages"],
        {**assistant, "refusal": None},
        {"role": "tool", "content": "ok", "tool_call_id": "call_1"},
    ]
    provider.return_value = web.json_response(result())
    async with client.post(url, json={**CHAT, "messages": history, "tools": TOOLS}) as response:
        assert response.status == 200
    assert received[-1][1]["messages"][-2] == assistant


async def test_sdk_delta_tolerates_null_legacy_fields_and_omitted_role(lab):
    from openai.types.chat.chat_completion_chunk import ChoiceDelta

    client, url, provider, *_ = lab
    start = ChoiceDelta(role="assistant", content="Hello").model_dump()
    end = ChoiceDelta(content=" world").model_dump()
    provider.return_value = sse(chunk(start) + chunk(end, "stop") + DONE)
    async with client.post(url, json=STREAM) as response:
        assert response.status == 200
        raw = await response.read()
        assert raw.endswith(DONE)
        assert b"Hello" in raw and b" world" in raw
        assert b"function_call" not in raw


@pytest.mark.parametrize(
    "extra", [{"function_call": {"name": "other"}}, {"audio": {}}, {"annotations": [{}]}, {"other": None}]
)
async def test_unsupported_assistant_fields_are_still_rejected(lab, extra):
    client, url, provider, received, *_ = lab
    frame = result()
    message = frame["choices"][0]["message"]
    message.update(extra)
    provider.return_value = web.json_response(frame)
    async with client.post(url, json=CHAT) as response:
        assert response.status == 502
    async with client.post(url, json={**CHAT, "messages": [*CHAT["messages"], message]}) as response:
        assert response.status == 400
    assert len(received) == 1


async def test_tool_call_ids_can_be_reused_after_their_results(lab):
    client, url, provider, received, *_ = lab
    messages = list(CHAT["messages"])
    for index in range(2):
        fn = {"name": "read_proof", "arguments": json.dumps({"index": index})}
        call = {"id": "call_1", "type": "function", "function": fn}
        message = {"role": "assistant", "content": None, "tool_calls": [call]}
        choice = {"index": 0, "message": message, "finish_reason": "tool_calls"}
        provider.return_value = web.json_response(result(choices=[choice]))
        async with client.post(url, json={**CHAT, "messages": messages, "tools": TOOLS}) as response:
            assert response.status == 200
            messages.append((await response.json())["choices"][0]["message"])
        messages.append({"role": "tool", "tool_call_id": call["id"], "content": str(index)})
    provider.return_value = web.json_response(result())
    async with client.post(url, json={**CHAT, "messages": messages, "tools": TOOLS}) as response:
        assert response.status == 200
    assert received[-1][1]["messages"] == messages


def test_parallel_tool_calls_still_require_distinct_ids():
    from raven.providers.model_gateway.codecs.chat import chat_body

    grant = replace(GRANT, plan=replace(PLAN, capabilities=("tools", "parallel_tools")))
    call = {"id": "same", "type": "function", "function": {"name": "read_proof", "arguments": "{}"}}
    messages = [
        *CHAT["messages"],
        {"role": "assistant", "tool_calls": [call, call]},
        {"role": "tool", "tool_call_id": "same", "content": "proof"},
    ]
    with pytest.raises(ContractError, match="invalid_message"):
        chat_body(json.dumps({**CHAT, "messages": messages, "tools": TOOLS}).encode(), grant, local_token="private")


async def test_stream_multiline_utf8_and_two_round_function_call(lab):
    client, url, provider, received, observe, _, _, _, grant = lab
    name = "read_proof"
    first = {"index": 0, "id": "call_1", "type": "function", "function": {"name": name, "arguments": '{"x":'}}
    second = {"index": 0, "function": {"arguments": "1}"}}
    late = event({**FRAME, "choices": [], "usage": USAGE})
    data = (
        b": heartbeat\r\n\r\n"
        + chunk({"role": "assistant", "content": "caf\u00e9"}).replace(b", ", b",\r\ndata: ", 1)
        + chunk({"tool_calls": [first]})
        + chunk({"tool_calls": [second]})
        + chunk({}, "tool_calls")
        + late
        + DONE
    )

    async def send(request):
        response = web.StreamResponse(headers={"Content-Type": "text/event-stream; charset=utf-8"})
        await response.prepare(request)
        for byte in data:
            await response.write(bytes([byte]))
            await asyncio.sleep(0)
        return response

    provider.side_effect = send
    body = {**STREAM, "tools": TOOLS}
    async with client.post(url, json=body) as response:
        assert response.status == 200
        raw = await response.read()
        assert raw.endswith(DONE)
        events = [json.loads(line[6:]) for line in raw[: -len(DONE)].splitlines() if line]
        assert all(e["model"] == "public" for e in events)
        assert events[0]["choices"][0]["delta"]["content"] == "caf\u00e9"
        assert [e["choices"][0]["delta"]["tool_calls"][0] for e in events[1:3]] == [first, second]
        assert events[3]["choices"][0]["finish_reason"] == "tool_calls" and events[4]["usage"] == USAGE
        observe.assert_called_once_with(grant, response.headers["X-Request-ID"], "completed", TokenUsage(10, 4))
    provider.side_effect = None
    provider.return_value = sse(chunk({"content": "proof received"}, "stop") + DONE)
    call = {"id": first["id"], "type": "function", "function": {"name": name, "arguments": '{"x":1}'}}
    messages = [
        *CHAT["messages"],
        {"role": "assistant", "tool_calls": [call]},
        {"role": "tool", "tool_call_id": first["id"], "content": "proof"},
    ]
    async with client.post(url, json={**body, "messages": messages}) as response:
        assert (await response.read()).endswith(DONE)
    assert len(received) == observe.call_count == 2
    assert received[1][1]["messages"] == messages


@pytest.mark.parametrize(
    "failure",
    [
        b'data: {"choices":[',
        chunk({}, "stop"),
        chunk({}, "stop") + chunk({}, "stop") + DONE,
        chunk({}, id="changed") + DONE,
        chunk(
            {
                "tool_calls": [
                    {"index": 0, "id": "id", "type": "function", "function": {"name": "read_proof", "arguments": "{"}}
                ]
            },
            "tool_calls",
        )
        + DONE,
        chunk(
            {
                "tool_calls": [
                    {"index": 1, "id": "id", "type": "function", "function": {"name": "read_proof", "arguments": "{}"}}
                ]
            },
            "tool_calls",
        )
        + DONE,
        chunk(
            {
                "tool_calls": [
                    {"index": 0, "id": "id", "type": "function", "function": {"name": "other", "arguments": "{}"}}
                ]
            },
            "tool_calls",
        )
        + DONE,
        DONE,
    ],
)
async def test_interrupted_sse_closes_without_completion_or_replay(lab, failure):
    client, url, provider, received, observe, *_ = lab
    release = asyncio.Event()

    async def send(request):
        response = web.StreamResponse(headers={"Content-Type": "text/event-stream"})
        await response.prepare(request)
        await response.write(chunk({"content": "partial"}))
        await release.wait()
        await response.write(failure)
        return response

    provider.side_effect = send
    async with client.post(url, json={**STREAM, "tools": TOOLS}) as response:
        assert b"partial" in await response.content.readuntil(b"\n\n")
        release.set()
        with pytest.raises(aiohttp.ClientPayloadError):
            await response.read()
    assert len(received) == observe.call_count == 1
    assert observe.call_args.args[2:] == ("interrupted", None)


@pytest.mark.parametrize("revoke", [True, False])
async def test_disconnect_or_revoke_closes_blocked_upstream(lab, revoke):
    client, url, provider, received, observe, _, _, gateway, grant = lab
    closed = asyncio.Event()

    async def send(request):
        response = web.StreamResponse(headers={"Content-Type": "text/event-stream"})
        await response.prepare(request)
        try:
            await response.write(chunk({"content": "start"}))
            await asyncio.Future()
        finally:
            closed.set()

    provider.side_effect = send
    async with asyncio.timeout(3):
        async with client.post(url, json=STREAM) as response:
            assert b"start" in await response.content.readuntil(b"\n\n")
            if revoke:
                gateway.revoke(grant.target)
                with pytest.raises(aiohttp.ClientPayloadError):
                    await response.read()
        await closed.wait()
    assert len(received) == observe.call_count == 1
    assert observe.call_args.args[2:] == ("cancelled", None)


@pytest.mark.parametrize(
    ("status", "downstream", "code"),
    [
        (401, 403, "upstream_auth_failed"),
        (403, 403, "upstream_auth_failed"),
        (429, 429, "upstream_rate_limited"),
        (503, 503, "upstream_unavailable"),
        (504, 504, "upstream_timeout"),
        (307, 502, "upstream_error"),
        (200, 502, "invalid_upstream_response"),
    ],
)
async def test_errors_before_first_frame_are_redacted_and_never_retried(lab, status, downstream, code, caplog):
    client, url, provider, received, observe, key, token, _, grant = lab
    provider.return_value = web.Response(
        status=status,
        content_type="text/event-stream",
        headers={"Retry-After": "15", "X-Secret": key, "Location": grant.plan.endpoint + "/chat/completions"},
        body=event({"error": {"message": key}}) + DONE,
    )
    with caplog.at_level("DEBUG"):
        async with client.post(url, json=STREAM) as response:
            assert response.status == downstream
            assert response.headers.get("Retry-After") == ("15" if status == 429 else None)
            error = (await response.json())["error"]
            assert error["code"] == code
            assert error["request_id"] == response.headers["X-Request-ID"]
            assert len(error["request_id"]) == 32 and error["request_id"].isalpha()
            reply = str(response.headers) + await response.text() + caplog.text
            assert key not in reply and token not in reply
    assert len(received) == observe.call_count == 1
    assert observe.call_args.args[2:] == ("failed", None)


@pytest.mark.parametrize(
    "endpoint",
    [
        "http://127.0.0.1:3456/v1",
        "https://0x7f000001",
        "https://127.1",
        "https://[::1]",
        "https://169.254.169.254",
        "https://[64:ff9b::a9fe:a9fe]",
        "https://app.localhost",
        "https://8.8.8.8/%2e%2e",
        "https://8.8.8.8/../v1",
        "https://10.0.0.1",
    ],
)
async def test_block_implicit_loopback_metadata_private_and_ambiguous_targets(endpoint):
    with pytest.raises(ContractError, match="endpoint_denied"):
        await approve_endpoint(endpoint)


async def test_pin_one_resolution_and_reject_mixed_public_private(monkeypatch):
    dns = AsyncMock(
        side_effect=[
            [(0, 0, 0, "", ("8.8.8.8", 443))],
            [(0, 0, 0, "", ("8.8.8.8", 443)), (0, 0, 0, "", ("127.0.0.1", 443))],
        ]
    )
    monkeypatch.setattr(asyncio.get_running_loop(), "getaddrinfo", dns)
    endpoint = "https://models.example.test/v1"
    assert await approve_endpoint(endpoint) == "https://8.8.8.8/v1"
    dns.assert_awaited_once()
    with pytest.raises(ContractError, match="endpoint_denied"):
        await approve_endpoint(endpoint)


async def test_invalid_requests_never_reach_provider(lab):
    client, url, provider, received, observe, _, token, *_ = lab
    for change in (
        {"max_tokens": 65},
        {"max_tokens": 2, "max_completion_tokens": 1},
        {"messages": [{"role": "tool", "content": "orphan", "tool_call_id": "id"}]},
        {"messages": [{"role": "user", "content": token}]},
        {"messages": [{"role": "user", "content": [{"type": "image_url", "url": "private"}]}]},
        {"tools": [{"type": "web_search"}]},
        {"stream_options": {"unknown": True}},
    ):
        assert (await client.post(url, json={**STREAM, **change})).status == 400
    assert not received and not observe.called


async def test_hidden_or_oversized_first_event_is_rejected_before_committing(lab, monkeypatch):
    client, url, provider, received, observe, key, *_ = lab
    monkeypatch.setattr("raven.providers.model_gateway.codecs.chat._MAX_EVENT", 512)
    for invalid in (
        chunk({"content": key}, "stop") + DONE,
        chunk({"content": "x" * 513}, "stop") + DONE,
        b'data: {"choices": [], "choices": []}\n\n',
        b'data: {"id": "\xff"}\n\n',
    ):
        provider.return_value = sse(invalid)
        async with client.post(url, json=STREAM) as response:
            assert response.status == 502
            assert key not in await response.text()
    assert len(received) == observe.call_count == 4


async def test_usage_reporting_failure_does_not_break_or_restart_output(lab):
    client, url, provider, received, observe, *_ = lab
    observe.side_effect = OSError("report unavailable")
    provider.return_value = sse(chunk({"content": "capped"}, "length", usage=USAGE) + DONE)
    async with client.post(url, json=STREAM) as response:
        assert response.status == 200
        raw = await response.read()
        assert b'"finish_reason":"length"' in raw and raw.endswith(DONE)
    assert len(received) == observe.call_count == 1
    assert observe.call_args.args[-1] == TokenUsage(10, 4)


async def test_gateway_cannot_send_its_key_to_itself_or_unapproved_loopback():
    credential = Mock()
    transport = ChatTransport(credential)
    active = {}
    gateway = ModelGateway(resolve=active.get, infer=transport)
    base = await gateway.start()
    try:
        async with aiohttp.ClientSession() as client:
            for i, endpoint in enumerate((base, "http://127.0.0.1:8888/v1")):
                grant = replace(GRANT, plan=replace(PLAN, endpoint=endpoint), grant_id=str(i))
                active[grant.target] = grant
                auth = {"Authorization": "Bearer " + gateway.issue(grant).agent_token()}
                async with client.post(base + "/chat/completions", json=CHAT, headers=auth) as response:
                    assert response.status == 403
                    assert (await response.json())["error"]["code"] == "endpoint_denied"
        credential.assert_not_called()
    finally:
        await gateway.close()
        await transport.close()


async def test_tls_and_host_keep_the_provider_name_when_connecting_to_a_pin(monkeypatch):
    dns = AsyncMock(return_value=[(0, 0, 0, "", ("8.8.8.8", 443))])
    monkeypatch.setattr(asyncio.get_running_loop(), "getaddrinfo", dns)
    post = Mock(side_effect=TimeoutError)
    monkeypatch.setattr(aiohttp.ClientSession, "post", post)
    transport = ChatTransport(lambda grant: secrets.token_hex())
    try:
        attempt = await transport(GRANT, {**CHAT, "model": PLAN.wire_model})
        with pytest.raises(UpstreamError, match="upstream_timeout"):
            await anext(attempt.chunks)
        dns.assert_awaited_once()
        post.assert_called_once()
        assert post.call_args.args == ("https://8.8.8.8/v1/chat/completions",)
        options = post.call_args.kwargs
        assert options["headers"]["Host"] == options["server_hostname"] == "models.example.test"
        assert options["allow_redirects"] is False
    finally:
        await transport.close()


@pytest.mark.parametrize("field", ["content", "refusal", "tool_calls"])
async def test_split_credential_echo_is_never_disclosed(lab, field):
    client, url, provider, received, observe, key, *_ = lab
    if field == "tool_calls":
        first = {
            "index": 0,
            "id": "secret",
            "type": "function",
            "function": {"name": "read_proof", "arguments": '{"s":"' + key[:20]},
        }
        second = {"index": 0, "function": {"arguments": key[20:] + '"}'}}
        data = chunk({field: [first]}) + chunk({field: [second]}, "tool_calls")
    else:
        data = chunk({field: "hello " + key[:20]}) + chunk({field: key[20:30]}) + chunk({field: key[30:]}, "stop")
    provider.return_value = sse(data + DONE)
    async with client.post(url, json={**STREAM, "tools": TOOLS}) as response:
        assert response.status == 502
        assert key[:20] not in await response.text()
    assert len(received) == observe.call_count == 1


async def test_ordinary_text_sharing_a_key_prefix_keeps_the_original_events(lab):
    client, url, provider, received, observe, key, *_ = lab
    data = chunk({"content": "hello " + key[:4]}) + chunk({"content": " world"}) + chunk({}, "stop") + DONE
    provider.return_value = sse(data)
    async with client.post(url, json=STREAM) as response:
        assert response.status == 200
        chunks = (await response.read()).splitlines()
        assert [json.loads(chunks[i][6:])["choices"][0]["delta"] for i in (0, 2)] == [
            {"content": "hello " + key[:4]},
            {"content": " world"},
        ]


@pytest.mark.parametrize("limit", [{}, {"max_tokens": 12}, {"max_completion_tokens": 32}])
@pytest.mark.parametrize("stream", [True, False])
async def test_output_ceiling_fills_only_an_omitted_limit(lab, limit, stream):
    client, url, provider, received, *_ = lab
    provider.return_value = sse(chunk({"content": "ok"}, "stop") + DONE) if stream else web.json_response(result())
    async with client.post(url, json={**CHAT, "stream": stream, **limit}) as response:
        assert response.status == 200
        await response.read()
    sent = received[0][1]
    assert {k: sent[k] for k in ("max_tokens", "max_completion_tokens") if k in sent} == (limit or {"max_tokens": 64})


@pytest.mark.parametrize("choice", ["required", {"type": "function", "function": {"name": "read_proof"}}])
@pytest.mark.parametrize("stream", [True, False])
async def test_required_tool_must_be_called_before_normal_completion(lab, choice, stream):
    client, url, provider, _, observe, *_ = lab
    call = {"id": "a", "type": "function", "function": {"name": "read_proof", "arguments": "{}"}}
    if stream:
        provider.side_effect = [
            sse(chunk({"content": "skipped"}, "stop") + DONE),
            sse(chunk({"tool_calls": [{"index": 0, **call}]}, "tool_calls") + DONE),
        ]
    else:
        valid = result()
        valid["choices"][0]["message"]["tool_calls"] = [call]
        valid["choices"][0]["finish_reason"] = "tool_calls"
        provider.side_effect = [web.json_response(result()), web.json_response(valid)]
    body = {**CHAT, "tools": TOOLS, "tool_choice": choice, "stream": stream}
    async with client.post(url, json=body) as response:
        assert response.status == 502
        assert (await response.json())["error"]["code"] == "invalid_upstream_response"
    assert observe.call_args.args[2] == "failed"
    async with client.post(url, json=body) as response:
        assert response.status == 200
        assert b"read_proof" in await response.read()
