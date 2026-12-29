"""Loopback HTTP checks for the model gateway's execution and credential boundaries."""

import asyncio
import json
import secrets
import subprocess
import sys
from dataclasses import replace
from unittest.mock import AsyncMock
from urllib.parse import urlsplit

import pytest
from aiohttp import ClientSession

from raven.node.model_gateway import ContractError, Device, Grant, RoutePlan
from raven.providers.model_gateway import ModelGateway

PLAN = RoutePlan(
    device=Device("host", "installation", "machine"),
    revision=3,
    preset="opencode",
    build="1.18.25",
    transport="gateway",
    provider="custom",
    stored_model="custom/internal",
    wire_model="internal",
    client_model="public",
    agent_protocol="chat",
    upstream_protocol="chat",
    endpoint="https://models.example.test/v1",
    operations=("chat", "models"),
    capabilities=("tools",),
)
GRANT = Grant(PLAN, "dispatch", "process", "grant", "pool", 1)
CHAT = {"model": "public", "messages": [{"role": "user", "content": "public"}]}


@pytest.fixture
async def listener():
    active = {GRANT.target: GRANT}
    infer = AsyncMock(return_value={"model": PLAN.wire_model, "choices": []})
    gateway = ModelGateway(resolve=active.get, infer=infer)
    base = await gateway.start()
    try:
        token = gateway.issue(GRANT).agent_token()
        async with ClientSession() as client:
            yield gateway, client, base, {"Authorization": f"Bearer {token}"}, active, infer
    finally:
        await gateway.close()


async def test_authenticated_models_and_repeat_chat_use_only_the_local_grant(listener):
    gateway, client, base, auth, active, infer = listener
    url = urlsplit(base)
    assert url.hostname == "127.0.0.1" and url.port and url.path == "/v1"
    assert await gateway.start() == base
    async with client.get(base + "/models", headers=auth) as response:
        assert await response.json() == {
            "object": "list",
            "data": [{"object": "model", "id": "public", "owned_by": "raven", "created": 0}],
        }
    infer.assert_not_called()
    for _ in range(2):
        async with client.post(
            base + "/chat/completions", headers={**auth, "Cookie": "private"}, json=CHAT
        ) as response:
            assert await response.json() == {"model": "public", "choices": []}
    assert infer.await_count == 2
    for call in infer.await_args_list:
        assert call.args == (GRANT, {**CHAT, "model": "internal"}) and not call.kwargs


async def test_issue_requires_live_execution_and_chat_protocol(listener):
    gateway, client, base, auth, active, infer = listener
    with pytest.raises(ContractError, match="grant_conflict"):
        gateway.issue(GRANT)
    with pytest.raises(ContractError, match="grant_closed"):
        gateway.issue(replace(GRANT, task="another"))
    with pytest.raises(ContractError, match="unsupported_protocol"):
        gateway.issue(replace(GRANT, plan=replace(PLAN, upstream_protocol="responses")))
    other = replace(GRANT, task="other", dispatch_id="next", grant_id="other", plan=replace(PLAN, operations=("chat",)))
    active[other.target] = other
    headers = {"Authorization": "Bearer " + gateway.issue(other).agent_token()}
    gateway.revoke(GRANT.target)
    gateway.revoke(GRANT.target)
    assert (await client.get(base + "/models", headers=auth)).status == 401
    assert (await client.post(base + "/chat/completions", headers=auth, json=CHAT)).status == 401
    assert (await client.get(base + "/models", headers=headers)).status == 403
    infer.assert_not_called()
    assert (await client.post(base + "/chat/completions", headers=headers, json=CHAT)).status == 200
    infer.assert_awaited_once_with(other, {**CHAT, "model": "internal"})


async def test_shutdown_invalidates_tokens_and_default_gateway_is_inert(listener):
    gateway, client, _, auth, active, infer = listener
    await gateway.close()
    await gateway.close()
    with pytest.raises(ContractError, match="gateway_unavailable"):
        gateway.issue(GRANT)
    base = await gateway.start()
    assert (await client.get(base + "/models", headers=auth)).status == 401
    infer.assert_not_called()
    for resolve in (None, active.get):
        inert = ModelGateway(resolve=resolve)
        try:
            base = await inert.start()
            if resolve is None:
                with pytest.raises(ContractError, match="grant_closed"):
                    inert.issue(GRANT)
            else:
                headers = {"Authorization": "Bearer " + inert.issue(GRANT).agent_token()}
                assert (await client.post(base + "/chat/completions", headers=headers, json=CHAT)).status == 503
        finally:
            await inert.close()


