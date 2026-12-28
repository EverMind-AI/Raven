"""Private OpenClaw control checks validate the resolved route and own only their processes."""

from __future__ import annotations

import json
import subprocess
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest

from raven.acp_client import openclaw_process as gateway
from raven.acp_client.protocol import AcpConnectionError


@pytest.mark.parametrize("change", ["valid", "wrong_model", "wrong_provider", "echo_only", "refused"])
@pytest.mark.parametrize("reset_effort", [False, True])
async def test_model_control_requires_the_resolved_route_and_keeps_credentials_out_of_argv(
    tmp_path, monkeypatch, change, reset_effort
):
    (tmp_path / "connector-gateway.json").write_text(json.dumps({"port": 12345, "pid": 123}))
    (tmp_path / "connector-gateway.token").write_text("synthetic-private-control-token")
    response = {"ok": True, "resolved": {"modelProvider": "raven-test", "model": "gpt-4.1"}}
    if change == "wrong_model":
        response["resolved"]["model"] = "other"
    elif change == "wrong_provider":
        response["resolved"]["modelProvider"] = "other"
    elif change == "echo_only":
        response = {"ok": True, "requested": "raven-test/gpt-4.1"}
    proc = SimpleNamespace(
        returncode=1 if change == "refused" else 0,
        communicate=AsyncMock(return_value=(json.dumps(response).encode(), b"")),
    )
    spawning = AsyncMock(return_value=proc)
    monkeypatch.setattr("asyncio.create_subprocess_exec", spawning)
    monkeypatch.setattr("raven.agent.subagent.backends.env.login_shell_env", lambda: {"PATH": "/unused"})
    env = {
        "OPENCLAW_STATE_DIR": str(tmp_path),
        "RAVEN_CONNECTOR_API_KEY": "synthetic-provider-secret",
        "PATH": "/chosen-native-path",
    }
    if change == "valid":
        await gateway.confirm_model("session", env, "raven-test/gpt-4.1", 30, reset_effort=reset_effort)
    else:
        with pytest.raises(AcpConnectionError, match="no prompt was sent"):
            await gateway.confirm_model("session", env, "raven-test/gpt-4.1", 30, reset_effort=reset_effort)
    argv = spawning.call_args.args
    assert "synthetic-provider-secret" not in repr(argv)
    assert "synthetic-private-control-token" not in repr(argv)
    params = json.loads(argv[argv.index("--params") + 1])
    assert ("thinkingLevel" in params) is reset_effort
    assert params.get("thinkingLevel") is None
    assert spawning.call_args.kwargs["env"]["PATH"] == "/chosen-native-path"
    assert spawning.call_args.kwargs["env"]["OPENCLAW_GATEWAY_TOKEN"] == "synthetic-private-control-token"


@pytest.mark.parametrize("change", ["invalid_port", "ready_link", "token_link"])
async def test_model_control_rejects_unverified_private_state_without_starting_a_client(tmp_path, monkeypatch, change):
    ready = tmp_path / "connector-gateway.json"
    token = tmp_path / "connector-gateway.token"
    ready.write_text(json.dumps({"port": -1 if change == "invalid_port" else 12345}))
    token.write_text("synthetic-control-token")
    if change.endswith("link"):
        path = ready if change == "ready_link" else token
        actual = path.with_suffix(".saved")
        path.rename(actual)
        try:
            path.symlink_to(actual)
        except (OSError, NotImplementedError):
            pytest.skip("Symlink creation is unavailable for this account")
    spawning = AsyncMock(side_effect=AssertionError("Invalid state must not start a client"))
    monkeypatch.setattr("asyncio.create_subprocess_exec", spawning)
    with pytest.raises(AcpConnectionError):
        await gateway.confirm_model("session", {"OPENCLAW_STATE_DIR": str(tmp_path)}, "raven-test/gpt-4.1", 30)
    spawning.assert_not_called()


def test_gateway_cleanup_reaps_only_the_owned_process():
    process = Mock()
    process.poll.return_value = None
    process.wait.side_effect = [subprocess.TimeoutExpired("owned", 5), 0]
    gateway._finish(process)
    process.terminate.assert_called_once_with()
    process.kill.assert_called_once_with()
    assert process.wait.call_count == 2
