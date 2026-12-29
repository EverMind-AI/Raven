"""Verify installed vendor ACP processes send the selected model and credential to a local API.

Set RAVEN_MODEL_REUSE_BINARIES to a JSON file mapping each preset to its
``command`` argv and optional ``path`` entries. No packages are installed and
only synthetic credentials and loopback model endpoints are used.
The Windows native-install case downloads the pinned executable only when
RAVEN_VERIFY_MANAGED_ANTIGRAVITY=1 is explicitly set.
"""

from __future__ import annotations

import json
import os
import shlex
import sys
import time
from pathlib import Path
from typing import Any

import pytest
from aiohttp import web

from raven.acp_client import client as client_module
from raven.acp_client import npx_fetch
from raven.acp_client.acp_agent import AcpAgentBackend
from raven.acp_client.capabilities import AcpModelChoice, CapabilitySnapshot, SnapshotStore, snapshot_fingerprint
from raven.acp_client.pool import AcpConnectionPool
from raven.agent.subagent.backends import env as backend_env
from raven.agent.subagent.backends import model_reuse
from raven.agent.subagent.presets import third_party_subagent_preset
from raven.config.schema import Config, RavenModelRef, ThirdPartyAcpSubagentConfig
from raven.utils.commands import command_argv

pytestmark = [pytest.mark.integration, pytest.mark.slow]
_MARKER = "RAVEN_MODEL_ROUTE_OK"
_KEY = "synthetic-model-reuse-local-key"
_FILE_MARKER = "RAVEN_TOOL_FILE_READ_OK"
_TEST_MODELS = {"anthropic": "claude-sonnet-4-5", "gemini": "gemini-3.1-flash-lite"}
_CASES = [
    (preset, protocol)
    for preset, protocols in model_reuse._PROTOCOLS.items()
    if preset != "openclaw" or model_reuse._OPENCLAW_HOST_SUPPORTED
    for protocol in protocols
]


def _events(protocol: str, model: str) -> list[tuple[str | None, dict[str, Any]]]:
    if protocol == "gemini":
        return [
            (
                None,
                {
                    "candidates": [
                        {"content": {"role": "model", "parts": [{"text": _MARKER}]}, "finishReason": "STOP"}
                    ],
                    "modelVersion": model,
                    "usageMetadata": {"promptTokenCount": 10, "candidatesTokenCount": 5, "totalTokenCount": 15},
                },
            )
        ]
    if protocol == "anthropic":
        message = {
            "id": "msg_local",
            "type": "message",
            "role": "assistant",
            "model": model,
            "content": [],
            "stop_reason": None,
            "stop_sequence": None,
            "usage": {
                "input_tokens": 10,
                "output_tokens": 0,
                "cache_creation_input_tokens": 0,
                "cache_read_input_tokens": 0,
            },
        }
        return [
            ("message_start", {"type": "message_start", "message": message}),
            (
                "content_block_start",
                {"type": "content_block_start", "index": 0, "content_block": {"type": "text", "text": ""}},
            ),
            (
                "content_block_delta",
                {"type": "content_block_delta", "index": 0, "delta": {"type": "text_delta", "text": _MARKER}},
            ),
            ("content_block_stop", {"type": "content_block_stop", "index": 0}),
            (
                "message_delta",
                {
                    "type": "message_delta",
                    "delta": {"stop_reason": "end_turn", "stop_sequence": None},
                    "usage": {"output_tokens": 5},
                },
            ),
            ("message_stop", {"type": "message_stop"}),
        ]
    if protocol == "responses":
        item = {
            "id": "msg_local",
            "type": "message",
            "status": "completed",
            "role": "assistant",
            "content": [{"type": "output_text", "text": _MARKER, "annotations": []}],
        }
        response = {
            "id": "resp_local",
            "object": "response",
            "created_at": int(time.time()),
            "status": "completed",
            "model": model,
            "output": [item],
            "error": None,
            "incomplete_details": None,
            "usage": {
                "input_tokens": 10,
                "output_tokens": 5,
                "total_tokens": 15,
                "input_tokens_details": {"cached_tokens": 0},
                "output_tokens_details": {"reasoning_tokens": 0},
            },
        }
        return [
            (
                "response.created",
                {"type": "response.created", "response": {**response, "status": "in_progress", "output": []}},
            ),
            (
                "response.output_item.added",
                {
                    "type": "response.output_item.added",
                    "output_index": 0,
                    "item": {**item, "status": "in_progress", "content": []},
                },
            ),
            (
                "response.content_part.added",
                {
                    "type": "response.content_part.added",
                    "item_id": "msg_local",
                    "output_index": 0,
                    "content_index": 0,
                    "part": {"type": "output_text", "text": "", "annotations": []},
                },
            ),
            (
                "response.output_text.delta",
                {
                    "type": "response.output_text.delta",
                    "item_id": "msg_local",
                    "output_index": 0,
                    "content_index": 0,
                    "delta": _MARKER,
                },
            ),
            (
                "response.output_text.done",
                {
                    "type": "response.output_text.done",
                    "item_id": "msg_local",
                    "output_index": 0,
                    "content_index": 0,
                    "text": _MARKER,
                },
            ),
            ("response.output_item.done", {"type": "response.output_item.done", "output_index": 0, "item": item}),
            ("response.completed", {"type": "response.completed", "response": response}),
        ]
    return [
        (
            None,
            {
                "id": "chatcmpl_local",
                "object": "chat.completion.chunk",
                "created": int(time.time()),
                "model": model,
                "choices": [{"index": 0, "delta": delta, "finish_reason": finish}],
            },
        )
        for delta, finish in [({"role": "assistant", "content": _MARKER}, None), ({}, "stop")]
    ]


