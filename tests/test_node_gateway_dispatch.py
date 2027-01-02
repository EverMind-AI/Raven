"""Check the execution-side ACP allowlist and local permission receipts."""

from __future__ import annotations

import json
import secrets

import pytest

from raven.node.gateway_dispatch import Dispatch
from raven.node.model_gateway import ContractError, Device, Grant, LocalToken, RoutePlan


@pytest.fixture
def dispatch(tmp_path):
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    plan = RoutePlan(
        Device("host", "installation", "lab"),
        1,
        "opencode",
        "1.18.25",
        "gateway",
        "custom",
        "custom/demo",
        "demo",
        "demo",
        "chat",
        "chat",
        "https://example.test/v1",
        ("chat",),
        ("tools", "streaming"),
        32768,
        4096,
    )
    grant = Grant(plan, "dispatch", "task", "grant", "alias", 3)
    agent = Dispatch(
        grant, workspace, ("read",), tmp_path, LocalToken(grant, secrets.token_urlsafe(32)), "http://127.0.0.1:4321/v1"
    )
    agent.initialized = True
    return agent


def _request(method, **params):
    return json.dumps({"jsonrpc": "2.0", "id": 4, "method": method, "params": params})


def _permission(**params):
    return _request(
        "session/request_permission",
        sessionId="session",
        options=[
            {"kind": "allow_always", "optionId": "always"},
            {"kind": "allow_once", "optionId": "once"},
            {"kind": "reject_once", "optionId": "reject"},
        ],
        **params,
    )


@pytest.mark.parametrize("change", ["workspace", "mcp", "model", "mode", "file", "injection"])
def test_client_cannot_change_the_authorized_session(dispatch, change):
    dispatch.session = "session"
    params = {"sessionId": "session"}
    line = {
        "workspace": _request("session/new", cwd="/tmp", mcpServers=[]),
        "mcp": _request("session/new", cwd=str(dispatch.workspace), mcpServers=[{"name": "host"}]),
        "model": _request("session/set_config_option", **params, configId="model", value="native/demo"),
        "mode": _request("session/set_mode", **params, modeId="build"),
        "file": _request("session/prompt", **params, prompt=[{"type": "resource_link", "uri": "file:///tmp"}]),
        "injection": _request("session/new", cwd=str(dispatch.workspace), mcpServers=[]) + "\n" + _request("unknown"),
    }[change]
    with pytest.raises(ValueError):
        dispatch.request(line)
    assert dispatch.prompt is None


@pytest.mark.parametrize(
    "change", ["none", "symlink", "command", "outside", "person", "unapproved", "directory", "missing"]
)
def test_only_explicit_workspace_file_reads_receive_one_local_approval(dispatch, tmp_path, change):
    dispatch.session = "session"
    dispatch.prompt = 9
    path = dispatch.workspace / "proof"
    outside = tmp_path / "outside"
    outside.write_text("outside")
    if change == "symlink":
        path.symlink_to(outside)
    elif change == "outside":
        path = outside
    elif change == "directory":
        path = dispatch.workspace
    elif change != "missing":
        path.write_text("proof")
    if change == "unapproved":
        dispatch.tools = ()
    raw = {"filePath": str(path)}
    if change == "command":
        raw["command"] = "true"
    call = {"kind": "read", "title": "read", "toolCallId": "proof", "rawInput": raw}
    line = _permission(toolCall=call, _meta={"raven.needsPerson": True} if change == "person" else {})
    reply = dispatch.output(line)
    assert json.loads(reply)["result"]["outcome"]["optionId"] == ("once" if change == "none" else "reject")
    path = dispatch.workspace / "proof"
    if path.is_file() and not path.is_symlink():
        path.unlink()
    assert dispatch.output(line) == reply
    changed = _permission(toolCall={**call, "kind": "execute"})
    assert json.loads(dispatch.output(changed))["error"]["message"] == "operation_denied"
    assert dispatch.record()["local_callbacks"] == [4]


def test_denies_host_only_callbacks_and_repeated_prompts(dispatch):
    dispatch.session = "session"
    line = _request("session/prompt", sessionId="session", prompt=[{"type": "text", "text": "private input"}])
    dispatch.request(line)
    with pytest.raises(ContractError, match="dispatch_conflict"):
        dispatch.request(line)
    assert "private input" not in str(dispatch.record())
    assert json.loads(dispatch.output(_request("elicitation/create")))["error"]["message"] == "operation_denied"