@pytest.mark.parametrize(
    "changed",
    [
        None,
        replace(GRANT, task="another"),
        replace(GRANT, dispatch_id="another"),
        replace(GRANT, grant_id="another"),
        replace(GRANT, key_version=2),
        replace(GRANT, plan=replace(PLAN, revision=4)),
        replace(GRANT, plan=replace(PLAN, device=replace(PLAN.device, authority_id="other"))),
        replace(GRANT, plan=replace(PLAN, device=replace(PLAN.device, installation_id="other"))),
        replace(GRANT, plan=replace(PLAN, build="other")),
    ],
)
async def test_changed_execution_fails_closed(listener, changed):
    _, client, base, auth, active, infer = listener
    active[GRANT.target] = changed
    assert (await client.post(base + "/chat/completions", headers=auth, json=CHAT)).status == 403
    assert (await client.get(base + "/models", headers=auth)).status == 403
    infer.assert_not_called()


async def test_missing_wrong_or_conflicting_credentials_never_reach_inference(listener):
    _, client, base, auth, _, infer = listener
    for headers in (
        {},
        {"Authorization": f"Bearer {secrets.token_urlsafe(32)}"},
        {"Authorization": "Basic " + auth["Authorization"]},
        {"Authorization": auth["Authorization"] + ", " + auth["Authorization"]},
        [*auth.items(), ("Authorization", auth["Authorization"])],
        {**auth, "X-Api-Key": "another"},
        {**auth, "Api-Key": "another"},
        {**auth, "Proxy-Authorization": "another"},
    ):
        assert (await client.get(base + "/models", headers=headers)).status == 401
        assert (await client.post(base + "/chat/completions", headers=headers, json=CHAT)).status == 401
    infer.assert_not_called()


@pytest.mark.parametrize(
    "field",
    [
        "provider",
        "endpoint",
        "base_url",
        "api_key",
        "api_version",
        "organization",
        "extra_headers",
        "session_id",
        "task",
        "dispatch_id",
        "grant_id",
    ],
)
async def test_cannot_select_credentials_identity_or_routing(listener, field):
    _, client, base, auth, _, infer = listener
    body = {**CHAT, field: "private-value"}
    response = await client.post(base + "/chat/completions", headers=auth, json=body)
    assert response.status == 400
    assert "private-value" not in await response.text()
    infer.assert_not_called()


async def test_bad_envelopes_do_not_reach_inference(listener):
    _, client, base, auth, _, infer = listener
    url = base + "/chat/completions"
    for change in (
        {"model": "internal"},
        {"model": None},
        {"model": ["public"]},
        {"messages": []},
        {"n": True},
        {"n": 2},
        {"stream": True},
        {"parallel_tool_calls": True},
    ):
        assert (await client.post(url, headers=auth, json={**CHAT, **change})).status == 400
    for raw in (
        b'{"model":"public","model":"public","messages":[{}]}',
        b'{"model":"public","messages":[{"content":"a","content":"b"}]}',
        b'{"model":"public","messages":[{"content":"\xff"}]}',
        b'{"model":"public","messages":[{}],"temperature":NaN}',
        b'{"model":"public","messages":[{}],"temperature":1e9999}',
        b'{"model":"public","messages":[{"content":"\\ud800"}]}',
        b"[]",
        b"{",
    ):
        response = await client.post(url, headers={**auth, "Content-Type": "application/json"}, data=raw)
        assert response.status == 400
    for headers in (
        {"Content-Type": "text/plain"},
        {"Content-Type": "application/json; charset=utf-16"},
        {"Content-Encoding": "gzip"},
    ):
        assert (await client.post(url, headers={**auth, **headers}, json=CHAT)).status == 415
    infer.assert_not_called()


async def test_only_exact_routes_and_origin_are_allowed(listener):
    _, client, base, auth, _, infer = listener
    for method, path in (
        ("HEAD", "/models"),
        ("POST", "/models"),
        ("OPTIONS", "/chat/completions"),
        ("GET", "/chat/completions"),
        ("POST", "/chat/completions/"),
        ("POST", "/chat/completions?key=foo"),
        ("POST", "/responses"),
        ("POST", "/messages"),
        ("GET", "/keys"),
        ("GET", "/config"),
        ("POST", "/proxy"),
    ):
        assert (await client.request(method, base + path, headers=auth, json=CHAT)).status == 403
    for headers in ({"Host": "localhost"}, {"Origin": "null"}, {"Upgrade": "websocket"}, {"X-Raven-Task": "other"}):
        assert (await client.post(base + "/chat/completions", headers={**auth, **headers}, json=CHAT)).status == 403
    assert (await client.get(base + "/models", headers=auth, json=CHAT)).status == 400
    infer.assert_not_called()