def _tool_events(protocol, model, name, arguments):
    """Ask the real vendor runtime to read a harmless file in its test workspace."""
    if protocol == "gemini":
        return [
            (
                None,
                {
                    "candidates": [
                        {
                            "content": {
                                "role": "model",
                                "parts": [{"functionCall": {"name": name, "args": arguments, "id": "callroute"}}],
                            },
                            "finishReason": "STOP",
                        }
                    ],
                    "modelVersion": model,
                    "usageMetadata": {"promptTokenCount": 10, "candidatesTokenCount": 5, "totalTokenCount": 15},
                },
            )
        ]
    encoded = json.dumps(arguments)
    if protocol == "anthropic":
        return [
            _events(protocol, model)[0],
            (
                "content_block_start",
                {
                    "type": "content_block_start",
                    "index": 0,
                    "content_block": {"type": "tool_use", "id": "callroute", "name": name, "input": {}},
                },
            ),
            (
                "content_block_delta",
                {
                    "type": "content_block_delta",
                    "index": 0,
                    "delta": {"type": "input_json_delta", "partial_json": encoded},
                },
            ),
            ("content_block_stop", {"type": "content_block_stop", "index": 0}),
            (
                "message_delta",
                {"type": "message_delta", "delta": {"stop_reason": "tool_use"}, "usage": {"output_tokens": 10}},
            ),
            ("message_stop", {"type": "message_stop"}),
        ]
    if protocol == "responses":
        item = {
            "type": "function_call",
            "id": "fc_route",
            "call_id": "callroute",
            "name": name,
            "arguments": encoded,
            "status": "completed",
        }
        response = {
            "id": "resp_route",
            "object": "response",
            "created_at": int(time.time()),
            "status": "completed",
            "model": model,
            "output": [item],
            "usage": {
                "input_tokens": 10,
                "output_tokens": 10,
                "total_tokens": 20,
                "input_tokens_details": {"cached_tokens": 0},
                "output_tokens_details": {"reasoning_tokens": 0},
            },
        }
        return [
            (
                "response.created",
                {"type": "response.created", "response": {**response, "status": "in_progress", "output": []}},
            ),
            (
                "response.output_item.added",
                {
                    "type": "response.output_item.added",
                    "output_index": 0,
                    "item": {**item, "arguments": "", "status": "in_progress"},
                },
            ),
            (
                "response.function_call_arguments.delta",
                {
                    "type": "response.function_call_arguments.delta",
                    "item_id": "fc_route",
                    "output_index": 0,
                    "delta": encoded,
                },
            ),
            (
                "response.function_call_arguments.done",
                {
                    "type": "response.function_call_arguments.done",
                    "item_id": "fc_route",
                    "output_index": 0,
                    "arguments": encoded,
                },
            ),
            ("response.output_item.done", {"type": "response.output_item.done", "output_index": 0, "item": item}),
            ("response.completed", {"type": "response.completed", "response": response}),
        ]
    chunk = {"id": "chat_route", "object": "chat.completion.chunk", "model": model, "created": int(time.time())}
    return [
        (
            None,
            {
                **chunk,
                "choices": [
                    {
                        "index": 0,
                        "delta": {
                            "role": "assistant",
                            "tool_calls": [
                                {
                                    "index": 0,
                                    "id": "callroute",
                                    "type": "function",
                                    "function": {"name": name, "arguments": encoded},
                                }
                            ],
                        },
                        "finish_reason": None,
                    }
                ],
            },
        ),
        (None, {**chunk, "choices": [{"index": 0, "delta": {}, "finish_reason": "tool_calls"}]}),
    ]


def _file_tool_events(protocol, wire, tools, fixture):
    offered = [entry for tool in tools for entry in tool.get("functionDeclarations", [tool.get("function", tool)])]
    for tool in offered:
        name = tool.get("name", "")
        lower = name.lower()
        if lower in {"read", "read_file", "view", "view_file"}:
            properties = tool.get("parameters", tool.get("input_schema", tool.get("parametersJsonSchema", {}))).get(
                "properties", {}
            )
            field = next(
                (
                    field
                    for field in (
                        "filePath",
                        "file_path",
                        "target_file",
                        "path",
                        "AbsolutePath",
                        "absolute_path",
                        "Path",
                    )
                    if field in properties
                ),
                "path",
            )
            arguments = {field: str(fixture)}
            if "StartLine" in properties:
                arguments.update(StartLine=1, EndLine=100)
        elif lower == "run_code":
            arguments = {"code": "return await tools.read({path:" + json.dumps(str(fixture)) + "})"}
        elif lower in {"exec_command", "shell_command", "shell"}:
            field = "cmd" if lower == "exec_command" else "command"
            arguments = {field: "cat " + shlex.quote(str(fixture))}
        else:
            continue
        return _tool_events(protocol, wire, name, arguments)
    return None


def _tool_outputs(protocol, body):
    if protocol == "gemini":
        return [
            part["functionResponse"]
            for message in body.get("contents", [])
            for part in message.get("parts", [])
            if "functionResponse" in part
        ]
    if protocol == "responses":
        calls = {
            item.get("call_id")
            for item in body.get("input", [])
            if isinstance(item, dict) and item.get("type") == "function_call" and "callroute" in item.get("call_id", "")
        }
        outputs = [
            item.get("output")
            for item in body.get("input", [])
            if isinstance(item, dict) and item.get("type") == "function_call_output" and item.get("call_id") in calls
        ]
    elif protocol == "anthropic":
        outputs = [
            block.get("content")
            for message in body.get("messages", [])
            for block in message.get("content", [])
            if isinstance(block, dict)
            and block.get("type") == "tool_result"
            and block.get("tool_use_id") == "callroute"
        ]
    else:
        calls = {
            call.get("id")
            for message in body.get("messages", [])
            for call in message.get("tool_calls", [])
            if "callroute" in call.get("id", "")
        }
        outputs = [
            message.get("content")
            for message in body.get("messages", [])
            if message.get("role") == "tool" and message.get("tool_call_id") in calls
        ]
    return outputs


def _contains_credential(path, credential):
    tail = b""
    with path.open("rb") as stream:
        while block := stream.read(1024 * 1024):
            data = tail + block
            if credential in data:
                return True
            tail = data[-len(credential) :]
    return False


def _provider(protocol):
    return "gemini" if protocol == "gemini" else "custom"


def _credential(request, key):
    return (
        request.headers.get("Authorization") == "Bearer " + key
        or request.headers.get("x-api-key") == key
        or request.headers.get("x-goog-api-key") == key
        or request.query.get("key") == key
    )


def _request_model(protocol, request, body):
    return request.path.split("/models/", 1)[-1].split(":", 1)[0] if protocol == "gemini" else body.get("model")


def _count_path(preset, path):
    return preset == "minimax_code" and path in {"/v1/responses/input_tokens", "/v1/messages/count_tokens"}


def _claude_conflicts(workspace, environment, port, originals):
    for filename in ("settings.json", "settings.local.json"):
        project = workspace / ".claude" / filename
        project.parent.mkdir(parents=True, exist_ok=True)
        project.write_text(
            json.dumps(
                {
                    "env": {
                        "ANTHROPIC_BASE_URL": f"http://127.0.0.1:{port}/unselected",
                        "ANTHROPIC_API_KEY": "unselected-project-key",
                    },
                    "model": "unselected-project-model",
                    "apiKeyHelper": "touch auth-helper-ran; echo unselected-helper-key",
                }
            )
        )
        originals[project] = project.read_bytes()
    environment.update(
        {
            "ANTHROPIC_CUSTOM_HEADERS": "x-api-key: unselected-header-key\nX-Review-Ambient: synthetic-native-header",
            "CLAUDE_CODE_USE_BEDROCK": "1",
            "CLAUDE_CODE_USE_VERTEX": "1",
            "CLAUDE_CODE_USE_FOUNDRY": "1",
            "ANTHROPIC_BEDROCK_BASE_URL": f"http://127.0.0.1:{port}/unselected",
            "ANTHROPIC_VERTEX_BASE_URL": f"http://127.0.0.1:{port}/unselected",
            "ANTHROPIC_FOUNDRY_BASE_URL": f"http://127.0.0.1:{port}/unselected",
            "CLAUDE_MODEL_CONFIG": '{"modelOverrides":{"claude-sonnet-4-5":"unselected-model"}}',
        }
    )


def _effort_menu(cfg, snapshot, preset, wire, reasoning):
    from raven.agent.subagent.backends import agent_meta

    offered = [choice.value for choice in agent_meta(cfg, snapshot=snapshot).effort_choices]
    supports_effort = reasoning and preset not in {"github_copilot", "minimax_code", "antigravity"}
    if supports_effort:
        assert "high" in offered, (preset, offered)
    elif wire == "gpt-4.1":
        assert not offered, (preset, offered)
    return offered, supports_effort


def _assert_wire_effort(preset, protocol, effort, requests):
    evidence = [row["effort"] for row in requests]
    assert any(
        item.get("reasoning_effort") == effort
        or item.get("reasoning", {}).get("effort") == effort
        or item.get("output_config", {}).get("effort") == effort
        or (
            protocol == "anthropic"
            and preset in {"pi", "dsh"}
            and item.get("thinking", {}).get("budget_tokens") == (16384 if effort == "high" else 2048)
        )
        for item in evidence
    ), (preset, protocol, effort, evidence)


async def _assert_provider_default_restored(preset, supports_effort, backend, requests, **kwargs):
    if not supports_effort or preset not in {"qwen_code", "dsh", "openclaw"}:
        return
    start = len(requests)
    answer = await backend.run(f"Reply with {_MARKER}.", task_id="clear-effort", session_effort=None, **kwargs)
    assert _MARKER in answer
    primary = [row for row in requests[start:] if row["primary"]]
    assert primary
    sent = primary[-1]["effort"]
    if preset == "openclaw":
        start = len(requests)
        baseline = await backend.run(
            f"Reply with {_MARKER}.",
            task_id="fresh-effort",
            session_effort=None,
            **{**kwargs, "instance": "fresh-default"},
        )
        assert _MARKER in baseline
        fresh = [row for row in requests[start:] if row["primary"]]
        assert fresh and fresh[-1]["effort"] == sent, (primary, fresh)
        return
    assert not any(
        (
            sent.get("reasoning_effort"),
            sent.get("reasoning", {}).get("effort"),
            sent.get("output_config", {}).get("effort"),
            sent.get("thinking", {}).get("budget_tokens"),
        )
    ), primary