@pytest.mark.parametrize(
    "target,extra,status",
    [
        ("POST /v1/chat/completions", "", 401),
        ("POST /v1/chat/completions", "{auth}{lower_auth}", 401),
        ("POST /v1/chat/completions", "{auth}Host: {host}\r\n", (400, 403)),
        ("POST /v1/%63hat/completions", "{auth}", 403),
        ("POST http://{host}/v1/chat/completions", "{auth}", 403),
        ("CONNECT {host}", "{auth}", 403),
        ("POST /v1/chat/completions", "{auth}", 100),
    ],
)
async def test_expect_checks_before_upload_and_rechecks_after_revocation(listener, target, extra, status):
    gateway, _, base, auth, _, infer = listener
    url = urlsplit(base)
    payload = json.dumps(CHAT).encode()
    reader, writer = await asyncio.open_connection(url.hostname, url.port)
    try:
        head = (
            f"{target} HTTP/1.1\r\nHost: {{host}}\r\n{extra}Expect: 100-continue\r\n"
            f"Content-Type: application/json\r\nContent-Length: {len(payload)}\r\n\r\n"
        ).format(
            host=url.netloc,
            auth=f"Authorization: {auth['Authorization']}\r\n",
            lower_auth=f"authorization: {auth['Authorization']}\r\n",
        )
        writer.write(head.encode())
        async with asyncio.timeout(3):
            reply = await reader.readuntil(b"\r\n\r\n")
            assert int(reply.split()[1]) in (status if isinstance(status, tuple) else (status,))
            if status == 100:
                gateway.revoke(GRANT.target)
                writer.write(payload)
                assert (await reader.readline()).startswith(b"HTTP/1.1 401 ")
    finally:
        writer.close()
        await writer.wait_closed()
    infer.assert_not_called()


@pytest.mark.parametrize("raised", [True, False])
async def test_errors_and_logs_never_echo_credentials(listener, caplog, raised):
    _, client, base, auth, _, infer = listener
    secret = secrets.token_urlsafe()
    if raised:
        infer.side_effect = RuntimeError(secret)
    else:
        infer.return_value = {"error": {"message": secret}}
    with caplog.at_level("DEBUG"):
        response = await client.post(base + "/chat/completions", headers=auth, json=CHAT)
        assert response.status == 502
        reply = await response.text()
        await client.get(base + "/models?key=" + secret, headers=auth)
    assert secret not in reply + caplog.text
    assert auth["Authorization"] not in reply + caplog.text
    infer.assert_awaited_once()


def test_gateway_entrypoint_does_not_load_providers_or_host():
    subprocess.run(
        [
            sys.executable,
            "-c",
            "import sys, raven.providers.model_gateway; "
            "assert not {'litellm', 'raven.providers.base', 'raven.providers.factory', 'raven.rpc', 'raven.agent'} "
            "& sys.modules.keys()",
        ],
        check=True,
    )


async def test_upload_limit_applies_to_fixed_length_and_chunked_requests(listener, monkeypatch):
    _, client, base, auth, _, infer = listener
    monkeypatch.setattr("raven.providers.model_gateway.ingress._MAX_BODY", 20)
    for chunked in (True, None):
        response = await client.post(base + "/chat/completions", headers=auth, json=CHAT, chunked=chunked)
        assert response.status == 413
    infer.assert_not_called()


async def test_revoke_cancels_inflight_inference(listener):
    gateway, client, base, auth, _, infer = listener
    started = asyncio.Event()
    cancelled = asyncio.Event()

    async def wait_for_release(grant, body):
        started.set()
        try:
            await asyncio.Future()
        finally:
            cancelled.set()

    infer.side_effect = wait_for_release
    async with asyncio.timeout(3):
        pending = asyncio.create_task(client.post(base + "/chat/completions", headers=auth, json=CHAT))
        await started.wait()
        gateway.revoke(GRANT.target)
        assert (await pending).status == 403
        assert cancelled.is_set()