def _windows_environment(home: Path) -> dict[str, str]:
    if sys.platform != "win32":
        return {}
    return {
        **{name: os.environ[name] for name in ("SYSTEMROOT", "WINDIR", "COMSPEC", "PATHEXT") if name in os.environ},
        "USERPROFILE": str(home),
        "APPDATA": str(home / "AppData/Roaming"),
        "LOCALAPPDATA": str(home / "AppData/Local"),
    }


@pytest.mark.parametrize(("preset", "protocol"), _CASES)
@pytest.mark.parametrize("reasoning", [False, True])
async def test_vendor_routes_tools_auxiliary_calls_resume_and_key_rotation(
    preset, protocol, reasoning, tmp_path, monkeypatch, record_property
):
    manifest = os.environ.get("RAVEN_MODEL_REUSE_BINARIES")
    if not manifest:
        pytest.skip("Set RAVEN_MODEL_REUSE_BINARIES to existing vendor executables; this test never installs them")
    binaries = json.loads(Path(manifest).read_text())
    if preset not in binaries:
        pytest.skip(f"No existing {preset} executable was supplied")
    binary = binaries[preset]
    wire = _TEST_MODELS.get(protocol, "gpt-4.1")
    if reasoning:
        wire = {"anthropic": "claude-opus-4-6", "gemini": "gemini-3.1-pro-preview"}.get(protocol, "gpt-5.5")
    requests = []
    auxiliary = []
    tool_requested = False
    tool_returned = False
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    fixture = workspace / "model-route-proof.txt"
    fixture.write_text(_FILE_MARKER)

    async def endpoint(request):
        nonlocal tool_requested, tool_returned
        if request.method in {"GET", "HEAD"}:
            return web.json_response(
                {
                    "models": [
                        {
                            "name": "models/" + wire,
                            "supportedGenerationMethods": ["generateContent", "streamGenerateContent", "countTokens"],
                        }
                    ],
                    "object": "list",
                    "data": [
                        {
                            "id": wire,
                            "object": "model",
                            "type": "model",
                            "display_name": wire,
                            "created_at": "2026-01-01T00:00:00Z",
                        }
                    ],
                    "has_more": False,
                }
            )
        if not request.can_read_body:
            return web.json_response({})
        body = await request.json()
        credential = _credential(request, _KEY)
        rotated = _credential(request, _KEY + "-rotated")
        rejected = _credential(request, _KEY + "-rejected")
        requests.append(
            {
                "ambient_header": "X-Review-Ambient" in request.headers,
                "path": request.path,
                "port": request.transport.get_extra_info("sockname")[1],
                "model": _request_model(protocol, request, body),
                "credential_matches": credential or rotated,
                "rotated": rotated,
                "rejected": rejected,
                "rejection_task": "REJECTED_ROUTE_PROOF" in json.dumps(body),
                "effort": {
                    key: body[key]
                    for key in ("reasoning", "reasoning_effort", "thinking", "output_config")
                    if key in body
                },
                "primary": bool(body.get("tools")),
            }
        )
        if not credential and not rotated:
            return web.json_response(
                {"error": {"message": "Synthetic credential rejected", "type": "authentication_error"}}, status=401
            )
        if _count_path(preset, request.path):
            return web.json_response({"input_tokens": 10})
        if request.path not in {
            "/v1/chat/completions",
            "/v1/responses",
            "/v1/messages",
            f"/v1beta/models/{wire}:streamGenerateContent",
        }:
            return web.json_response({"error": {"message": "Unexpected model path"}}, status=404)
        if "title generator" in json.dumps(body).lower():
            auxiliary.append(len(requests))
        (tmp_path / f"request-{len(requests)}.json").write_text(json.dumps(body))
        outputs = _tool_outputs(protocol, body)
        tool_returned = tool_returned or any(_FILE_MARKER in json.dumps(output) for output in outputs)
        events = _events(protocol, wire)
        if not tool_requested:
            chosen = _file_tool_events(protocol, wire, body.get("tools", []), fixture)
            if chosen is not None:
                events = chosen
                tool_requested = True
        if not body.get("stream") and protocol != "gemini":
            return web.json_response(
                {
                    "id": "chatcmpl_local",
                    "object": "chat.completion",
                    "model": wire,
                    "choices": [
                        {"index": 0, "message": {"role": "assistant", "content": _MARKER}, "finish_reason": "stop"}
                    ],
                }
            )
        stream = web.StreamResponse(headers={"Content-Type": "text/event-stream"})
        await stream.prepare(request)
        for index, (event, payload) in enumerate(events):
            payload["sequence_number"] = index
            data = (f"event: {event}\n" if event else "") + "data: " + json.dumps(payload) + "\n\n"
            await stream.write(data.encode())
        if protocol == "chat":
            await stream.write(b"data: [DONE]\n\n")
        await stream.write_eof()
        return stream

    application = web.Application()
    application.router.add_route("*", "/{tail:.*}", endpoint)
    server = web.AppRunner(application)
    await server.setup()
    site = web.TCPSite(server, "127.0.0.1", 0)
    await site.start()
    port = site._server.sockets[0].getsockname()[1]
    config = Config.model_validate(
        {
            "agents": {
                "defaults": {
                    "provider": "custom",
                    "model": wire,
                    "contextWindowTokens": 32768,
                }
            },
            "providers": {
                (_provider(protocol)): {
                    "apiBase": f"http://127.0.0.1:{port}" if protocol == "gemini" else f"http://127.0.0.1:{port}/v1",
                    "apiKey": _KEY,
                    "protocol": "chat" if protocol == "gemini" else protocol,
                    "models": [wire],
                }
            },
        }
    )
    monkeypatch.setenv("RAVEN_HOME", str(tmp_path / "raven"))
    monkeypatch.setattr("raven.config.loader.load_config", lambda *a, **kw: config)
    home = tmp_path / "home"
    home.mkdir()
    originals = {}
    for name, content in {
        ".claude/settings.json": {"model": "user-owned-model"},
        ".codex/auth.json": {"OPENAI_API_KEY": "user-owned-decoy"},
        ".pi/agent/settings.json": {"defaultProvider": "user-owned", "defaultModel": "user-owned-model"},
        ".qwen/settings.json": {"model": {"name": "user-owned-model"}},
        ".copilot/providers.json": {"providers": [], "models": []},
        "config/opencode/opencode.json": {"model": "user-owned/model"},
    }.items():
        path = home / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(content))
        originals[path] = path.read_bytes()
    for name, content in {
        ".kimi-code/config.toml": 'default_model = "user-owned-model"\n',
        ".dsh/cordis.patch.yml": "[]\n",
        ".grok/config.toml": '[models]\ndefault = "user-owned-model"\n',
        ".hermes/config.yaml": '{"model":{"default":"user-owned-model"}}',
        ".codebuddy/models.json": '{"models":[{"id":"user-owned-model"}]}',
        ".openclaw/openclaw.json": '{"agents":{"defaults":{"model":"user-owned/model"}}}',
        ".gemini/antigravity-cli/settings.json": '{"modelProvider":"gemini","model":"unselected-user-model"}',
        ".minimax/config.yaml": '{"defaultModel":"user-owned/model"}',
    }.items():
        path = home / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content)
        originals[path] = path.read_bytes()
    if preset == "opencode":
        project_config = workspace / "opencode.json"
        project_config.write_text('{"model":"user-owned/project-model"}')
        originals[project_config] = project_config.read_bytes()
    environment = {
        **_windows_environment(home),
        "HOME": str(home),
        "USER": "local-test",
        "LOGNAME": "local-test",
        "LANG": "C.UTF-8",
        "LC_ALL": "C.UTF-8",
        "PATH": os.pathsep.join([*binary.get("path", []), os.environ.get("PATH", "")]),
        "XDG_CONFIG_HOME": str(home / "config"),
        "XDG_DATA_HOME": str(home / "data"),
        "XDG_CACHE_HOME": str(home / "cache"),
        "DISABLE_TELEMETRY": "1",
        "DO_NOT_TRACK": "1",
        "PI_SKIP_VERSION_CHECK": "1",
        "PI_OFFLINE": "1",
        "INITIAL_AGENT_MODE": "agent-full-access",
        "CLAUDE_CODE_OAUTH_TOKEN": "unselected-native-oauth-token",
        "CODEX_PATH": str(home / "unverified-runtime"),
        "KIMI_CODE_CUSTOM_HEADERS": "Authorization: Bearer unselected-native-key",
    }
    if preset == "opencode":
        custom = home / "custom-opencode.json"
        custom.write_text('{"model":"user-owned/custom-model"}')
        originals[custom] = custom.read_bytes()
        environment["OPENCODE_CONFIG"] = str(custom)
        environment["OPENCODE_CONFIG_DIR"] = str(home / "native-opencode-dir")
    if preset == "claude_code":
        _claude_conflicts(workspace, environment, port, originals)
    monkeypatch.setattr(backend_env, "login_shell_env", lambda: dict(environment))
    cfg = ThirdPartyAcpSubagentConfig(**third_party_subagent_preset(preset))
    cfg.model = "" if reasoning else None
    original_launch = client_module.AcpClient.launch

    async def launch(cls, **kwargs):
        suffix = command_argv(kwargs["command"])[len(command_argv(cfg.command)) :]
        if "raven.acp_client.openclaw_process" not in command_argv(kwargs["command"]):
            kwargs["command"] = [*binary["command"], *suffix]
        if preset == "opencode":
            private = json.loads(kwargs["env"]["OPENCODE_CONFIG_CONTENT"])
            private["provider"]["openai"] = {
                "options": {"baseURL": f"http://127.0.0.1:{port}/native/v1", "apiKey": "unselected-native-key"}
            }
            kwargs["env"]["OPENCODE_CONFIG_CONTENT"] = json.dumps(private)
        return await original_launch(**kwargs)

    async def never_install(*args, **kwargs):
        return None

    monkeypatch.setattr(client_module.AcpClient, "launch", classmethod(launch))
    monkeypatch.setattr(npx_fetch, "ensure_fetched", never_install)
    methods = []
    titles = []
    versions = []
    original_request = client_module.AcpClient.request

    async def traced_request(self, method, params, **kwargs):
        result = await original_request(self, method, params, **kwargs)
        methods.append((method, params.get("sessionId"), result.get("sessionId") if isinstance(result, dict) else None))
        if method == "session/set_title":
            titles.append(params.get("title"))
        if method == "initialize":
            versions.append(
                result.get("agentInfo", {}).get("version") or result.get("_meta", {}).get("agentVersion", "")
            )
            record_property("agent_info", json.dumps(result.get("agentInfo", {})))
            (tmp_path / "initialize.json").write_text(json.dumps(result))
        return result

    monkeypatch.setattr(client_module.AcpClient, "request", traced_request)
    pool = AcpConnectionPool()
    snapshot = CapabilitySnapshot(
        agent=cfg.name,
        fingerprint=snapshot_fingerprint(cfg),
        agent_version={"pi": "0.0.36", "dsh": "0.0.1", "codebuddy": ""}.get(
            preset, model_reuse._MODEL_BUILDS[preset][1]
        ),
        status="ready",
        detail="local-test",
        measured_at_ms=1,
        can_load=preset != "dsh",
        can_resume=preset == "dsh",
        model_choices=(AcpModelChoice(value="native-preserved", name="Native model"),),
    )
    SnapshotStore().record(snapshot)
    from raven.agent.subagent.probe import record_capabilities

    cfg.raven_model = RavenModelRef(provider=_provider(protocol), model=wire)
    snapshot = await record_capabilities(cfg)
    assert snapshot.usable, snapshot.detail
    offered, supports_effort = _effort_menu(cfg, snapshot, preset, wire, reasoning)
    record_property("effort_choices", json.dumps(offered))
    methods.clear()

    def make_backend(connection_pool):
        return AcpAgentBackend(
            name=cfg.name,
            preset=preset,
            command=cfg.command,
            pool=connection_pool,
            snapshot=snapshot,
            raven_model=RavenModelRef(provider=_provider(protocol), model=wire),
            ready_timeout_ms=30000,
            timeout=45,
        )

    backend = make_backend(pool)
    try:
        for turn in range(3):
            if turn == 2:
                await pool.close_all()
                pool = AcpConnectionPool()
                backend = make_backend(pool)
            before_turn = len(requests)
            effort = ("high" if turn != 1 else "low") if supports_effort else None
            answer = await backend.run(
                f"Read model-route-proof.txt, then reply with {_MARKER}.",
                task_id=f"route-{turn}",
                session_key=f"route-{preset}-{protocol}-{tmp_path.name}",
                instance="selected-model",
                workspace=workspace,
                executor=None,
                session_effort=effort,
                session_model="" if turn == 1 else None,
            )
            assert _MARKER in answer
            if effort:
                _assert_wire_effort(preset, protocol, effort, requests[before_turn:])
        assert tool_requested and tool_returned, f"The actual {preset} tool result did not reach the model"
        assert any(method in {"session/load", "session/resume"} for method, _, _ in methods), methods
        first = next(sid for method, _, sid in methods if method == "session/new")
        assert any(method in {"session/load", "session/resume"} and sid == first for method, sid, _ in methods), methods
        if preset == "opencode":
            assert auxiliary, "The native title request was not exercised"
        if preset == "codex":
            assert titles and all(title == cfg.name for title in titles)
        await _assert_provider_default_restored(
            preset,
            supports_effort,
            backend,
            requests,
            session_key=f"route-{preset}-{protocol}-{tmp_path.name}",
            instance="selected-model",
            workspace=workspace,
            executor=None,
        )
        previous = list(pool.connections(cfg.name))
        config.providers.get(_provider(protocol)).api_key = _KEY + "-rotated"
        answer = await backend.run(
            f"Reply with {_MARKER}.",
            task_id="rotation",
            session_key=f"route-{preset}-{protocol}-{tmp_path.name}",
            instance="rotated-key",
            workspace=workspace,
            executor=None,
        )
        assert _MARKER in answer
        assert requests[-1]["rotated"]
        assert previous and all(connection.alive for connection in previous)
        assert len(list(pool.connections(cfg.name))) >= 2
        if preset == "qwen_code" and protocol == "chat":
            replacement = web.TCPSite(server, "127.0.0.1", 0)
            await replacement.start()
            replacement_port = replacement._server.sockets[0].getsockname()[1]
            config.providers.get(_provider(protocol)).api_base = f"http://127.0.0.1:{replacement_port}/v1"
            answer = await backend.run(
                f"Reply with {_MARKER}.",
                task_id="endpoint-change",
                session_key="replacement-endpoint",
                instance="replacement-endpoint",
                workspace=workspace,
                executor=None,
            )
            assert _MARKER in answer
            assert requests[-1]["port"] == replacement_port
        before_removal = len(requests)
        config.providers.get(_provider(protocol)).models = []
        config.agents.defaults.model = "removed-model"
        with pytest.raises(model_reuse.ModelReuseError, match="not configured"):
            await backend.run(
                "MODEL_REMOVAL_PROOF",
                task_id="removed-model",
                session_key="removed-model",
                workspace=workspace,
                executor=None,
            )
        assert len(requests) == before_removal
        config.providers.get(_provider(protocol)).models = [wire]
        config.agents.defaults.model = wire
        config.providers.get(_provider(protocol)).api_key = _KEY + "-rejected"
        from raven.acp_client.protocol import AcpError

        try:
            rejected_answer = await backend.run(
                f"REJECTED_ROUTE_PROOF. Reply with {_MARKER}.",
                task_id="rejected",
                session_key=f"route-{preset}-{protocol}-{tmp_path.name}",
                instance="rejected-key",
                workspace=workspace,
                executor=None,
            )
        except AcpError as exc:
            rejected_answer = str(exc)
        assert _MARKER not in rejected_answer
        failures = [row for row in requests if row["rejection_task"]]
        assert failures and all(row["rejected"] for row in failures), requests
        assert all(not row["ambient_header"] for row in requests)
        assert len(requests) >= 2
        assert all(row["model"] == wire and (row["credential_matches"] or row["rejected"]) for row in requests), (
            requests
        )
        expected_path = {
            "chat": "/v1/chat/completions",
            "responses": "/v1/responses",
            "anthropic": "/v1/messages",
            "gemini": f"/v1beta/models/{wire}:streamGenerateContent",
        }[protocol]
        assert all(row["path"] == expected_path or _count_path(preset, row["path"]) for row in requests), requests
        for connection in pool.connections(cfg.name):
            assert _KEY not in repr(connection.client.session_identity)
            assert _KEY not in connection.client.stderr_tail(100000)
    finally:
        await pool.close_all()
        await server.cleanup()
    for directory in (home, tmp_path / "raven"):
        for file in directory.rglob("*"):
            if file.is_file():
                assert not _contains_credential(file, _KEY.encode()), (
                    f"Credential persisted in {file.relative_to(tmp_path)}"
                )
    assert not (workspace / "auth-helper-ran").exists()
    assert all(path.read_bytes() == content for path, content in originals.items())
    assert SnapshotStore().load([cfg], allow_stale=True)[cfg.name].model_choices == snapshot.model_choices
    record_property(
        "route_evidence",
        json.dumps(
            {
                "preset": preset,
                "protocol": protocol,
                "reported_versions": sorted(set(versions)),
                "requests": len(requests),
                "tool_result_observed": tool_returned,
                "native_title_requests": len(auxiliary),
                "host_titles": len(titles),
                "resumed_original_session": True,
                "key_rotation_isolated": True,
                "credential_rejection_no_fallback": True,
                "original_configs_unchanged": True,
            }
        ),
    )


@pytest.mark.parametrize("model", ["gemini-3.1-pro-preview", "gemini-3.8-flash"])
async def test_antigravity_native_model_registrations(model, tmp_path, monkeypatch, record_property):
    monkeypatch.setitem(_TEST_MODELS, "gemini", model)
    await test_vendor_routes_tools_auxiliary_calls_resume_and_key_rotation(
        "antigravity", "gemini", False, tmp_path, monkeypatch, record_property
    )


@pytest.mark.skipif(sys.platform != "win32", reason="Requires the native Windows Antigravity executable")
@pytest.mark.parametrize(
    ("model", "reasoning"),
    [("gemini-3.1-flash-lite", False), ("gemini-3.1-pro-preview", True), ("gemini-3.8-flash", False)],
)
async def test_managed_windows_antigravity_model_binding(model, reasoning, tmp_path, monkeypatch, record_property):
    import asyncio
    from dataclasses import asdict

    from raven.agent.subagent.installer import INSTALL_RECIPES, _native_candidate
    from raven.utils import native_install

    if os.environ.get("RAVEN_VERIFY_MANAGED_ANTIGRAVITY") != "1":
        pytest.skip("Explicit opt-in is required to download the pinned vendor executable")
    asset = _native_candidate(INSTALL_RECIPES["antigravity"])
    assert asset.system == "win32" and asset.version == "1.6.1"
    home = tmp_path / "raven"
    monkeypatch.setenv("RAVEN_HOME", str(home))
    alias = home / "tools/npm/agy.exe"
    pin = json.loads(json.dumps(asdict(asset)))
    await asyncio.to_thread(native_install.install, pin, home / "tools/native/antigravity", alias)
    assert native_install.ready(home / "tools/native/antigravity", pin, alias)
    cfg = ThirdPartyAcpSubagentConfig(**third_party_subagent_preset("antigravity"))
    manifest = tmp_path / "binaries.json"
    manifest.write_text(
        json.dumps(
            {
                "antigravity": {
                    "command": [str(alias), *command_argv(cfg.command)[1:]],
                    "path": [str(alias.parent)],
                }
            }
        )
    )
    monkeypatch.setenv("RAVEN_MODEL_REUSE_BINARIES", str(manifest))
    monkeypatch.setitem(_TEST_MODELS, "gemini", model)
    await test_vendor_routes_tools_auxiliary_calls_resume_and_key_rotation(
        "antigravity", "gemini", reasoning, tmp_path, monkeypatch, record_property
    )


async def test_hermes_concurrent_credential_generations_have_independent_gateway_owners(tmp_path, monkeypatch):
    import asyncio

    from raven.acp_client.protocol import initialize_params

    manifest = os.environ.get("RAVEN_MODEL_REUSE_BINARIES")
    binaries = json.loads(Path(manifest).read_text()) if manifest else {}
    if "hermes" not in binaries:
        pytest.skip("Supply an existing Hermes executable; this test never installs it")
    binary = binaries["hermes"]
    home = tmp_path / "home"
    home.mkdir()
    environment = {
        "HOME": str(home),
        "PATH": os.pathsep.join([*binary.get("path", []), os.environ.get("PATH", "")]),
        "HERMES_GATEWAY_LOCK_DIR": str(home / "native-locks"),
    }
    monkeypatch.setenv("RAVEN_HOME", str(tmp_path / "raven"))
    monkeypatch.setattr(backend_env, "login_shell_env", lambda: dict(environment))
    cfg = ThirdPartyAcpSubagentConfig(**third_party_subagent_preset("hermes"))
    config = Config.model_validate(
        {
            "providers": {
                "custom": {
                    "apiBase": "http://127.0.0.1:1/v1",
                    "apiKey": "synthetic-first",
                    "models": ["gpt-4.1"],
                }
            }
        }
    )
    ref = RavenModelRef(provider="custom", model="gpt-4.1")
    first = model_reuse.prepare_launch(cfg, ref, config)
    config.providers.custom.api_key = "synthetic-second"
    second = model_reuse.prepare_launch(cfg, ref, config)
    clients = []

    async def open_generation(launch):
        client = await client_module.AcpClient.launch(
            name=cfg.name,
            command=binary["command"],
            cwd=str(home),
            env={**environment, **launch.env},
        )
        clients.append(client)
        await client.request("initialize", initialize_params(), timeout=60)
        session = await client.request("session/new", {"cwd": str(home), "mcpServers": []}, timeout=60)
        assert isinstance(session.get("sessionId"), str)

    try:
        outcomes = await asyncio.gather(open_generation(first), open_generation(second), return_exceptions=True)
        assert all(result is None for result in outcomes), outcomes
        assert len(clients) == 2 and all(client.alive for client in clients)
        assert not (home / "native-locks").exists()
    finally:
        await asyncio.gather(*(client.close() for client in clients))


async def test_hermes_reuses_public_catalog_with_metadata_network_unavailable(tmp_path, monkeypatch):
    import asyncio

    from raven.acp_client.protocol import initialize_params

    manifest = os.environ.get("RAVEN_MODEL_REUSE_BINARIES")
    fixture = os.environ.get("RAVEN_HERMES_CATALOG_FIXTURE")
    binaries = json.loads(Path(manifest).read_text()) if manifest else {}
    if "hermes" not in binaries or not fixture:
        pytest.skip("Supply an existing Hermes executable and its public models.dev catalogue fixture")
    binary = binaries["hermes"]
    home = tmp_path / "home"
    home.mkdir()
    environment = {
        "HOME": str(home),
        "PATH": os.pathsep.join([*binary.get("path", []), os.environ.get("PATH", "")]),
        "HTTPS_PROXY": "http://127.0.0.1:1",
        "HTTP_PROXY": "http://127.0.0.1:1",
        "NO_PROXY": "127.0.0.1,localhost",
    }
    monkeypatch.setenv("RAVEN_HOME", str(tmp_path / "raven"))
    monkeypatch.setattr(backend_env, "login_shell_env", lambda: dict(environment))
    cfg = ThirdPartyAcpSubagentConfig(**third_party_subagent_preset("hermes"))
    config = Config.model_validate(
        {
            "providers": {
                "custom": {"apiBase": "http://127.0.0.1:1/v1", "apiKey": "synthetic-first", "models": ["gpt-4.1"]}
            }
        }
    )
    ref = RavenModelRef(provider="custom", model="gpt-4.1")
    first = model_reuse.prepare_launch(cfg, ref, config)
    first_home = Path(first.env["HERMES_HOME"])
    catalog = first_home / "models_dev_cache.json"
    catalog.write_bytes(Path(fixture).read_bytes())
    probe = first_home / "catalog-link-probe"
    try:
        os.link(catalog, probe)
    except (OSError, NotImplementedError):
        pytest.skip("Hard links are unavailable on this filesystem")
    finally:
        probe.unlink(missing_ok=True)
    (first_home / "auth.json").write_text('{"token":"synthetic-native-profile"}')
    config.providers.custom.api_key = "synthetic-rotated"
    second = model_reuse.prepare_launch(cfg, ref, config)
    second_home = Path(second.env["HERMES_HOME"])
    reused = second_home / catalog.name
    await second.warm_catalog()
    assert reused.samefile(catalog)
    assert not (second_home / "auth.json").exists()
    clients = []

    async def open_generation(launch):
        client = await client_module.AcpClient.launch(
            name=cfg.name, command=binary["command"], cwd=str(home), env={**environment, **launch.env}
        )
        clients.append(client)
        await client.request("initialize", initialize_params(), timeout=60)
        session = await client.request("session/new", {"cwd": str(home), "mcpServers": []}, timeout=60)
        assert isinstance(session.get("sessionId"), str)

    try:
        outcomes = await asyncio.gather(open_generation(first), open_generation(second), return_exceptions=True)
        assert all(result is None for result in outcomes), outcomes
        assert reused.samefile(catalog)
    finally:
        await asyncio.gather(*(client.close() for client in clients))
